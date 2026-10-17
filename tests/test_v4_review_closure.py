"""V4 phase 3 - the proposal / review / version closure, through the real paths.

The proposal is submitted the way an AI actually submits it: over a real MCP
stdio subprocess with a real credential, not by calling the store. The decision
is then made in the real browser UI. That is the whole loop the mission asks
about, minus the model's own wording.

Covers: proposal is held, the UI shows source + old + new, accept updates the
official value, reject leaves it untouched, the AI cannot bypass approval, and a
concurrent human edit is never silently overwritten.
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

ROOT = Path(__file__).resolve().parents[1]
SHOTS = Path(os.environ.get('PAC_SHOTS_DIR',
                       str(Path(tempfile.gettempdir()) / 'pac-test-shots')))

CURRENT_CAREER = '我希望从事 AI Infrastructure 工作'
PROPOSED_CAREER = '用户希望从事数据分析工作'
EVIDENCE = '用户在对话中提到最近在做数据清洗'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    """A server plus a granted principal, with one fact already set."""
    work = tmp_path_factory.mktemp('v4-closure')
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
    context.create(CURRENT_CAREER, category='profile.occupation', title='工作方向')
    context.create('绝密私人标记-7K9X 不可被读取', category='notes', title='私人笔记')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=['profile.background', 'profile.occupation'])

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

    yield {'work': work, 'data': data, 'url': url, 'store': store, 'context': context,
           'credential': credential}
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
    log.close()


def propose_over_mcp(world, content, fact_key='profile.occupation', key='v4-1'):
    """Submit a proposal the way an AI does: real MCP subprocess, real credential.

    Shelled out to its own process because an MCP stdio client needs its own event
    loop, and the browser tests already own one.
    """
    arguments = json.dumps({'entries': [{'fact_key': fact_key, 'content': content,
                                         'evidence': EVIDENCE}],
                            'idempotency_key': key}, ensure_ascii=False)
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['data']),
         '--token', world['credential']['token'],
         '--tool', 'context_record_observations',
         '--arguments', arguments],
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
    page.wait_for_selector('#pending-list', timeout=15000)
    page.wait_for_timeout(600)


# --------------------------------------------------------------------------- #

def test_a_proposal_over_mcp_is_held_and_changes_nothing(world):
    """1 + 2 + 7: proposed over the real AI path, stored pending, official untouched."""
    before = next(e for e in world['context'].list_entries(limit=100)['items']
                  if e['fact_key'] == 'profile.occupation')
    result = propose_over_mcp(world, PROPOSED_CAREER)
    assert result['status'] == 'pending', result

    after = next(e for e in world['context'].list_entries(limit=100)['items']
                 if e['fact_key'] == 'profile.occupation')
    assert after['content'] == CURRENT_CAREER
    assert (after['id'], after['version']) == (before['id'], before['version'])

    batches = world['store'].pending()
    assert len(batches) == 1
    assert batches[0]['entries'][0]['content'] == PROPOSED_CAREER


def test_the_review_payload_carries_source_old_and_new(world):
    """3: what the UI needs in order to be answerable."""
    batch = world['store'].pending()[0]
    assert batch['actor_name'] == 'claude-code', 'the proposing AI must be named'
    entry = batch['entries'][0]
    assert entry['content'] == PROPOSED_CAREER, 'the new wording must be present'
    assert entry['replaces'] is not None, 'the old wording must be present'
    assert entry['replaces']['content'] == CURRENT_CAREER
    assert entry['replaces']['version'] == 1
    assert entry['evidence'] == EVIDENCE


def test_the_ui_shows_the_old_and_new_wording_side_by_side(browser, world):
    """3: and the browser actually renders it."""
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)

    card = page.locator('#pending-list article').first
    expect(card).to_be_visible()
    text = card.inner_text()
    assert CURRENT_CAREER in text, f'the current wording is missing from:\n{text}'
    assert PROPOSED_CAREER in text, f'the proposed wording is missing from:\n{text}'
    assert '现在的说法' in text and '建议改成' in text
    assert 'claude-code' in text, 'the AI that proposed it must be named'
    assert EVIDENCE in text, 'the evidence must be shown'

    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'v4-pending-review.png'), full_page=False)
    context.close()


def test_rejecting_leaves_the_official_value_untouched(browser, world):
    """6: 'no' means no."""
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)
    page.click('#pending-list button:has-text("不对，别记")')
    page.wait_for_timeout(1200)

    current = next(e for e in world['context'].list_entries(limit=100)['items']
                   if e['fact_key'] == 'profile.occupation')
    assert current['content'] == CURRENT_CAREER, 'a rejection changed the official value'
    assert world['store'].pending() == [], 'a rejected proposal must leave the queue'
    context.close()


def test_accepting_updates_the_official_value_and_keeps_history(browser, world):
    """5: 'yes' applies it, with provenance and the old version retained."""
    propose_over_mcp(world, '用户希望从事数据平台工程', key='v4-accept')
    before = next(e for e in world['context'].list_entries(limit=100)['items']
                  if e['fact_key'] == 'profile.occupation')

    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    open_reviews(page)
    page.click('#pending-list button:has-text("对，记住这些")')
    page.wait_for_timeout(1200)

    after = next(e for e in world['context'].list_entries(limit=100)['items']
                 if e['fact_key'] == 'profile.occupation')
    assert after['content'] == '用户希望从事数据平台工程'
    assert after['id'] == before['id'], 'the id must be stable across versions'
    assert after['version'] == before['version'] + 1
    assert after['trust'] == '你确认过'
    assert after['author'] == 'claude-code', 'the AI that proposed it must be recorded'

    history = [e for e in world['context'].list_entries(include_history=True, limit=100)['items']
               if e['id'] == before['id']]
    assert CURRENT_CAREER in {e['content'] for e in history}, \
        'the replaced wording must survive in history'
    context.close()


def test_a_concurrent_human_edit_is_not_silently_overwritten(world):
    """8: the owner edits while a proposal is pending; approving it must be refused."""
    propose_over_mcp(world, 'AI 想改成这个', key='v4-race')
    batch = world['store'].pending()[0]

    current = next(e for e in world['context'].list_entries(limit=100)['items']
                   if e['fact_key'] == 'profile.occupation')
    world['context'].update(current['id'], content='我自己改成的内容',
                            expected_version=current['version'])

    with pytest.raises(ValueError):
        world['store'].review(batch['id'], batch['current_revision'], True)
    still = next(e for e in world['context'].list_entries(limit=100)['items']
                 if e['fact_key'] == 'profile.occupation')
    assert still['content'] == '我自己改成的内容', 'the human edit was overwritten'


def test_the_ai_never_sees_the_private_note(world):
    """Re-checked here because this file drives the same principal end to end."""
    from tests.v3_support import profile_items
    from tests.v3_support import InProcessClient
    client = InProcessClient(world['data'], world['credential']['token'])
    items, payload = profile_items(client.call('context_get_profile'))
    assert '绝密私人标记-7K9X' not in json.dumps(payload, ensure_ascii=False)
    assert all(item.get('fact_key') != 'notes' for item in items)
