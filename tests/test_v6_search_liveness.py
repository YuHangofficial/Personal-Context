"""V6 - a search typed while something else is running must still take effect.

Found by chasing a flaky inherited test. The cause was not the test: the search
debounce went through the same `busy` guard that stops two *actions* overlapping,
and that guard silently drops the call. Typing while a save or refresh was in
flight did nothing at all - the list kept its previous results and no error
appeared. A real user would hit this by typing straight after saving something.

This test forces the overlap on purpose: it delays the API so a request is still
in flight, then types.
"""
from __future__ import annotations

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

ROOT = Path(__file__).resolve().parents[1]

UNIQUE = '独有的搜索目标词'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    work = tmp_path_factory.mktemp('v6-search')
    data = work / 'data'
    store = Store(data)
    context = ContextService(store)
    context.create(f'{UNIQUE} 的这一条应当被搜到', category='notes', title='目标条目')
    for index in range(6):
        context.create(f'无关的条目内容 {index}', category='notes', title=f'其他 {index}')

    port = free_port()
    log = open(work / 'server.log', 'w', encoding='utf-8')
    process = subprocess.Popen(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(data), 'manage',
         '--port', str(port), '--no-browser', '--test-mode'],
        cwd=str(ROOT), env={**os.environ, 'PAC_DATA_DIR': str(data)},
        stdout=log, stderr=subprocess.STDOUT)
    url = f'http://127.0.0.1:{port}'
    for _ in range(240):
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


def test_a_search_typed_during_another_request_still_applies(browser, world):
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    page.click('#nav [data-page="library"]')
    page.wait_for_selector('#lib-list .lib-item', timeout=20000)
    page.wait_for_timeout(500)

    # Hold every context read open long enough that the next click overlaps it.
    page.route('**/api/context*',
               lambda route: (time.sleep(1.5), route.continue_()))

    # Start a slow filter, then type immediately - the search arrives mid-flight.
    page.locator('#lib-categories button[data-category]:not([data-category="all"])').first.click()
    page.fill('#lib-search', UNIQUE)

    # The search must win once everything settles.
    expect(page.locator('#lib-list .lib-item')).to_have_count(1, timeout=25000)
    expect(page.locator('#lib-list')).to_contain_text('目标条目')
    page.unroute('**/api/context*')
    context.close()


def test_clearing_the_search_during_a_request_restores_the_list(browser, world):
    context = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
    page = context.new_page()
    sign_in(page, world)
    page.click('#nav [data-page="library"]')
    page.wait_for_selector('#lib-list .lib-item', timeout=20000)

    page.fill('#lib-search', UNIQUE)
    expect(page.locator('#lib-list .lib-item')).to_have_count(1, timeout=20000)

    page.route('**/api/context*',
               lambda route: (time.sleep(1.2), route.continue_()))
    page.locator('#lib-sort').select_option('title')     # one slow update in flight
    page.fill('#lib-search', '')                          # and a clear on top of it

    expect(page.locator('#lib-list .lib-item')).to_have_count(7, timeout=25000)
    page.unroute('**/api/context*')
    context.close()
