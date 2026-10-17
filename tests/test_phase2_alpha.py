"""PAC-P2-A01 Functional Alpha: backend and HTTP-level acceptance.

Covers the real loops the UI now drives: collection prompts, memory-report
import into the review queue, per-client policy updates, entry denies through
HTTP, access overview with legacy-fallback disclosure, reflection notes, and
the local Markdown directory connector. Synthetic throwaway data only.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from pac.bus.worker import step
from pac.context import ContextService
from pac.profile import Store
from pac.store import PROFILE_KEYS
from pac.web import create_app


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def connect(store, name='codex'):
    return store.connect_user(name, can_write=True, categories=sorted(PROFILE_KEYS))


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def make_app(store, tmp_path):
    # 应用必须打开夹具 store 的同一个数据目录，否则动作会查另一个空库。
    client = TestClient(create_app(store.root, 'owner'), base_url='http://127.0.0.1:8798')
    origin = {'Origin': 'http://127.0.0.1:8798'}
    login = client.post('/api/login', json={'secret': 'owner'}, headers=origin)
    assert login.status_code == 200
    csrf = login.json()['csrf']
    return client, origin, csrf


def owner_post(client, origin, csrf, action, payload):
    headers = {**origin, 'X-CSRF-Token': csrf}
    return client.post(f'/api/action/{action}', json=payload, headers=headers)


# ── AI 写入闭环 ─────────────────────────────────────────────────────

def test_collection_prompt_action_returns_a_real_usable_prompt(store, tmp_path):
    client, origin, csrf = make_app(store, tmp_path)
    for mode, window in (('manual', None), ('scheduled', 48)):
        payload = {'mode': mode, 'client': 'codex'}
        if window: payload['window_hours'] = window
        response = owner_post(client, origin, csrf, 'collection-prompt', payload)
        assert response.status_code == 200
        prompt = response.json()['prompt']
        assert 'personal-context/memory-report' in prompt
        assert '不凭空创造资料' in prompt
        if mode == 'scheduled':
            assert str(window) in prompt
            assert '不要再次提交' in prompt


def test_collection_prompt_rejects_bad_inputs(store, tmp_path):
    client, origin, csrf = make_app(store, tmp_path)
    assert owner_post(client, origin, csrf, 'collection-prompt',
                      {'mode': 'scheduled', 'client': 'codex', 'window_hours': 9999}).status_code == 400
    assert owner_post(client, origin, csrf, 'collection-prompt',
                      {'mode': 'bogus', 'client': 'codex'}).status_code == 400


def test_memory_report_import_queues_and_review_applies_dedup(store, tmp_path):
    token = connect(store)['token']
    client, origin, csrf = make_app(store, tmp_path)
    report = {'protocol': 'personal-context/memory-report', 'version': 1,
              'agent': {'name': 'claude-code', 'session': 's1'},
              'reports': [{'operation': 'create', 'category': 'profile.skills',
                           'content': '用户开始学习 Rust。', 'evidence': '对话',
                           'reason': '长期学习内容', 'confidence': 'stated'}]}
    text = json.dumps(report, ensure_ascii=False)
    first = owner_post(client, origin, csrf, 'memory-report-import', {'text': text})
    assert first.status_code == 200
    body = first.json()
    assert body['status'] == 'pending' and body['accepted'] == 1

    # 相同报告再次导入：进入新的待审批次；批准后按内容去重，不产生重复事实。
    second = owner_post(client, origin, csrf, 'memory-report-import', {'text': text})
    assert second.status_code == 200
    assert len(store.pending()) == 2
    # 每次批准都会推进范围版本，下一条必须重新读取 current_revision。
    while store.pending():
        batch = store.pending()[0]
        result = store.review(batch['id'], batch['current_revision'], True)
        assert result['status'] == 'saved'
    current = next(item for item in store.profile(token)['items']
                   if item['fact_key'] == 'profile.skills')
    assert current['content'] == '用户开始学习 Rust。'
    assert current['version'] == 1  # 去重：没有第 2 版


def test_memory_report_import_rejects_malformed_json(store, tmp_path):
    client, origin, csrf = make_app(store, tmp_path)
    response = owner_post(client, origin, csrf, 'memory-report-import', {'text': '{not json'})
    assert response.status_code == 400
    assert store.pending() == []


# ── AI 读取授权 ─────────────────────────────────────────────────────

def test_client_policy_update_changes_capabilities_and_is_audited(store, tmp_path):
    credential = connect(store)
    client, origin, csrf = make_app(store, tmp_path)
    subset = ['profile.background', 'profile.goals']
    response = owner_post(client, origin, csrf, 'client-policy-update',
                          {'client': credential['id'], 'can_write': False,
                           'categories': subset})
    assert response.status_code == 200
    caps = store.capabilities(credential['token'])
    assert caps['can_write'] is False
    assert set(caps['categories']) == set(subset)
    assert any(row['operation'] == 'client:policy-update'
               for row in store.config_audit())


def test_client_policy_update_rejects_bad_input(store, tmp_path):
    credential = connect(store)
    client, origin, csrf = make_app(store, tmp_path)
    assert owner_post(client, origin, csrf, 'client-policy-update',
                      {'client': credential['id'], 'can_write': True,
                       'categories': ['profile.bogus']}).status_code == 400
    assert owner_post(client, origin, csrf, 'client-policy-update',
                      {'client': 'no-such-client', 'can_write': True,
                       'categories': ['profile.goals']}).status_code == 400
    store.revoke(credential['id'])
    assert owner_post(client, origin, csrf, 'client-policy-update',
                      {'client': credential['id'], 'can_write': True,
                       'categories': ['profile.goals']}).status_code == 400


def test_access_endpoint_discloses_legacy_fallback(store, tmp_path):
    credential = connect(store)
    client, origin, csrf = make_app(store, tmp_path)
    with store.db() as db:
        db.execute('DELETE FROM client_policy WHERE client=?', (credential['id'],))
    response = client.get('/api/access', headers=origin)
    assert response.status_code == 200
    row = next(c for c in response.json()['clients'] if c['id'] == credential['id'])
    assert row['policy']['legacy_fallback'] is True
    # 显式更新后，回退标记消失。
    owner_post(client, origin, csrf, 'client-policy-update',
               {'client': credential['id'], 'can_write': True,
                'categories': sorted(PROFILE_KEYS)})
    row = next(c for c in client.get('/api/access', headers=origin).json()['clients']
               if c['id'] == credential['id'])
    assert 'legacy_fallback' not in row['policy']


def test_entry_deny_through_http_removes_the_item_from_agent_reads(store, tmp_path):
    credential = connect(store)
    item = owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                              'evidence': 'e'}, 'pa-1')
    client, origin, csrf = make_app(store, tmp_path)
    assert owner_post(client, origin, csrf, 'entry-deny',
                      {'client': credential['id'], 'id': item['id']}).status_code == 200
    assert all(x['id'] != item['id'] for x in store.profile(credential['token'])['items'])
    assert owner_post(client, origin, csrf, 'entry-allow',
                      {'client': credential['id'], 'id': item['id']}).status_code == 200
    assert any(x['id'] == item['id'] for x in store.profile(credential['token'])['items'])


def test_access_preview_through_http_matches_the_real_read(store, tmp_path):
    credential = connect(store)
    item = owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                              'evidence': 'e'}, 'pa-2')
    store.set_entry_deny(credential['id'], item['id'])
    client, origin, csrf = make_app(store, tmp_path)
    preview = owner_post(client, origin, csrf, 'access-preview', {'client': credential['id']})
    assert preview.status_code == 200
    real = store.profile(credential['token'])
    assert {x['id'] for x in preview.json()['items']} == {x['id'] for x in real['items']}
    assert item['id'] not in {x['id'] for x in preview.json()['items']}


# ── 人生档案：复盘记录 ──────────────────────────────────────────────

def test_reflection_notes_persist_and_are_searchable(store):
    context = ContextService(store)
    result = context.create('这个月的学习复盘', category='复盘记录',
                            title='学习复盘：Rust', evidence='用户在人生档案中手动写入的复盘')
    assert result['status'] == 'saved'
    reopened = Store(store.root)
    context = ContextService(reopened)
    found = context.list_entries(query='复盘', limit=100)['items']
    assert any('Rust' in entry['title'] for entry in found)
    names = {c['name'] for c in context.categories()}
    assert '复盘记录' in names
    # 复盘是本地笔记：AI 读不到。
    token = connect(reopened)['token']
    assert all('复盘' not in (item['content'] or '') for item in reopened.profile(token)['items'])


# ── 连接中心：本地 Markdown 目录（只读、显式选择） ──────────────────

def test_localdir_source_syncs_markdown_and_respects_grants(store, tmp_path):
    from pac.sources import Sources
    folder = tmp_path / 'notes'
    (folder / 'sub').mkdir(parents=True)
    (folder / 'intro.md').write_text('# 我的自我介绍\n\n一名本科生。', encoding='utf-8')
    (folder / 'sub' / 'todo.txt').write_text('明天去图书馆。', encoding='utf-8')
    (folder / '.hidden').mkdir(parents=True)
    (folder / '.hidden' / 'secret.md').write_text('隐藏内容', encoding='utf-8')

    sources = Sources(store)
    configured = sources.configure('localdir', '本地知识库', str(folder), {})
    assert configured['status'] == 'configured_local_readonly'
    source = configured['source']

    result = step(store.bus, source=source)
    assert result.get('worked') is True and result.get('complete')

    codex = connect(store)
    claude = connect(store, name='claude-code')
    sources.grant(codex['id'], source, 'markdown')
    rows = store.bus.search(codex['id'], include_body=True)['results']
    assert {r['title'] for r in rows} == {'intro', 'todo'}
    assert any('本科生' in r['body'] for r in rows)
    # 隐藏目录不读；未授权客户端不可见。
    assert not store.bus.search(claude['id'])['results']
    sources.grant(codex['id'], source, 'markdown', enabled=False)
    assert not store.bus.search(codex['id'])['results']


def test_localdir_rejects_missing_or_relative_paths(store, tmp_path):
    from pac.sources import Sources
    sources = Sources(store)
    with pytest.raises(ValueError, match='完整路径'):
        sources.configure('localdir', 'x', 'relative/path', {})
    with pytest.raises(ValueError, match='完整路径'):
        sources.configure('localdir', 'x', str(tmp_path / 'does-not-exist'), {})


# ── 贯通：报告 → 审核 → 画像，历史不丢失，刷新后仍在 ───────────────

def test_full_write_review_archive_loop_survives_reopen(store, tmp_path):
    token = connect(store)['token']
    client, origin, csrf = make_app(store, tmp_path)
    report = {'protocol': 'personal-context/memory-report', 'version': 1,
              'agent': {'name': 'codex', 'session': 's2'},
              'reports': [{'operation': 'create', 'category': 'profile.goals',
                           'content': '想做 AI 基础设施', 'evidence': '对话',
                           'reason': '长期目标', 'confidence': 'stated'}]}
    imported = owner_post(client, origin, csrf, 'memory-report-import',
                          {'text': json.dumps(report, ensure_ascii=False)})
    assert imported.status_code == 200
    batch = store.pending()[0]
    store.review(batch['id'], batch['current_revision'], True)
    goal = next(item for item in store.profile(token)['items']
                if item['fact_key'] == 'profile.goals')
    # 用户随后修正：旧版本保留在历史里。
    owner_save(store, {'fact_key': 'profile.goals', 'content': '做数据库内核',
                       'evidence': 'e', 'supersedes': goal['id'],
                       'expected_version': goal['version']}, 'pa-loop')
    reopened = Store(store.root)
    context = ContextService(reopened)
    history = [e for e in context.list_entries(include_history=True, limit=1000)['items']
               if e['fact_key'] == 'profile.goals']
    contents = sorted({e['content'] for e in history})
    assert contents == ['做数据库内核', '想做 AI 基础设施']
    # 浏览器刷新等价于重开 Store：数据仍在。
    assert any(e['content'] == '做数据库内核' and e['status'] == 'active' for e in history)


# ── 版本标识（PAC-FIX-UI-01） ───────────────────────────────────────

def test_state_carries_real_build_info(store, tmp_path):
    from pac.store import LATEST_SCHEMA
    client, origin, _ = make_app(store, tmp_path)
    state = client.get('/api/state', headers=origin).json()
    build = state['build']
    assert build['product'] == 'Personal Context'
    assert build['stage'] == 'Functional Alpha'
    import re
    assert re.fullmatch(r'[0-9a-f]{7,12}', build['commit']) or build['commit'] == 'unknown'
    assert re.fullmatch(r'[0-9a-f]{12}', build['frontend'])
    assert build['schema']['memory'] == LATEST_SCHEMA
    assert build['schema']['bus'] == 4
    assert build['schema']['decision'] == 1
    assert build['data_dir_kind'] == 'standard_local_directory'


def test_test_mode_is_marked_as_isolated(store):
    app = TestClient(create_app(store.root, 'owner', test_mode=True),
                     base_url='http://127.0.0.1:8798')
    login = app.post('/api/login', json={'secret': 'owner'},
                     headers={'Origin': 'http://127.0.0.1:8798'})
    assert login.status_code == 200
    state = app.get('/api/state', headers={'Origin': 'http://127.0.0.1:8798'}).json()
    assert state['test_mode'] is True
    assert state['build']['test_mode'] is True
    assert state['build']['data_dir_kind'] == 'isolated_test_directory'
