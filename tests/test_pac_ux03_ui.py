"""PAC-UX-03 导航收束的浏览器验收。

做决定 / 导入 / 导出不再是独立导航页：侧边栏只保留六大模块 + Red Pill +
主题切换；三个功能分别归位到总览、连接中心与设置的数据管理。这些测试在
真实浏览器里对着真实服务验证归位后的入口可用、旧记录仍然可访问、后端能力
没有被降级。合成数据，只写临时目录。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip('playwright.sync_api', reason='playwright not installed')
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from pac.context import ContextService  # noqa: E402
from pac.decision import DecisionService  # noqa: E402
from pac.profile import Store  # noqa: E402
from pac.store import PROFILE_KEYS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

SIX_MODULES = ['overview', 'collect', 'access', 'library', 'connect', 'settings']


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    work = tmp_path_factory.mktemp('pac-ux03-ui')
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
    store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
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
    yield {'work': work, 'data': data, 'url': url, 'store': store}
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


@pytest.fixture
def page(browser, world):
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')
    page = context.new_page()
    collected = []
    page.pac_errors = collected
    page.on('console', lambda m: collected.append(f'console.{m.type}: {m.text}')
            if m.type == 'error' else None)
    page.on('pageerror', lambda e: collected.append(f'pageerror: {e}'))
    page.goto(world['url'] + '/')
    page.click('#login details summary')
    page.set_input_files('#login-file', str(world['data'] / 'admin-login.key'))
    page.click('#login-button')
    page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)
    yield page
    context.close()


def go(page, name):
    page.click(f'#nav [data-page="{name}"]')
    page.wait_for_selector(f'#{name}:not([hidden])')


def test_sidebar_has_exactly_six_modules_with_redpill_and_theme_at_bottom(page):
    layout = page.evaluate('''() => {
        const items = [...document.querySelectorAll('#nav > *')];
        return {
            pages: items.map(el => el.dataset.page).filter(Boolean),
            texts: [...document.querySelectorAll('#nav .rail-item span')].map(el => el.textContent),
            redpill: items.findIndex(el => el.id === 'rail-redpill'),
            theme: items.findIndex(el => el.id === 'theme-toggle'),
            lastPage: items.reduce((max, el, i) => el.dataset.page ? i : max, -1),
        };
    }''')
    assert layout['pages'] == SIX_MODULES, '一级导航必须且只能是六大模块'
    assert layout['texts'] == ['总览', 'AI 写入', 'AI 读取', '人生档案', '连接中心', '设置',
                               'Red Pill', '主题'], layout['texts']
    assert layout['redpill'] > layout['lastPage'], 'Red Pill 必须位于侧边栏底部'
    assert layout['theme'] > layout['lastPage'], '主题切换必须位于侧边栏底部'
    assert page.pac_errors == [], page.pac_errors


def test_overview_decision_entry_opens_v7_flow_and_records_survive_reload(page, world):
    # 总览里有清晰的决策入口。
    expect(page.locator('#ov-decision-open')).to_be_visible()
    page.click('#ov-decision-open')
    page.wait_for_selector('#decisions:not([hidden])', timeout=15000)
    expect(page.locator('#ov-body')).to_be_hidden()

    # 走真实 V7 决策流程：新建问题。
    page.fill('#decision-question', '下个月应该优先学什么？')
    page.click('#decision-create-form button[type="submit"]')
    page.wait_for_selector('#decision-list .decision-list-item', timeout=15000)
    expect(page.locator('#decision-list')).to_contain_text('下个月应该优先学什么？')
    # 后端真实写入了决策记录。
    assert DecisionService(world['store']).list()['items'][0]['question'] == \
        '下个月应该优先学什么？'

    # 返回总览后，总览本体恢复可见。
    page.click('#decision-close')
    expect(page.locator('#decisions')).to_be_hidden()
    expect(page.locator('#ov-body')).to_be_visible()

    # 刷新后重新进入：以前的决策记录仍然可访问（移除导航入口不等于删除数据）。
    page.reload()
    page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)
    page.click('#ov-decision-open')
    page.wait_for_selector('#decision-list .decision-list-item', timeout=15000)
    expect(page.locator('#decision-list')).to_contain_text('下个月应该优先学什么？')
    assert page.pac_errors == [], page.pac_errors


def test_all_navigation_targets_point_at_the_six_modules(page):
    targets = page.evaluate('''() => ({
        pages: [...document.querySelectorAll('#nav [data-page]')].map(b => b.dataset.page),
        gotos: [...document.querySelectorAll('[data-goto]')].map(b => b.dataset.goto),
    })''')
    assert set(targets['pages']) <= set(SIX_MODULES)
    # 三个旧页面编号不再出现在任何跳转目标里，只能由内部重定向处理。
    assert not ({'decisions', 'import', 'export'} & set(targets['gotos'])), targets

    # 总览的“导出给 AI”应落到设置的数据管理导出区块。
    page.click('button[data-goto="settings"][data-focus="set-export"]')
    page.wait_for_selector('#settings:not([hidden])')
    expect(page.locator('#data-management')).to_be_visible()
    expect(page.locator('#set-export')).to_be_visible()
    top = page.locator('#set-export').evaluate('el => el.getBoundingClientRect().top')
    assert -2 <= top < 1000, f'导出区块没有滚进视口: top={top}'
    assert page.pac_errors == [], page.pac_errors


def test_legacy_page_ids_redirect_to_new_homes(page):
    # 旧页面编号（做决定/导入/导出）仍然有效，由内部安全重定向到新归位。
    # page() 是全局函数，历史深链接或旧代码若仍调用这些编号，行为明确可测。
    page.evaluate("page('export')")
    page.wait_for_selector('#settings:not([hidden])')
    expect(page.locator('#data-management')).to_be_visible()

    page.evaluate("page('import')")
    page.wait_for_selector('#connect:not([hidden])')
    expect(page.locator('#import-block')).to_be_visible()

    page.evaluate("page('decisions')")
    page.wait_for_selector('#decisions:not([hidden])')
    expect(page.locator('#ov-body')).to_be_hidden()
    page.click('#decision-close')
    expect(page.locator('#ov-body')).to_be_visible()
    assert page.pac_errors == [], page.pac_errors


def test_file_import_lives_in_connect_and_still_writes_real_data(page, world, tmp_path):
    sample = tmp_path / 'ux03-notes.md'
    sample.write_text('# 读书计划\n每周读一章系统设计教材。\n', encoding='utf-8')
    go(page, 'connect')
    expect(page.locator('#import-block')).to_be_visible()
    page.locator('#import-block').scroll_into_view_if_needed()
    page.set_input_files('#import-file', str(sample))
    page.wait_for_selector('#import-preview:not([hidden])', timeout=15000)
    expect(page.locator('#import-summary')).to_contain_text('1 条')
    page.click('#import-apply')
    page.wait_for_selector('#library:not([hidden])', timeout=15000)
    page.fill('#lib-search', '读书计划')
    page.wait_for_timeout(600)
    expect(page.locator('#lib-list')).to_contain_text('读书计划')
    # 后端真实写入，而不是只有界面变化。
    contents = ' '.join(item['content'] for item in world['store'].profile(None)['items'])
    assert '每周读一章系统设计教材' in contents
    # 以前的导入历史仍然显示。
    go(page, 'connect')
    expect(page.locator('#import-history-block')).to_be_visible()
    expect(page.locator('#import-history')).to_contain_text('ux03-notes.md')
    assert page.pac_errors == [], page.pac_errors


def test_ai_report_file_import_in_collect_reaches_the_review_queue(page, world, tmp_path):
    report = tmp_path / 'memory-report.json'
    report.write_text(json.dumps({
        'protocol': 'personal-context/memory-report', 'version': 1,
        'agent': {'name': 'codex'},
        'reports': [{
            'operation': 'create', 'category': 'profile.skills',
            'content': '用户开始学习 Rust，正在读官方书第一章。',
            'evidence': '用户在本轮对话中说明了当前学习方向',
            'reason': '长期学习内容', 'confidence': 'stated', 'tags': ['学习'],
        }],
    }, ensure_ascii=False), encoding='utf-8')
    go(page, 'collect')
    page.set_input_files('#collect-report-file', str(report))
    expect(page.locator('#collect-report')).not_to_have_value('', timeout=15000)
    page.click('#collect-import')
    page.wait_for_selector('#collect-import-result:has-text("已进入待审核队列")', timeout=15000)
    # 与粘贴路径完全相同的服务端校验与审核队列。
    assert len(world['store'].pending()) == 1
    assert page.pac_errors == [], page.pac_errors


def test_export_lives_in_settings_data_management(page):
    go(page, 'settings')
    expect(page.locator('#data-management')).to_be_visible()
    page.locator('#set-export').scroll_into_view_if_needed()
    page.wait_for_selector('#ex-list[data-ready="ready"]', state='attached', timeout=20000)
    page.check('input[name=ex-scope][value=all]')
    page.click('#export-build')
    page.wait_for_selector('#export-text:not(:empty)', timeout=10000)
    text = page.locator('#export-text').inner_text()
    assert '我是一名计算机专业本科生' in text, '真实数据必须出现在导出预览里'
    # 模块级服务是共享状态，之前测试写入的数据也会计入总数，只断言格式。
    expect(page.locator('#export-summary')).to_contain_text(re.compile(r'共 \d+ 条'))
    assert page.pac_errors == [], page.pac_errors


def test_narrow_window_decision_view_and_settings_do_not_overflow(browser, world):
    context = browser.new_context(viewport={'width': 375, 'height': 760}, locale='zh-CN')
    page = context.new_page()
    page.goto(world['url'] + '/')
    page.click('#login details summary')
    page.set_input_files('#login-file', str(world['data'] / 'admin-login.key'))
    page.click('#login-button')
    page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)
    page.click('#ov-decision-open')
    page.wait_for_selector('#decisions:not([hidden])', timeout=15000)
    overflow = page.evaluate(
        'document.documentElement.scrollWidth - document.documentElement.clientWidth')
    assert overflow <= 2, f'决策视图在窄窗口横向溢出 {overflow}px'
    page.click('#decision-close')
    page.click('#nav [data-page="settings"]')
    page.locator('#set-export').scroll_into_view_if_needed()
    overflow = page.evaluate(
        'document.documentElement.scrollWidth - document.documentElement.clientWidth')
    assert overflow <= 2, f'数据管理在窄窗口横向溢出 {overflow}px'
    context.close()


def test_new_navigation_walk_leaves_no_console_errors(page):
    for name in SIX_MODULES:
        go(page, name)
        expect(page.locator(f'#{name}')).to_be_visible()
    # 归位后的三个功能入口逐一打开。
    go(page, 'overview')
    page.click('#ov-decision-open')
    page.wait_for_selector('#decisions:not([hidden])', timeout=15000)
    page.click('#decision-close')
    go(page, 'connect')
    page.locator('#import-block').scroll_into_view_if_needed()
    go(page, 'settings')
    page.locator('#set-export').scroll_into_view_if_needed()
    assert page.pac_errors == [], page.pac_errors
