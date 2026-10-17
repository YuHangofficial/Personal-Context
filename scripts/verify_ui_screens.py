"""正式管理页的真实浏览器验证与截图（PAC-FIX-UI-01 → PAC-UX-03）。

启动全新隔离数据目录的正式服务，逐页截图并断言零控制台错误、导航可用、
窄窗口可读，并验证深浅主题。PAC-UX-03 起侧边栏只有六大模块：做决定并入
总览、文件导入并入连接中心、导出并入设置的数据管理。不写 reports/、
不接触真实数据。截图默认写入系统临时目录；需要保留时用 --out 显式指定
输出目录。

    .\\.venv\\Scripts\\python.exe scripts\\verify_ui_screens.py [--out DIR]
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SHOTS = Path(os.environ.get('PAC_SHOTS_DIR',
                            str(Path(tempfile.gettempdir()) / 'pac-ui-screens')))
PAGES = [
    ('overview', '总览'), ('collect', 'AI 写入'), ('access', 'AI 读取'),
    ('library', '人生档案'), ('connect', '连接中心'), ('settings', '设置'),
]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def seed(data: Path):
    from pac.context import ContextService
    from pac.profile import Store
    from pac.store import PROFILE_KEYS
    store = Store(data)
    context = ContextService(store)
    context.create('一名计算机专业本科生', category='profile.background', title='我的背景')
    context.create('希望从事 AI 基础设施工作', category='profile.occupation', title='工作方向')
    context.create('这个月的学习复盘：Rust 比想象中更需要耐心。', category='复盘记录',
                   title='学习复盘', evidence='用户在人生档案中手动写入的复盘')
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    store.save(credential['token'], 'profile',
               [{'fact_key': 'profile.skills', 'content': '开始学习 Rust',
                 'evidence': '对话中提到'}], 'ui-verify-1')
    from pac.decision import DecisionService
    DecisionService(store).create('下个月应该优先学什么？（示例问题）')
    return store


def main() -> int:
    import argparse
    global SHOTS
    parser = argparse.ArgumentParser(description='正式管理页的真实浏览器验证与截图')
    parser.add_argument('--out', help='截图输出目录（默认写入系统临时目录）')
    args = parser.parse_args()
    if args.out:
        SHOTS = Path(args.out)
    SHOTS.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix='pac-ui-verify-'))
    store = seed(data)
    port = free_port()
    log_path = data / 'server.log'
    with open(log_path, 'w', encoding='utf-8') as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(data),
             'manage', '--port', str(port), '--no-browser', '--test-mode'],
            cwd=str(ROOT),
            env={**__import__('os').environ, 'PAC_DATA_DIR': str(data),
                 'PYTHONIOENCODING': 'utf-8'},
            stdout=log, stderr=subprocess.STDOUT)
    url = f'http://127.0.0.1:{port}'
    try:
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
            raise RuntimeError('server did not start')

        console_errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900},
                                          locale='zh-CN')
            page = context.new_page()
            page.on('console', lambda m: console_errors.append(m.text)
                    if m.type == 'error' else None)
            page.on('pageerror', lambda e: console_errors.append(str(e)))
            page.goto(url + '/')
            page.click('#login details summary')
            page.set_input_files('#login-file', str(data / 'admin-login.key'))
            page.click('#login-button')
            page.wait_for_selector('#nav', state='visible', timeout=30000)
            page.wait_for_selector('#ov-body:not([hidden])', timeout=30000)

            assert page.locator('.rail').count() == 1, '正式侧边栏应为 rail 布局'
            assert page.locator('.rail-brand').inner_text() == 'PC'
            assert page.locator('#test-banner:not([hidden])').count() == 1, '测试模式横幅应可见'
            # PAC-UX-03：一级导航必须且只能是六大模块，Red Pill 与主题留在底部。
            rail = page.evaluate('''() => {
                const items = [...document.querySelectorAll('#nav > *')];
                return {
                    pages: items.map(el => el.dataset.page).filter(Boolean),
                    redpill: items.findIndex(el => el.id === 'rail-redpill'),
                    theme: items.findIndex(el => el.id === 'theme-toggle'),
                    lastPage: items.reduce((m, el, i) => el.dataset.page ? i : m, -1),
                };
            }''')
            assert rail['pages'] == [name for name, _ in PAGES], f'一级导航不符: {rail["pages"]}'
            assert rail['redpill'] > rail['lastPage'] and rail['theme'] > rail['lastPage'], \
                'Red Pill 与主题切换必须位于侧边栏底部'
            # The Living Archive 浅色羊皮纸默认背景（rgb(244,239,228)）。
            body_bg = page.evaluate(
                "getComputedStyle(document.body).backgroundColor")
            assert body_bg == 'rgb(244, 239, 228)', f'浅色背景不符: {body_bg}'

            for page_id, title in PAGES:
                page.click(f'#nav [data-page="{page_id}"]')
                page.wait_for_selector(f'#{page_id}:not([hidden])')
                assert page.locator('#page-title').inner_text() == title
                page.wait_for_timeout(250)
                shot = SHOTS / f'pac-ux03-{page_id}.png'
                page.screenshot(path=str(shot))
                print(f'截图: {shot}')

            # 归位后的三个功能入口。
            page.click(f'#nav [data-page="overview"]')
            page.click('#ov-decision-open')
            page.wait_for_selector('#decisions:not([hidden])', timeout=15000)
            page.wait_for_timeout(250)
            shot = SHOTS / 'pac-ux03-decision-view.png'
            page.screenshot(path=str(shot))
            print(f'截图: {shot}')
            assert page.locator('#decision-list').inner_text().count('下个月应该优先学什么') > 0, \
                '既有决策记录必须保留'
            page.click('#decision-close')

            page.click(f'#nav [data-page="connect"]')
            page.locator('#import-block').scroll_into_view_if_needed()
            page.wait_for_timeout(250)
            shot = SHOTS / 'pac-ux03-import-in-connect.png'
            page.screenshot(path=str(shot))
            print(f'截图: {shot}')

            page.click(f'#nav [data-page="settings"]')
            page.locator('#set-export').scroll_into_view_if_needed()
            page.wait_for_timeout(250)
            shot = SHOTS / 'pac-ux03-export-in-settings.png'
            page.screenshot(path=str(shot))
            print(f'截图: {shot}')

            # 深色主题（总览）。
            page.click(f'#nav [data-page="overview"]')
            page.click('#theme-toggle')
            page.wait_for_timeout(150)
            assert page.evaluate('document.body.dataset.theme') == 'dark'
            dark_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
            assert dark_bg == 'rgb(23, 19, 16)', f'深色背景不符: {dark_bg}'
            page.screenshot(path=str(SHOTS / 'pac-ux03-overview-dark.png'))
            page.click('#theme-toggle')

            # 窄窗口（常见桌面宽度 1000px）。
            page.set_viewport_size({'width': 1000, 'height': 800})
            page.click('#nav [data-page="library"]')
            page.wait_for_timeout(200)
            overflow = page.evaluate(
                'document.documentElement.scrollWidth - document.documentElement.clientWidth')
            assert overflow <= 2, f'窄窗口横向溢出 {overflow}px'
            page.screenshot(path=str(SHOTS / 'pac-ux03-library-narrow.png'))

            # 刷新后仍正确。
            page.reload()
            page.wait_for_selector('#nav', state='visible', timeout=30000)
            page.click('#nav [data-page="settings"]')
            page.wait_for_selector('#set-build dt')
            page.wait_for_timeout(250)

            browser.close()

        assert not console_errors, f'控制台错误: {console_errors}'
        print(f'验证通过：{len(PAGES)} 页截图 + 3 个归位入口 + 深色/窄窗口；零控制台错误。')
        print(f'截图目录: {SHOTS}')
        return 0
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == '__main__':
    raise SystemExit(main())
