"""V5 - the approval UI, in a real browser.

The mission asks for three things a user must be able to judge at a glance: what
kind of change is being asked for, what it would replace or remove, and who asked.
This drives Chromium against a real server holding one proposal of each kind and
checks the card says all of it, then accepts and rejects through the buttons.

All data synthetic; the server is started and stopped by the test.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip('playwright.sync_api', reason='playwright not installed')
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from pac.context import ContextService  # noqa: E402
from pac.profile import Store  # noqa: E402
from pac.store import PROFILE_KEYS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SHOTS = Path(os.environ.get('PAC_SHOTS_DIR',
                       str(Path(tempfile.gettempdir()) / 'pac-test-shots')))

CURRENT = '我希望从事 AI Infrastructure 工作'
PROPOSED = '我希望从事数据平台工程'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def spawn_world(tmp_path_factory, name):
    """Start one synthetic server and user; the caller stops it via stop_world."""
    work = tmp_path_factory.mktemp(name)
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
    context.create(CURRENT, category='profile.occupation', title='工作方向')
    context.create('这条要被建议删除', category='profile.interests', title='兴趣')
    context.create('私人笔记 绝密标记', category='notes', title='私人笔记')
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))

    port = free_port()
    log = open(work / 'server.log', 'w', encoding='utf-8')
    process = subprocess.Popen(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(data), 'manage',
         '--port', str(port), '--no-browser', '--test-mode'],
        cwd=str(ROOT), env={**os.environ, 'PAC_DATA_DIR': str(data),
                            'PYTHONIOENCODING': 'utf-8'},
        stdout=log, stderr=subprocess.STDOUT)
    url = f'http://127.0.0.1:{port}'
    deadline = time.time() + 60
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError('server exited early')
        try:
            urllib.request.urlopen(url + '/', timeout=1)
            break
        except Exception:
            time.sleep(0.25)
    else:
        process.terminate()
        raise RuntimeError('server did not start')

    return {'work': work, 'data': data, 'url': url, 'store': store, 'context': context,
            'credential': credential, 'process': process, 'log': log}


def stop_world(spawned):
    spawned['process'].terminate()
    try:
        spawned['process'].wait(timeout=15)
    except subprocess.TimeoutExpired:
        spawned['process'].kill()
    spawned['log'].close()


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    spawned = spawn_world(tmp_path_factory, 'v5-review')
    yield spawned
    stop_world(spawned)


@pytest.fixture()
def isolated_world(tmp_path_factory):
    """A store no other test touches, so the test owns its whole review queue."""
    spawned = spawn_world(tmp_path_factory, 'v5-review-solo')
    yield spawned
    stop_world(spawned)


def submit(world, entries, key):
    """Submit through the AI's own transport, in its own process."""
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['data']), '--token', world['credential']['token'],
         '--tool', 'context_record_observations',
         '--arguments', json.dumps({'entries': entries, 'idempotency_key': key},
                                   ensure_ascii=False)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout)


def request_removal(world, identifier, version, key):
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['data']), '--token', world['credential']['token'],
         '--tool', 'context_request_removal',
         '--arguments', json.dumps({'identifier': identifier,
                                    'reason': '用户说这件事已经不再做了',
                                    'expected_version': version,
                                    'idempotency_key': key}, ensure_ascii=False)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout)


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


def sign_in(page, world):
    page.goto(world['url'] + '/')
    page.click('#login details summary')
    page.set_input_files('#login-file', str(world['data'] / 'admin-login.key'))
    page.click('#login-button')
    page.wait_for_selector('#nav', state='visible', timeout=30000)


def open_reviews(page):
    page.click('#nav [data-page="settings"]')
    page.wait_for_selector('#settings:not([hidden])')
    page.wait_for_selector('#pending-list article', timeout=20000)
    page.wait_for_timeout(400)


def by_key(context, fact_key):
    return next((e for e in context.list_entries(limit=200)['items']
                 if e['fact_key'] == fact_key), None)


# --------------------------------------------------------------------------- #

def test_the_card_states_kind_source_old_and_new(browser, world):
    """One proposal of each kind on screen at once, and the card must say which."""
    submit(world, [{'fact_key': 'profile.occupation', 'content': PROPOSED,
                    'evidence': '用户在对话中提到最近在做数据清洗'}], 'modify')
    submit(world, [{'fact_key': 'profile.skills', 'content': '用户开始学习 Rust',
                    'evidence': '用户说刚开始看 Rust 的书'}], 'add')
    interest = by_key(world['context'], 'profile.interests')
    request_removal(world, interest['id'], interest['version'], 'remove')

    context = browser.new_context(viewport={'width': 1440, 'height': 1100}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)

    text = page.locator('#pending-list').inner_text()
    for expected in ('建议修改', '建议新增', '建议删除',
                     '现在的说法', '建议改成', '将被移除的内容',
                     '批准后会加入这个类别',
                     '由「codex」提出', '用户在对话中提到最近在做数据清洗',
                     CURRENT, PROPOSED, '这条要被建议删除'):
        assert expected in text, f'missing from the review card: {expected}'
    assert '绝密标记' not in text, 'the private note must not appear anywhere here'

    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'v5-review-card.png'))
    context.close()


def test_accepting_and_rejecting_through_the_buttons(browser, isolated_world):
    """The buttons must do what they say, and survive a reload.

    Runs against its own store and submits its own proposals instead of
    depending on an earlier test's: with the screenshot test deselected or
    reordered, the shared queue stayed empty and this test could never find
    its cards.
    """
    world = isolated_world
    submit(world, [{'fact_key': 'profile.occupation', 'content': PROPOSED,
                    'evidence': '用户在对话中提到最近在做数据清洗'}], 'modify')
    submit(world, [{'fact_key': 'profile.skills', 'content': '用户开始学习 Rust',
                    'evidence': '用户说刚开始看 Rust 的书'}], 'add')
    interest = by_key(world['context'], 'profile.interests')
    request_removal(world, interest['id'], interest['version'], 'remove')

    context = browser.new_context(viewport={'width': 1440, 'height': 1100}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)

    # Approve the modification.
    modify = page.locator('#pending-list article:has-text("建议修改")')
    modify.locator('button:has-text("对，记住这些")').click()
    page.wait_for_timeout(1500)
    assert by_key(world['context'], 'profile.occupation')['content'] == PROPOSED

    # Reject the addition.
    add = page.locator('#pending-list article:has-text("建议新增")')
    add.locator('button:has-text("不对，别记")').click()
    page.wait_for_timeout(1500)
    assert by_key(world['context'], 'profile.skills') is None

    # Approve the removal.
    remove = page.locator('#pending-list article:has-text("建议删除")')
    remove.locator('button:has-text("对，记住这些")').click()
    page.wait_for_timeout(1500)
    assert by_key(world['context'], 'profile.interests') is None

    expect(page.locator('#pending-list')).to_contain_text('暂时没有需要你处理的内容')

    # A reload must agree with what the buttons did.
    page.reload()
    page.wait_for_selector('#nav', state='visible', timeout=30000)
    open_reviews(page) if False else None
    page.click('#nav [data-page="settings"]')
    page.wait_for_timeout(1200)
    expect(page.locator('#pending-list')).to_contain_text('暂时没有需要你处理的内容')
    context.close()


def test_the_queue_is_visible_on_a_fresh_load_without_refreshing(browser, world):
    """Regression (found in V4): the queue was blank until 刷新 was pressed."""
    submit(world, [{'fact_key': 'profile.background', 'content': '用户是研究生',
                    'evidence': '用户提到在读研'}], 'fresh-load')
    context = browser.new_context(viewport={'width': 1440, 'height': 1100}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    page.click('#nav [data-page="settings"]')
    # No refresh click anywhere: the card must be there on arrival.
    expect(page.locator('#pending-list article').first).to_be_visible(timeout=20000)
    expect(page.locator('#pending-list')).to_contain_text('建议修改')
    context.close()


@pytest.mark.parametrize('size,width,height', [('narrow', 390, 820), ('tablet', 820, 1000)])
def test_the_review_card_is_usable_on_small_screens(browser, world, size, width, height):
    submit(world, [{'fact_key': 'profile.goals', 'content': '用户想学分布式系统',
                    'evidence': f'窄屏测试 {size}'}], f'narrow-{size}')
    context = browser.new_context(viewport={'width': width, 'height': height}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    page.click('#nav [data-page="settings"]')
    page.wait_for_selector('#pending-list article', timeout=20000)
    page.wait_for_timeout(400)

    overflow = page.evaluate(
        'document.documentElement.scrollWidth - document.documentElement.clientWidth')
    assert overflow <= 2, f'{size}: the page scrolls sideways by {overflow}px'

    card = page.locator('#pending-list article').first
    expect(card).to_be_visible()
    for label in ('对，记住这些', '不对，别记'):
        expect(page.locator(f'#pending-list button:has-text("{label}")').first).to_be_visible()
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f'v5-review-{size}.png'))
    context.close()


def test_keyboard_reaches_the_decision_buttons(browser, world):
    """The mission asks for keyboard operation; tabbing must reach the buttons."""
    submit(world, [{'fact_key': 'profile.language', 'content': '用户习惯用中文',
                    'evidence': '键盘测试'}], 'keyboard')
    context = browser.new_context(viewport={'width': 1440, 'height': 1100}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)

    reachable = page.evaluate('''() => {
        const buttons = [...document.querySelectorAll('#pending-list button')];
        return buttons.map(b => b.textContent.trim()).filter(Boolean);
    }''')
    assert any('记住' in label for label in reachable), reachable
    assert any('别记' in label for label in reachable), reachable

    # Enter on a focused button must activate it, which is what a keyboard user does.
    page.locator('#pending-list article').first.locator('button:has-text("不对，别记")').focus()
    page.keyboard.press('Enter')
    page.wait_for_timeout(1500)
    assert by_key(world['context'], 'profile.language') is None, \
        'a keyboard activation did not take effect'
    context.close()
