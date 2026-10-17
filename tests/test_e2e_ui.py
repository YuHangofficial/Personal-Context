"""Real-browser end-to-end tests.

These drive Chromium against a real uvicorn server with its own throwaway data
directory, so they cover what the other suites cannot: that the pages actually
render, that clicks wire up to the writes, and that a reload shows what the
database holds. Synthetic data only.

Run with:  .venv\\Scripts\\python.exe -m pytest tests/test_e2e_ui.py -q
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

playwright_api = pytest.importorskip('playwright.sync_api', reason='playwright not installed')
from playwright.sync_api import expect, sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SHOTS = Path(os.environ.get('PAC_SHOTS_DIR',
                       str(Path(tempfile.gettempdir()) / 'pac-test-shots')))
VIEWPORTS = {'desktop': (1440, 900), 'tablet': (768, 1024), 'phone': (375, 760)}


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Server:
    def __init__(self, data_dir, port):
        self.data_dir = Path(data_dir)
        self.url = f'http://127.0.0.1:{port}'
        self.port = port
        self.proc = None
        self.log = None

    def start(self):
        env = {**os.environ, 'PAC_DATA_DIR': str(self.data_dir),
               'PYTHONIOENCODING': 'utf-8'}
        self.log = open(self.data_dir.parent / 'server.log', 'w', encoding='utf-8')
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(self.data_dir),
             'manage', '--port', str(self.port), '--no-browser', '--test-mode'],
            cwd=str(ROOT), env=env, stdout=self.log, stderr=subprocess.STDOUT)

    def wait_ready(self, timeout=45):
        import urllib.error
        import urllib.request
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f'server exited early:\n{self._tail()}')
            try:
                with urllib.request.urlopen(self.url + '/', timeout=1):
                    return
            except (urllib.error.URLError, OSError):
                time.sleep(0.25)
        raise RuntimeError(f'server did not start:\n{self._tail()}')

    def _tail(self):
        try:
            return (self.data_dir.parent / 'server.log').read_text(encoding='utf-8')[-2000:]
        except OSError:
            return '(no log)'

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.log:
            self.log.close()


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp('e2e-data') / 'data'
    instance = Server(data, free_port())
    instance.start()
    try:
        instance.wait_ready()
    except Exception:
        instance.stop()
        raise
    yield instance
    instance.stop()


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def page(browser, server):
    """A logged-in page whose console errors are collected on `page.pac_errors`.

    Per page rather than per session, so a test that deliberately triggers a
    failure does not poison the clean-console assertions of its neighbours.
    """
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    collected = []
    page.pac_errors = collected
    page.on('console', lambda message: collected.append(f'console.{message.type}: {message.text}')
            if message.type == 'error' else None)
    page.on('pageerror', lambda error: collected.append(f'pageerror: {error}'))
    login(page, server)
    yield page
    context.close()


def login(page, server):
    page.goto(server.url + '/')
    page.click('#login details summary')
    page.set_input_files('#login-file', str(server.data_dir / 'admin-login.key'))
    page.click('#login-button')
    try:
        page.wait_for_selector('#nav', state='visible', timeout=15000)
        page.wait_for_selector('#ov-body:not([hidden])', timeout=15000)
    except Exception as exc:
        # Without this, a script error only shows up as an opaque selector timeout.
        raise AssertionError(
            f'could not sign in: {exc}\nconsole: {getattr(page, "pac_errors", [])}'
            f'\nnotice: {page.locator("#notice").inner_text()!r}') from None


def go(page, name):
    page.click(f'#nav [data-page="{name}"]')
    page.wait_for_selector(f'#{name}:not([hidden])')


def go_import(page):
    """导入已并入「连接中心」：先到连接中心，再等文件入口出现。"""
    go(page, 'connect')
    page.wait_for_selector('#import-block:not([hidden])', timeout=15000)
    page.locator('#import-block').scroll_into_view_if_needed()


def go_export(page):
    """导出已并入「设置 → 数据管理」：进入设置并等条目选择器准备好。"""
    go(page, 'settings')
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.locator('#set-export').scroll_into_view_if_needed()


def add_entry(page, *, title, content, category=None, tags=None, go_library=True):
    if go_library:
        go(page, 'library')
    page.click('#lib-new')
    page.wait_for_selector('#editor[open]')
    if title:
        page.fill('#ed-title', title)
    if category:
        page.select_option('#ed-category', category)
    page.fill('#ed-content', content)
    if tags:
        page.fill('#ed-tags', tags)
    page.click('#ed-save')
    page.wait_for_selector('#editor', state='hidden', timeout=10000)


# --------------------------------------------------------------------------- #
# E2E-01 first use
# --------------------------------------------------------------------------- #

def test_e2e01_first_use_shows_empty_state_and_an_entry_point(page):
    go(page, 'overview')
    expect(page.locator('#ov-body')).to_be_visible()
    expect(page.locator('#ov-stats')).to_contain_text('上下文总数')
    expect(page.locator('[data-goto="library"][data-new]')).to_be_visible()

    go(page, 'library')
    expect(page.locator('#lib-empty')).to_be_visible()
    expect(page.locator('#lib-empty-title')).to_contain_text('还没有任何上下文')
    expect(page.locator('#lib-empty-action')).to_be_visible()


def test_e2e01_pages_all_render_without_console_errors(page):
    for name in ('overview', 'collect', 'access', 'library', 'connect', 'settings'):
        go(page, name)
        expect(page.locator(f'#{name}')).to_be_visible()
        expect(page.locator('#page-title')).not_to_be_empty()
    assert page.pac_errors == [], f'console errors: {page.pac_errors}'


# --------------------------------------------------------------------------- #
# E2E-02 create
# --------------------------------------------------------------------------- #

def test_e2e02_manual_create_persists_across_reload(page, server):
    add_entry(page, title='长期学习目标', content='我希望长期学习人工智能与计算机系统。',
              category='profile.goals', tags='学习, 长期')
    expect(page.locator('#lib-list')).to_contain_text('长期学习目标')
    page.click('#lib-list .lib-item >> nth=0')
    detail = page.locator('#lib-detail')
    expect(detail).to_contain_text('我希望长期学习人工智能与计算机系统。')
    expect(detail).to_contain_text('AI 会读到')

    page.reload()
    page.wait_for_selector('#nav', state='visible')
    go(page, 'library')
    page.fill('#lib-search', '长期学习')
    page.wait_for_timeout(500)
    expect(page.locator('#lib-list')).to_contain_text('长期学习目标')


# --------------------------------------------------------------------------- #
# E2E-03 edit
# --------------------------------------------------------------------------- #

def test_e2e03_edit_updates_ui_and_survives_reload(page):
    add_entry(page, title='待修改的条目', content='这是修改前的内容。', category='notes')
    page.fill('#lib-search', '待修改')
    page.wait_for_timeout(500)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("修改")')
    page.wait_for_selector('#editor[open]')
    page.fill('#ed-content', '这是修改后的内容。')
    page.click('#ed-save')
    page.wait_for_selector('#editor', state='hidden', timeout=10000)
    expect(page.locator('#lib-detail')).to_contain_text('这是修改后的内容。')
    expect(page.locator('#lib-detail')).not_to_contain_text('这是修改前的内容。')
    expect(page.locator('#lib-detail')).to_contain_text('第 2 版')

    page.reload()
    page.wait_for_selector('#nav', state='visible')
    go(page, 'library')
    page.fill('#lib-search', '修改后')
    page.wait_for_timeout(500)
    expect(page.locator('#lib-list')).to_contain_text('待修改的条目')


def test_e2e03_stale_edit_is_rejected_not_silently_overwritten(page):
    """Two writers, one entry: the second must be refused, not clobber the first."""
    add_entry(page, title='并发条目', content='原始内容', category='notes')
    page.fill('#lib-search', '并发条目')
    page.wait_for_timeout(500)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("修改")')
    page.wait_for_selector('#editor[open]')

    # While the dialog is open, another writer (the API, as an AI client would)
    # changes the same entry.
    result = page.evaluate('''async () => {
        const listed = await (await fetch('/api/context?query=%E5%B9%B6%E5%8F%91%E6%9D%A1%E7%9B%AE')).json();
        const entry = listed.items[0];
        const csrf = await (await fetch('/api/session')).json();
        const response = await fetch('/api/action/context-update', {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf.csrf},
            body: JSON.stringify({id: entry.id, content: '别人先改成的内容', expected_version: entry.version}),
        });
        return {status: response.status, body: await response.json()};
    }''')
    assert result['status'] == 200, result

    # The dialog still holds the old version number, so saving must be refused.
    page.fill('#ed-content', '基于旧版本的修改')
    page.click('#ed-save')
    page.wait_for_timeout(700)
    expect(page.locator('#ed-error')).to_be_visible()
    expect(page.locator('#ed-error')).to_contain_text('刚刚变过')
    expect(page.locator('#editor')).to_have_attribute('open', '')
    page.click('#ed-cancel')
    page.click('#refresh')
    page.wait_for_timeout(700)
    page.fill('#lib-search', '并发条目')
    page.wait_for_timeout(600)
    page.click('#lib-list .lib-item >> nth=0')
    expect(page.locator('#lib-detail')).to_contain_text('别人先改成的内容')
    expect(page.locator('#lib-detail')).not_to_contain_text('基于旧版本的修改')


# --------------------------------------------------------------------------- #
# E2E-04 search
# --------------------------------------------------------------------------- #

def test_e2e04_search_filters_and_clears(page):
    add_entry(page, title='搜索样本甲', content='关于机器学习的学习计划。', category='notes')
    add_entry(page, title='搜索样本乙', content='周末想去爬山和露营。', category='notes')
    add_entry(page, title='搜索样本丙', content='最喜欢的编程语言是 Python。', category='notes')

    go(page, 'library')
    page.fill('#lib-search', '机器学习')
    page.wait_for_timeout(500)
    listed = page.locator('#lib-list .lib-item .title')
    expect(listed).to_have_count(1)
    expect(listed.first).to_contain_text('搜索样本甲')

    page.fill('#lib-search', '完全不会出现的词')
    page.wait_for_timeout(500)
    expect(page.locator('#lib-list .lib-item')).to_have_count(0)
    expect(page.locator('#lib-empty-title')).to_contain_text('没有找到匹配的内容')

    page.fill('#lib-search', '')
    page.wait_for_timeout(500)
    expect(page.locator('#lib-list .lib-item').first).to_be_visible()


def test_e2e04_category_filter(page):
    """Clicking a category must actually narrow the list.

    This test previously clicked the chips and only asserted the list was still
    visible and still contained a known title - both of which stayed true when the
    filter did nothing at all. It passed for a filter that was completely broken.
    It now asserts the row count changes and that every row belongs to the chosen
    category, which is what the feature claims.
    """
    # Create both rows this test needs, so it does not depend on what other tests
    # happened to leave behind when it is run on its own.
    marker = '筛选样本笔记甲'
    add_entry(page, title=marker, content='只在筛选测试里出现的笔记内容。', category='notes')
    add_entry(page, title='筛选样本目标乙', content='只在筛选测试里出现的目标内容。',
              category='profile.goals')
    go(page, 'library')
    page.wait_for_timeout(700)
    everything = page.locator('#lib-list .lib-item').count()
    assert everything >= 2, f'expected at least the two rows just created, saw {everything}'

    chip = page.locator('#lib-categories button[data-category="profile.goals"]')
    assert chip.count() == 1, 'the goals category chip should exist'
    chip.click()
    page.wait_for_timeout(900)

    narrowed = page.locator('#lib-list .lib-item').count()
    assert narrowed < everything, \
        f'the filter did not narrow the list ({everything} -> {narrowed})'
    assert page.locator('#lib-list').inner_text().count(marker) == 0, \
        'an entry from another category survived the filter'
    expect(chip).to_have_attribute('aria-pressed', 'true')

    page.locator('#lib-categories button[data-category="all"]').click()
    page.wait_for_timeout(900)
    assert page.locator('#lib-list .lib-item').count() == everything, \
        'clearing the filter must restore the full list'


# --------------------------------------------------------------------------- #
# E2E-05 / E2E-06 import
# --------------------------------------------------------------------------- #

SAMPLE = """# 学习计划
我希望长期学习人工智能与计算机系统，先从数学基础开始。

# 工作背景
我在做嵌入式硬件开发，平时用 C 和一点 Python。

# 回答偏好
解释概念时请先讲原理，再给一小段可以运行的代码。
"""


def write_sample(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding='utf-8')
    return path


def test_e2e05_markdown_import_previews_then_saves(page, tmp_path):
    path = write_sample(tmp_path, 'e2e05-notes.md', SAMPLE)
    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    expect(page.locator('#import-summary')).to_contain_text('3 条')
    rows = page.locator('#import-rows .import-row')
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text('学习计划')
    expect(rows.nth(0)).to_contain_text('人工智能与计算机系统')

    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)
    page.fill('#lib-search', '嵌入式硬件')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list')).to_contain_text('工作背景')
    # No mojibake: the stored text must come back as the same Chinese characters.
    page.click('#lib-list .lib-item >> nth=0')
    expect(page.locator('#lib-detail')).to_contain_text('我在做嵌入式硬件开发')
    expect(page.locator('#lib-detail')).to_contain_text('导入：e2e05-notes.md')


def test_e2e06_reimport_does_not_duplicate_or_overwrite(page, tmp_path):
    path = write_sample(tmp_path, 'e2e06-notes.md', SAMPLE.replace('学习计划', '二次导入样本'))
    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)

    go(page, 'library')
    page.fill('#lib-search', '二次导入样本')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1)

    # Import the exact same file a second time.
    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    expect(page.locator('#import-summary')).to_contain_text('3 条和已有内容完全相同')
    expect(page.locator('#import-rows .dup-note').first).to_be_visible()
    # Duplicates default to "skip", so the button must not create more rows.
    for row in page.locator('#import-rows .import-row').all():
        expect(row.locator('select').first).to_have_value('skip')
    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)
    page.fill('#lib-search', '二次导入样本')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1)


def test_e2e06_reimport_never_overwrites_a_user_edit(page, tmp_path):
    text = '# 会被修改的导入\n原始导入内容。\n'
    path = write_sample(tmp_path, 'e2e06b-notes.md', text)
    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)

    page.fill('#lib-search', '会被修改的导入')
    page.wait_for_timeout(600)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("修改")')
    page.fill('#ed-content', '我手动改成了完全不同的内容。')
    page.click('#ed-save')
    page.wait_for_selector('#editor', state='hidden', timeout=10000)

    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    page.click('#import-all-skip-dup')
    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)
    # The panel switches before its list has repainted, and the re-import adds a
    # second row sharing this title. Search on text unique to the edited row and
    # wait for the list to settle before clicking - a fixed sleep plus nth=0 was
    # flaky under full-suite load, and clicking a row that the next repaint
    # removes leaves the detail pane on its placeholder.
    page.wait_for_selector('#lib-list .lib-item', timeout=20000)
    page.fill('#lib-search', '完全不同的内容')
    expect(page.locator('#lib-list .lib-item')).to_have_count(1, timeout=20000)
    page.locator('#lib-list .lib-item').first.click()
    expect(page.locator('#lib-detail')).to_contain_text('我手动改成了完全不同的内容。',
                                                        timeout=20000)


def test_e2e09_unsupported_file_is_refused(page, tmp_path):
    path = tmp_path / 'notes.pdf'
    path.write_bytes(b'%PDF-1.4 not really a pdf')
    go_import(page)
    page.set_input_files('#import-file', str(path))
    page.wait_for_timeout(1200)
    expect(page.locator('#notice')).to_contain_text('只支持')
    expect(page.locator('#import-preview')).to_be_hidden()


# --------------------------------------------------------------------------- #
# E2E-07 export
# --------------------------------------------------------------------------- #

def test_e2e07_export_only_includes_selected_entries(page):
    add_entry(page, title='导出样本一', content='这是导出样本一的正文，包含独特标记 ALPHA。', category='notes')
    add_entry(page, title='导出样本二', content='这是导出样本二的正文，包含独特标记 BETA。', category='notes')

    go_export(page)
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=pick]')
    page.fill('#ex-filter', '导出样本')
    page.wait_for_timeout(400)
    expect(page.locator('#ex-list input[type=checkbox]')).to_have_count(2)
    # Deselect by name, not by position: the list is ordered by last update.
    page.locator('#ex-list label:has-text("导出样本一") input').uncheck()
    page.click('#export-build')
    page.wait_for_selector('#export-text:not(:empty)', timeout=10000)
    text = page.locator('#export-text').inner_text()
    assert 'BETA' in text, 'the checked entry must be exported'
    assert 'ALPHA' not in text, 'the unchecked entry must not leak into the export'
    expect(page.locator('#export-summary')).to_contain_text('共 1 条')


def test_e2e07_empty_selection_is_refused(page):
    go_export(page)
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=pick]')
    page.fill('#ex-filter', '绝对不会匹配到的筛选词')
    page.wait_for_timeout(400)
    page.click('#export-build')
    page.wait_for_timeout(600)
    expect(page.locator('#notice')).to_contain_text('至少勾选一条')


def test_e2e07_downloads_markdown_and_json(page, tmp_path):
    marker = '下载样本甲'
    add_entry(page, title=marker, content='第一条下载测试内容。', category='notes')
    go_export(page)
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=all]')
    page.check('input[name=ex-mode][value=ai]')
    page.check('input[name=ex-format][value=md]')
    page.click('#export-build')
    page.wait_for_selector('#export-text:not(:empty)')
    with page.expect_download() as download:
        page.click('#export-download')
    markdown = tmp_path / 'export.md'
    download.value.save_as(str(markdown))
    body = markdown.read_text(encoding='utf-8')
    assert '我的个人背景资料' in body
    assert marker in body, 'the entry this test created must be in the export'

    page.check('input[name=ex-mode][value=backup]')
    page.check('input[name=ex-format][value=json]')
    page.click('#export-build')
    page.wait_for_timeout(500)
    with page.expect_download() as download:
        page.click('#export-download')
    payload_path = tmp_path / 'export.json'
    download.value.save_as(str(payload_path))
    payload = json.loads(payload_path.read_text(encoding='utf-8'))
    assert payload['format'] == 'personal-context'
    assert payload['credentials_included'] is False
    assert payload['entry_count'] >= 2
    assert all('content' in entry for entry in payload['entries'])


def test_e2e07_copy_to_clipboard(page):
    context = page.context
    context.grant_permissions(['clipboard-read', 'clipboard-write'])
    go_export(page)
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=all]')
    page.click('#export-build')
    page.wait_for_selector('#export-text:not([hidden])')
    page.click('#export-copy')
    page.wait_for_timeout(600)
    expect(page.locator('#notice')).to_contain_text('已复制')
    copied = page.evaluate('navigator.clipboard.readText()')
    assert '我的个人背景资料' in copied


# --------------------------------------------------------------------------- #
# E2E-08 delete
# --------------------------------------------------------------------------- #

def test_e2e08_delete_asks_then_removes(page):
    add_entry(page, title='待删除条目', content='这条等一下会被删掉。', category='notes')
    page.fill('#lib-search', '待删除条目')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("删除")')
    page.wait_for_selector('dialog[open]:has-text("删除这条上下文")')
    page.click('dialog[open] button:has-text("取消")')
    page.wait_for_timeout(300)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1)

    page.click('#lib-detail button:has-text("删除")')
    page.wait_for_selector('dialog[open]:has-text("删除这条上下文")')
    page.click('dialog[open] button:has-text("删除")')
    page.wait_for_timeout(900)
    expect(page.locator('#lib-list .lib-item')).to_have_count(0)

    page.reload()
    page.wait_for_selector('#nav', state='visible')
    go(page, 'library')
    page.fill('#lib-search', '待删除条目')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list .lib-item')).to_have_count(0)


def test_e2e08_delete_does_not_touch_neighbours(page):
    add_entry(page, title='邻居甲', content='甲的内容', category='notes')
    add_entry(page, title='邻居乙', content='乙的内容', category='notes')
    go(page, 'library')
    page.fill('#lib-search', '邻居甲')
    page.wait_for_timeout(600)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("删除")')
    page.wait_for_selector('dialog[open]:has-text("删除这条上下文")')
    page.click('dialog[open] button:has-text("删除")')
    page.wait_for_timeout(900)
    page.fill('#lib-search', '邻居乙')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1)


# --------------------------------------------------------------------------- #
# E2E-09 error handling
# --------------------------------------------------------------------------- #

def test_e2e09_empty_content_is_refused_inline(page):
    go(page, 'library')
    page.click('#lib-new')
    page.wait_for_selector('#editor[open]')
    page.fill('#ed-content', '   ')
    page.click('#ed-save')
    page.wait_for_timeout(400)
    expect(page.locator('#ed-error')).to_be_visible()
    expect(page.locator('#ed-error')).to_contain_text('请先写一点内容')
    expect(page.locator('#editor')).to_have_attribute('open', '')
    page.click('#ed-cancel')


def test_e2e09_oversized_content_is_refused_before_saving(page):
    go(page, 'library')
    page.click('#lib-new')
    page.wait_for_selector('#editor[open]')
    page.fill('#ed-content', '字' * 8100)
    page.click('#ed-save')
    page.wait_for_timeout(500)
    expect(page.locator('#ed-error')).to_contain_text('8000')
    page.click('#ed-cancel')


def test_e2e09_offline_api_surfaces_an_error_not_a_false_success(page, server):
    go(page, 'library')
    page.route('**/api/action/context-create', lambda route: route.abort())
    page.click('#lib-new')
    page.wait_for_selector('#editor[open]')
    page.fill('#ed-content', '这条不会保存成功。')
    page.click('#ed-save')
    page.wait_for_timeout(800)
    expect(page.locator('#ed-error')).to_be_visible()
    expect(page.locator('#editor')).to_have_attribute('open', '')
    page.unroute('**/api/action/context-create')
    page.click('#ed-cancel')


def test_e2e09_builtin_category_cannot_be_moved(page):
    add_entry(page, title='分类固定测试', content='这是一条 AI 会读到的事实。', category='profile.interests')
    go(page, 'library')
    page.fill('#lib-search', '分类固定测试')
    page.wait_for_timeout(600)
    page.click('#lib-list .lib-item >> nth=0')
    page.click('#lib-detail button:has-text("修改")')
    page.wait_for_selector('#editor[open]')
    page.select_option('#ed-category', 'notes')
    page.click('#ed-save')
    page.wait_for_timeout(600)
    expect(page.locator('#ed-error')).to_contain_text('分类由系统固定')
    page.click('#ed-cancel')


# --------------------------------------------------------------------------- #
# E2E-10 privacy
# --------------------------------------------------------------------------- #

def test_e2e10_state_api_does_not_return_credentials(page):
    payload = page.evaluate("async () => (await fetch('/api/state')).json()")
    text = json.dumps(payload, ensure_ascii=False)
    for forbidden in ('digest', 'pcp_', 'token', 'password', 'authorization'):
        assert forbidden not in text.lower(), f'{forbidden} leaked into /api/state'
    for client in payload['clients']:
        assert 'digest' not in client


def test_e2e10_export_respects_selection_and_leaves_no_trace_in_urls(page):
    # Create the row this test exports, so it does not depend on another test
    # having run first.
    marker = '导出选择样本'
    add_entry(page, title=marker, content='只用于导出选择测试的内容。', category='notes')
    go_export(page)
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    with page.expect_request(lambda r: '/api/action/export-build' in r.url) as captured:
        page.check('input[name=ex-scope][value=pick]')
        page.fill('#ex-filter', marker)
        page.wait_for_timeout(400)
        assert page.locator('#ex-list input[type=checkbox]').count() == 1
        page.click('#export-build')
    body = json.loads(captured.value.post_data)
    assert 'ids' in body, 'a picked export must send explicit ids'
    assert len(body['ids']) == 1, 'only the picked entry may be requested'
    assert page.url.endswith('/'), 'exported content must never end up in the URL'


def test_e2e10_no_console_errors_across_a_full_session(page):
    go(page, 'overview')
    go(page, 'library')
    go_export(page)
    go(page, 'connect')
    go(page, 'settings')
    assert page.pac_errors == [], f'console errors: {page.pac_errors}'


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

def test_settings_lists_categories_on_direct_navigation(page):
    """Regression: the category manager stayed blank until a manual refresh,
    because only refresh() repainted it and opening the page did not."""
    go(page, 'settings')
    rows = page.locator('#category-list > div')
    expect(rows.first).to_be_visible(timeout=10000)
    assert rows.count() >= 12, f'expected the built-in categories, got {rows.count()}'
    manager = page.locator('#category-list')
    expect(manager).to_contain_text('称呼')
    expect(manager).to_contain_text('本地笔记')
    expect(manager).to_contain_text('系统分类')


def test_category_can_be_renamed_through_a_dialog(page):
    """Renaming used window.prompt(), which looks nothing like the rest of the app."""
    go(page, 'settings')
    page.fill('#category-new', '临时分类')
    page.click('#category-add')
    page.wait_for_timeout(800)
    row = page.locator('#category-list > div:has-text("临时分类")')
    expect(row).to_be_visible()
    row.locator('button:has-text("改名")').click()
    page.wait_for_selector('dialog[open]:has-text("给分类改个名字")')
    page.fill('dialog[open] input', '改过名的分类')
    page.click('dialog[open] button:has-text("保存")')
    page.wait_for_timeout(900)
    expect(page.locator('#category-list')).to_contain_text('改过名的分类')
    # An empty name must be refused in the dialog, not silently accepted.
    page.locator('#category-list > div:has-text("改过名的分类") button:has-text("改名")').click()
    page.wait_for_selector('dialog[open]:has-text("给分类改个名字")')
    page.fill('dialog[open] input', '   ')
    page.click('dialog[open] button:has-text("保存")')
    page.wait_for_timeout(300)
    expect(page.locator('dialog[open] .callout.danger')).to_contain_text('不能为空')
    page.click('dialog[open] button:has-text("取消")')
    page.wait_for_timeout(400)
    expect(page.locator('#category-list')).to_contain_text('改过名的分类')


def test_settings_shows_real_storage_path_and_counts(page):
    go(page, 'settings')
    storage = page.locator('#set-storage')
    expect(storage).to_contain_text('数据目录')
    expect(storage).to_contain_text('占用空间')
    expect(storage).to_contain_text('上下文总数')


# --------------------------------------------------------------------------- #
# Responsive layout + screenshots
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize('size', ['desktop', 'tablet', 'phone'])
def test_responsive_layout_has_no_horizontal_overflow(browser, server, size):
    width, height = VIEWPORTS[size]
    context = browser.new_context(viewport={'width': width, 'height': height}, locale='zh-CN')
    page = context.new_page()
    login(page, server)
    SHOTS.mkdir(parents=True, exist_ok=True)
    for name in ('overview', 'library', 'settings'):
        go(page, name)
        page.wait_for_timeout(400)
        if name == 'settings':
            # 导出区块已并入设置，窄窗口下同样不允许横向溢出。
            page.locator('#set-export').scroll_into_view_if_needed()
        overflow = page.evaluate(
            'document.documentElement.scrollWidth - document.documentElement.clientWidth')
        assert overflow <= 2, f'{size}/{name} overflows horizontally by {overflow}px'
        page.screenshot(path=str(SHOTS / f'{name}-{size}.png'), full_page=False)
    context.close()
