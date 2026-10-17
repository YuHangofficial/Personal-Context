"""V3 core test 4, browser half - the UI at 1,000 entries.

The backend numbers say nothing about whether the page survives the data. This
drives Chromium against a real server holding 1,000 entries and measures what a
person would actually wait for: first paint of the library, a search keystroke,
a category filter, an edit round-trip and the overview.

Synthetic data in a throwaway directory; the server is started and stopped by the
test, and no other build's data is touched.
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
SIZE = 1000


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def loaded(tmp_path_factory):
    """A server holding 1,000 entries, with a few facts among the notes."""
    work = tmp_path_factory.mktemp('v3-ui-scale')
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    for name in ('学习', '工作', '阅读', '健康', '项目'):
        context.add_category(name)
    categories = ('学习', '工作', '阅读', '健康', '项目')
    facts = ('profile.background', 'profile.goals', 'profile.skills', 'profile.interests')
    for index in range(SIZE):
        if index < len(facts):
            context.create(f'事实内容 {index}', category=facts[index], title=f'事实 {index}')
        else:
            context.create(
                f'第 {index} 条上下文，包含中文与 English 混合内容，用于规模测试。',
                category=categories[index % len(categories)], title=f'条目 {index:05d}',
                tags=[f'组{index % 20}'])
    port = free_port()
    log = open(work / 'server.log', 'w', encoding='utf-8')
    env = {**os.environ, 'PAC_DATA_DIR': str(data), 'PYTHONIOENCODING': 'utf-8'}
    process = subprocess.Popen(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(data), 'manage',
         '--port', str(port), '--no-browser', '--test-mode'],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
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
    yield {'url': url, 'data': data, 'context': context}
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
    log.close()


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


def timed(page, action):
    start = time.perf_counter()
    action()
    return (time.perf_counter() - start) * 1000


def test_the_library_loads_and_renders_a_thousand_entries(browser, loaded):
    """No crash, no console errors, and a measurable time to a usable list."""
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    errors = []
    page.on('console', lambda m: errors.append(f'{m.type}: {m.text}') if m.type == 'error' else None)
    page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))

    sign_in(page, loaded)
    load_ms = timed(page, lambda: page.click('#nav [data-page="library"]'))
    page.wait_for_selector('#lib-list .lib-item', timeout=30000)
    load_ms = timed(page, lambda: page.wait_for_selector('#lib-list .lib-item', timeout=30000))

    # The list is paged by the server at 500; the header must state the real total.
    count_text = page.locator('#lib-count').inner_text()
    assert '1000' in count_text or '1,000' in count_text, count_text
    assert page.locator('#lib-list .lib-item').count() > 0

    # Measure until the rendered list actually changes, not for a fixed wait:
    # a hard-coded sleep would just report the sleep.
    def signature():
        """Row count plus the first title: changes for both a search and a filter."""
        titles = page.locator('#lib-list .lib-item .title')
        return f'{titles.count()}|{titles.first.inner_text() if titles.count() else ""}'

    def settle(before):
        deadline = time.time() + 20
        while time.time() < deadline:
            if signature() != before:
                return True
            time.sleep(0.02)
        return False

    before = signature()
    start = time.perf_counter()
    page.fill('#lib-search', '第 500 条')
    assert settle(before), 'the search never updated the list'
    search_ms = (time.perf_counter() - start) * 1000
    assert page.locator('#lib-list .lib-item').count() >= 1

    page.fill('#lib-search', '')
    deadline = time.time() + 15
    while time.time() < deadline and signature().split('|')[0] != '500':
        time.sleep(0.05)
    before = signature()
    chip = page.locator('#lib-categories button[data-category]:not([data-category="all"])')
    start = time.perf_counter()
    chip.first.click()
    assert settle(before), 'the category filter never updated the list'
    filter_ms = (time.perf_counter() - start) * 1000

    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'v3-library-1000.png'))

    assert errors == [], f'console errors at scale: {errors}'
    print(f'\n1000 entries in the browser: library {load_ms:.0f}ms, '
          f'search {search_ms:.0f}ms, filter {filter_ms:.0f}ms')
    context.close()


def test_editing_one_entry_among_a_thousand_works(browser, loaded):
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, loaded)
    page.click('#nav [data-page="library"]')
    page.wait_for_selector('#lib-list .lib-item', timeout=30000)
    page.fill('#lib-search', '条目 00999')
    page.wait_for_timeout(1200)
    assert page.locator('#lib-list .lib-item').count() == 1, 'search must narrow to one'

    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("修改")')
    page.wait_for_selector('#editor[open]')
    page.fill('#ed-content', '这一条在规模测试里被修改过。')
    elapsed = timed(page, lambda: (page.click('#ed-save'),
                                   page.wait_for_selector('#editor', state='hidden', timeout=20000)))
    expect(page.locator('#lib-detail')).to_contain_text('这一条在规模测试里被修改过。')
    print(f'edit at 1000 entries: {elapsed:.0f}ms')
    context.close()


def test_overview_and_export_pages_survive_the_volume(browser, loaded):
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    sign_in(page, loaded)

    page.click('#nav [data-page="overview"]')
    page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)
    stats = page.locator('#ov-stats').inner_text()
    assert '1000' in stats.replace(',', ''), stats

    # 导出已并入「设置 → 数据管理」。
    page.click('#nav [data-page="settings"]')
    page.wait_for_selector('#set-export:not([hidden])')
    page.locator('#set-export').scroll_into_view_if_needed()
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=category]')
    page.wait_for_timeout(500)
    page.click('#export-build')
    page.wait_for_timeout(4000)
    summary = page.locator('#export-summary').inner_text()
    notice = page.locator('#notice').inner_text()
    # Either it produced a preview, or it refused with advice - never a silent hang.
    assert summary or notice, 'the export page said nothing at all'
    assert errors == [], errors
    context.close()


def test_a_long_list_does_not_freeze_the_page(browser, loaded):
    """A crude but honest interactivity check: the page still responds after load."""
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, loaded)
    page.click('#nav [data-page="library"]')
    page.wait_for_selector('#lib-list .lib-item', timeout=30000)
    responsive = page.evaluate('''() => new Promise(resolve => {
        const started = performance.now();
        requestAnimationFrame(() => resolve(performance.now() - started));
    })''')
    assert responsive < 500, f'the main thread took {responsive:.0f}ms to serve a frame'
    context.close()
