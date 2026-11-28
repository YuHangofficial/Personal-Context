"""First-connection verification: three plain states the owner can tell apart.

These tests assert the same Chinese labels and hints the connection page shows.
Nothing here inspects a credential or judges answer quality.
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pac import connections
from pac.profile import Store
from pac.web import create_app


def login(client):
    headers = {'Origin': 'http://127.0.0.1:8798'}
    response = client.post('/api/login', json={'secret': 'test-local-secret'}, headers=headers)
    assert response.status_code == 200
    headers['X-CSRF-Token'] = response.json()['csrf']
    return headers


def test_read_since_respects_round_start():
    assert connections.read_since('2026-01-02T00:00:00+00:00', '2026-01-03T00:00:00+00:00')
    assert not connections.read_since('2026-01-02T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
    assert not connections.read_since('2026-01-02T00:00:00+00:00', None)
    assert connections.read_since(None, '2026-01-01T00:00:00+00:00')


def test_verification_three_states_and_hints():
    written = {
        'name': 'codex',
        'created_at': '2026-01-01T00:00:00+00:00',
        'last_read_at': None,
        'verify': {
            'baseline_at': '2026-01-02T00:00:00+00:00',
            'target': r'C:\Users\demo\.codex\config.toml',
            'backup_id': 'b1',
        },
    }
    pending = connections.verification(written)
    assert pending['state'] == 'config_written'
    assert pending['label'] == '配置已写入'
    assert pending['stuck_at'] == '卡在“等客户端实际读取”这一步。'
    assert connections.RESTART_HINT in pending['hints']
    assert connections.SAME_NAME_HINT in pending['hints']
    assert connections.RECHECK_HINT in pending['hints']

    read = dict(written, last_read_at='2026-01-03T00:00:00+00:00')
    done = connections.verification(read)
    assert done['state'] == 'read_this_round'
    assert done['label'] == '本轮收到读取'
    assert done['stuck_at'] == '没有卡住：这一步已经完成。'
    assert '不替你下结论' in done['hints'][0]

    stale = dict(written, last_read_at='2026-01-01T12:00:00+00:00')
    assert connections.verification(stale)['state'] == 'config_written'

    bare = {'name': 'codex', 'created_at': '2026-01-01T00:00:00+00:00',
            'last_read_at': None, 'verify': {'baseline_at': '2026-01-02T00:00:00+00:00'}}
    not_written = connections.verification(bare)
    assert not_written['state'] == 'not_read'
    assert not_written['label'] == '还未读'
    assert not_written['stuck_at'] == '卡在“配置是否已经写入”这一步。'


def test_same_name_configs_lists_shadowing_project_files(tmp_path):
    project = tmp_path / 'repo'
    (project / '.codex').mkdir(parents=True)
    (project / '.codex' / 'config.toml').write_text(
        '[mcp_servers.personal-context]\ncommand = "x"\n', encoding='utf-8')
    (project / '.mcp.json').write_text(
        json.dumps({'mcpServers': {'personal-context': {'command': 'x'}}}), encoding='utf-8')
    empty = tmp_path / 'empty'
    empty.mkdir()
    (empty / '.mcp.json').write_text(json.dumps({'mcpServers': {'other': {}}}), encoding='utf-8')

    assert connections.same_name_configs('codex', [str(project), str(empty)]) == [
        str(project / '.codex' / 'config.toml')]
    assert connections.same_name_configs('claude-code', [str(project)]) == [
        str(project / '.mcp.json')]
    assert connections.same_name_configs('codex', [str(empty)]) == []


def test_verification_names_duplicate_paths_without_repeating_target(tmp_path):
    target = tmp_path / 'home' / '.mcp.json'
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({'mcpServers': {'personal-context': {}}}), encoding='utf-8')
    project = tmp_path / 'repo' / '.mcp.json'
    project.parent.mkdir(parents=True)
    project.write_text(json.dumps({'mcpServers': {'personal-context': {}}}), encoding='utf-8')
    client = {
        'name': 'claude-code',
        'created_at': '2026-01-01T00:00:00+00:00',
        'last_read_at': None,
        'verify': {'baseline_at': '2026-01-02T00:00:00+00:00', 'target': str(target)},
    }
    result = connections.verification(client, [str(target), str(project)])
    assert result['same_name_configs'] == [str(project)]
    assert str(project) in result['hints'][0]
    assert str(target) not in result['hints'][0]


@pytest.fixture
def app_client(tmp_path):
    return TestClient(create_app(tmp_path, 'test-local-secret', test_mode=True),
                      base_url='http://127.0.0.1:8798')


def test_connect_apply_exposes_round_verification_then_read(app_client, tmp_path):
    headers = login(app_client)
    preview = app_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers)
    assert preview.status_code == 200
    applied = app_client.post('/api/action/connect-apply', json={
        'preview_id': preview.json()['preview_id']}, headers=headers)
    assert applied.status_code == 200
    body = applied.json()
    assert body['status'] == 'config_written'
    assert body['verification']['state'] == 'config_written'
    assert body['verification']['label'] == '配置已写入'
    assert connections.RESTART_HINT in body['verification']['hints']
    assert 'pcp_' not in json.dumps(body['verification'], ensure_ascii=False)

    state = app_client.get('/api/state').json()
    row = next(c for c in state['clients'] if c['id'] == preview.json()['client_id'])
    assert row['verification']['state'] == 'config_written'
    assert row['verification']['label'] == '配置已写入'
    assert row['verification']['stuck_at'] == '卡在“等客户端实际读取”这一步。'

    token = (tmp_path / 'credentials' / (preview.json()['client_id'] + '.key')) \
        .read_text(encoding='utf-8').strip()
    Store(tmp_path).profile(token)
    after = app_client.get('/api/state').json()
    row = next(c for c in after['clients'] if c['id'] == preview.json()['client_id'])
    assert row['verification']['state'] == 'read_this_round'
    assert row['verification']['label'] == '本轮收到读取'
    assert row['verification']['read_this_round'] is True


def test_restore_drops_written_claim_and_same_name_hint_appears(app_client, tmp_path):
    headers = login(app_client)
    project_path = tmp_path / 'shadow-project'
    project_path.mkdir()
    (project_path / '.mcp.json').write_text(
        json.dumps({'mcpServers': {'personal-context': {'command': 'other'}}}),
        encoding='utf-8')
    project_id = app_client.post('/api/action/project', json={
        'name': 'Shadow', 'path': str(project_path)}, headers=headers).json()['id']
    assert project_id

    preview = app_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers).json()
    applied = app_client.post('/api/action/connect-apply', json={
        'preview_id': preview['preview_id']}, headers=headers).json()
    assert applied['verification']['state'] == 'config_written'
    # Locators may normalize drive/letter case on Windows; match on the folder name.
    assert any('shadow-project' in path.lower()
               for path in applied['verification']['same_name_configs'])
    assert any('shadow-project' in hint.lower()
               for hint in applied['verification']['hints'])

    restored = app_client.post('/api/action/restore-config', json={
        'backup_id': applied['backup_id']}, headers=headers)
    assert restored.status_code == 200
    row = next(c for c in app_client.get('/api/state').json()['clients']
               if c['id'] == preview['client_id'])
    assert row['verification']['state'] == 'not_read'
    assert row['verification']['label'] == '还未读'
    assert row['verification']['config_written'] is False
    assert row['verification']['stuck_at'] == '卡在“配置是否已经写入”这一步。'


def test_old_read_before_rewrite_is_not_this_round(tmp_path):
    """An earlier read must not look like a successful test of a fresh write."""
    root = tmp_path / 'data'
    store = Store(root)
    connected = store.connect_user('codex')
    with store.db() as db:
        db.execute('UPDATE clients SET last_read_at=? WHERE id=?',
                   ('2026-01-01T00:00:00+00:00', connected['id']))
    home = root / 'home'
    home.mkdir()
    planned = connections.plan(root, 'codex', None, connected['id'], user_level=True, home=home)
    result = connections.apply(root, planned)
    store.mark_config_written(connected['id'], result['target'], result['backup_id'])
    row = next(c for c in store.clients() if c['id'] == connected['id'])
    status = connections.verification(row)
    assert status['state'] == 'config_written'
    assert status['label'] == '配置已写入'
    assert row['last_read_at'] == '2026-01-01T00:00:00+00:00'
