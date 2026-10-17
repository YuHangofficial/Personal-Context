"""Data must survive a full server restart, not just a page reload.

The other suites prove the database is durable at the storage layer. This one
proves the running product is: write through the real UI, kill the server
process, start a new one on the same directory, and read the entry back.

Synthetic data only, in a throwaway directory.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip('playwright.sync_api', reason='playwright not installed')
from playwright.sync_api import expect, sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

TITLE = '重启后仍然存在的条目'
CONTENT = '这条内容写在重启之前，用来证明数据真的落到了磁盘上。'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Server:
    """One uvicorn process bound to a fixed data directory."""

    def __init__(self, data_dir, port):
        self.data_dir = Path(data_dir)
        self.port = port
        self.url = f'http://127.0.0.1:{port}'
        self.proc = None

    def start(self):
        env = {**os.environ, 'PAC_DATA_DIR': str(self.data_dir)}
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(self.data_dir),
             'manage', '--port', str(self.port), '--no-browser', '--test-mode'],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 45
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError('server exited during start-up')
            try:
                urllib.request.urlopen(self.url + '/', timeout=1)
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.25)
        raise RuntimeError('server did not come up')

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


def sign_in(page, server):
    page.goto(server.url + '/')
    page.click('#login details summary')
    page.set_input_files('#login-file', str(server.data_dir / 'admin-login.key'))
    page.click('#login-button')
    page.wait_for_selector('#nav', state='visible', timeout=15000)
    page.wait_for_selector('#ov-body:not([hidden])', timeout=15000)


def test_entries_survive_a_server_restart(tmp_path):
    data = tmp_path / 'data'
    port = free_port()
    server = Server(data, port)
    server.start()
    try:
        key_before = (data / 'admin-login.key').read_text(encoding='utf-8')

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context(locale='zh-CN')

            # --- write through the real UI ---------------------------------
            page = context.new_page()
            sign_in(page, server)
            page.click('#nav [data-page="library"]')
            page.click('#lib-new')
            page.wait_for_selector('#editor[open]')
            page.fill('#ed-title', TITLE)
            page.select_option('#ed-category', 'profile.goals')
            page.fill('#ed-content', CONTENT)
            page.fill('#ed-tags', '持久化, 测试')
            page.click('#ed-save')
            page.wait_for_selector('#editor', state='hidden', timeout=10000)
            page.fill('#lib-search', TITLE)
            page.wait_for_timeout(700)
            assert page.locator('#lib-list .lib-item').count() == 1
            page.close()

            # --- kill the process ------------------------------------------
            server.stop()
            time.sleep(0.5)
            server = Server(data, port)
            server.start()

            # --- a brand new browser session must see it -------------------
            page = context.new_page()
            sign_in(page, server)
            page.click('#nav [data-page="library"]')
            page.fill('#lib-search', TITLE)
            page.wait_for_timeout(800)
            assert page.locator('#lib-list .lib-item').count() == 1, \
                'the entry did not survive the restart'
            page.click('#lib-list .lib-item >> nth=0')
            # renderLibrary() is async; expect() retries until the pane repaints.
            detail = page.locator('#lib-detail')
            expect(detail).to_contain_text(CONTENT)
            expect(detail).to_contain_text('持久化')
            expect(detail).to_contain_text('AI 会读到')

            # The login key is rotated on every start, so a key someone saw once
            # cannot be replayed later. sign_in() above already proves the new one
            # works; pin the rotation itself so it is not dropped by accident.
            key_after = (data / 'admin-login.key').read_text(encoding='utf-8')
            assert key_after.strip(), 'no login key was written'
            assert key_after != key_before, 'the login key was reused across restarts'

            # The data really lives in the directory the user was told about.
            assert (data / 'memory.sqlite3').exists()
            assert (data / 'bus' / 'bus.sqlite3').exists()
            context.close()
            browser.close()
    finally:
        server.stop()


def test_search_index_is_rebuilt_from_disk_not_memory(tmp_path):
    """A restart must not lose the ability to search what is already stored."""
    import subprocess as sp
    data = tmp_path / 'data'
    python = sys.executable
    env = {**os.environ, 'PAC_DATA_DIR': str(data)}
    for _ in range(2):
        sp.run([python, str(ROOT / 'main.py'), '--data-dir', str(data), 'doctor'],
               cwd=str(ROOT), env=env, check=True, capture_output=True)
    from pac.context import ContextService
    from pac.profile import Store
    service = ContextService(Store(data))
    service.create('这一条用来验证跨进程的可搜索性。', category='notes', title='跨进程搜索')
    reopened = ContextService(Store(data))
    assert reopened.list_entries(query='跨进程')['total'] == 1
    assert reopened.list_entries(query='可搜索性')['total'] == 1
    assert reopened.list_entries(query='不存在的词')['total'] == 0
    assert json.loads(json.dumps(reopened.overview()))['total'] == 1
