"""PAC-P2-A01 UI journeys in a real browser against a real server.

Covers the acceptance paths the new pages drive: AI 写入 (prompt generation +
report import into the review queue), approval, AI 读取 (entry deny with real
backend effect + access preview), and refresh persistence. Synthetic data only.
"""
from __future__ import annotations

import json
import os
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
from pac.profile import Store  # noqa: E402
from pac.store import PROFILE_KEYS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    work = tmp_path_factory.mktemp('p2-ui')
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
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
    yield {'work': work, 'data': data, 'url': url, 'store': store,
           'context': context, 'credential': credential}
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
    # 等待会话完全就绪（总览渲染完成）再进入测试：导航在 enter() 数据加载
    # 完成前已可见，过早点击动作会被 run() 的 busy 锁静默丢弃（竞态）。
    page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)
    yield page
    context.close()


def go(page, name):
    page.click(f'#nav [data-page="{name}"]')
    page.wait_for_selector(f'#{name}:not([hidden])')


def test_new_pages_load_without_console_errors(page):
    go(page, 'collect')
    page.wait_for_selector('#collect-generate:not([disabled])')
    go(page, 'access')
    page.wait_for_selector('#access-clients .lib-item')
    go(page, 'library')
    page.wait_for_selector('#lib-view')
    assert page.pac_errors == [], page.pac_errors


def test_collect_prompt_and_report_import_reach_the_review_queue(page, world):
    go(page, 'collect')
    page.click('#collect-generate')
    # CSP 禁止 wait_for_function（unsafe-eval），改用 expect 轮询 DOM。
    expect(page.locator('#collect-prompt')).not_to_have_value('', timeout=15000)
    assert 'personal-context/memory-report' in page.locator('#collect-prompt').input_value()
    page.click('#collect-fill-sample')
    page.click('#collect-import')
    page.wait_for_selector('#collect-import-result:has-text("已进入待审核队列")')
    # 真实数据已进入审核队列。
    assert len(world['store'].pending()) == 1


def test_approval_writes_the_imported_fact(page, world):
    go(page, 'settings')
    page.wait_for_selector('#pending-list article', timeout=20000)
    page.locator('#pending-list article').first.locator('button:has-text("对，记住这些")').click()
    page.wait_for_timeout(1500)
    contents = [item['content'] for item in world['store'].profile(None)['items']]
    assert any('Rust' in content for content in contents)


def test_access_entry_deny_changes_what_the_ai_really_reads(page, world):
    token = world['credential']['token']
    before = {item['id'] for item in world['store'].profile(token)['items']}
    assert before
    go(page, 'access')
    page.wait_for_selector('#access-detail .access-row input')
    first = page.locator('#access-detail .access-row input').first
    first.uncheck()
    page.wait_for_timeout(800)
    after = {item['id'] for item in world['store'].profile(token)['items']}
    assert len(after) == len(before) - 1
    # 重新勾选恢复。
    page.locator('#access-detail .access-row input').first.check()
    page.wait_for_timeout(800)
    restored = {item['id'] for item in world['store'].profile(token)['items']}
    assert restored == before


def test_refresh_persists_real_data(page, world):
    go(page, 'library')
    page.wait_for_selector('#lib-list .lib-item')
    page.reload()
    page.wait_for_selector('#nav', state='visible', timeout=30000)
    go(page, 'library')
    page.wait_for_selector('#lib-list .lib-item')
    text = page.locator('#lib-list').inner_text()
    assert 'Rust' in text
    assert page.pac_errors == [], page.pac_errors
