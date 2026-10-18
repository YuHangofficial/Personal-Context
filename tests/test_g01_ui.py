"""PAC-G01 · Gate 3：最小前端适配的浏览器验收。

只验证三件事，不动 The Living Archive 的布局与六大模块：

* 连接表单不再预选「全部类别」或「允许写入」——授权是所有者的勾选结果；
* AI 读取模块如实显示授权结果：没有授权任何内容的 AI 被明确标注，
  不会显示成「可读」；
* 外部来源的状态说真话：来源不可访问、普通同步失败、文件被删除是三件事，
  不可访问/同步失败时说明「没有删除任何东西」。

服务端是真实进程，数据全是合成的临时目录；页面状态来自真实后端。
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip('playwright.sync_api', reason='playwright not installed')
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from pac.bus.worker import step  # noqa: E402
from pac.profile import Store  # noqa: E402
from pac.sources import Sources  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    work = tmp_path_factory.mktemp('pac-g01-ui')
    data = work / 'data'
    store = Store(data)
    sources = Sources(store)
    # 一个旧式连接：只带「可触及画像」的旧标记，没有任何授权证据 ⇒ 显式全拒绝。
    store.connect('codex', profile=True)
    # 来源 A：本地文件夹后来整个消失 ⇒ 来源不可访问（阻断，不是删除）。
    gone = work / 'notes-gone'
    gone.mkdir()
    (gone / 'a.md').write_text('# 笔记 A', encoding='utf-8')
    blocked = sources.configure('localdir', '会消失的文件夹', str(gone), {})['source']
    step(store.bus, source=blocked)
    shutil.rmtree(gone)
    with store.bus.db() as db:
        db.execute('UPDATE jobs SET due=0 WHERE source=?', (blocked,))
    assert step(store.bus, source=blocked)['status'] == 'blocked'
    # 来源 B：一次普通的同步失败 ⇒ 暂停提供并等待自动重试（不是阻断，也不是删除）。
    steady = work / 'notes-steady'
    steady.mkdir()
    (steady / 'b.md').write_text('# 笔记 B', encoding='utf-8')
    failing = sources.configure('localdir', '同步出错的文件夹', str(steady), {})['source']
    job = store.bus.claim(failing)
    store.bus.fail(job, 'sync_error_OSError', suspend=True)

    port = free_port()
    log = open(work / 'server.log', 'w', encoding='utf-8')
    process = subprocess.Popen(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(data), 'manage',
         '--port', str(port), '--no-browser', '--test-mode'],
        cwd=str(ROOT), env={**os.environ, 'PAC_DATA_DIR': str(data), 'PYTHONIOENCODING': 'utf-8'},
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
    yield {'work': work, 'data': data, 'url': url, 'blocked': blocked, 'failing': failing}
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
    errors = []
    page.pac_errors = errors
    page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}')
            if m.type == 'error' else None)
    page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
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


def test_the_connect_form_starts_with_nothing_authorized(page):
    go(page, 'connect')
    page.click('#add-agent summary')
    assert page.locator('#categories input[type=checkbox]').count() == 10
    assert page.locator('#categories input:checked').count() == 0       # 不预选任何类别
    assert not page.locator('#can-write').is_checked()                  # 不预选写入
    expect(page.locator('#categories')).to_contain_text('默认一个都不选')
    page.click('#connect-preview')                                      # 什么都没勾就往下走
    expect(page.locator('#notice')).to_contain_text('请至少勾选一个允许它了解的类别')
    assert page.locator('#connection-preview').is_hidden()              # 没有生成任何配置预览
    page.check('#categories input[value="profile.goals"]')
    page.click('#connect-preview')
    page.wait_for_selector('#connection-preview:not([hidden])')
    assert page.pac_errors == []


def test_access_module_shows_that_an_unauthorized_ai_reads_nothing(page):
    go(page, 'access')
    page.wait_for_selector('#access-body:not([hidden])')
    entry = page.locator('#access-clients button').first
    expect(entry).to_contain_text('尚未授权任何内容')                    # 不是「可读 N 类」
    entry.click()
    detail = page.locator('#access-detail')
    expect(detail).to_contain_text('目前没有授权它读取任何类别，所以它读到的内容是空的')
    expect(detail).to_contain_text('当前授权结果：可读 0 类 · 只读，不能写入')
    assert detail.locator('.chips input:checked').count() == 0
    # 后端计算的「它实际能读到什么」与授权结果一致：什么都读不到。
    detail.locator('details summary', has_text='显示它实际能读到的内容').click()
    expect(detail).to_contain_text('（它现在什么都读不到）')
    # 所有者在这里勾选并保存，才形成显式授权。
    detail.locator('.chips input[value="profile.goals"]').check()
    page.click('#access-detail button.primary')
    expect(page.locator('#notice')).to_contain_text('权限已保存')
    page.wait_for_selector('#access-clients button:has-text("可读 1 类")')
    expect(page.locator('#access-detail')).to_contain_text('当前授权结果：可读 1 类 · 只读，不能写入')
    assert page.pac_errors == []


def source_card(page, source):
    return page.locator(f'#source-list article[data-source-id="{source}"]')


def test_sources_tell_the_truth_about_failures_without_claiming_deletion(page, world):
    go(page, 'connect')
    page.wait_for_selector('#source-list article')
    blocked = source_card(page, world['blocked'])
    expect(blocked).to_contain_text('已暂停：文件夹不可访问')
    expect(blocked).to_contain_text('找不到这个文件夹')
    expect(blocked).to_contain_text('没有删除任何东西')
    failing = source_card(page, world['failing'])
    expect(failing).to_contain_text('已暂停：上次检查没成功，会自动重试')
    expect(failing).to_contain_text('这不是资料被删除')
    for card in (blocked, failing):
        assert '已删除' not in card.inner_text()
        assert '最近更新过' not in card.inner_text()       # 失败的来源不能显示成「最近更新过」
    assert page.pac_errors == []
