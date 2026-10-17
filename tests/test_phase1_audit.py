"""Config-change audit (P2-3): owner actions leave metadata-only trails.

Every configuration or destructive action records who, what and which target -
never the memory content, evidence or credentials (T20 extended to the new
table). Synthetic throwaway data only.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from pac.profile import Store
from pac.sources import Sources
from pac.transfer import backup, restore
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


def audit_ops(store):
    return [row['operation'] for row in store.config_audit(limit=1000)]


def test_connect_and_revoke_are_recorded(store):
    credential = connect(store)
    assert 'client:connect' in audit_ops(store)
    assert 'client:policy' in audit_ops(store)
    store.revoke(credential['id'])
    ops = audit_ops(store)
    assert 'client:revoke' in ops
    row = next(r for r in store.config_audit() if r['operation'] == 'client:revoke')
    assert row['target'] == credential['id']


def test_review_decisions_are_recorded(store):
    token = connect(store)['token']
    store.save(token, 'profile', [{'fact_key': 'profile.skills', 'content': 'Rust',
                                   'evidence': '对话'}], 'au-1')
    store.review(store.pending()[0]['id'], store.pending()[0]['current_revision'], True)
    assert 'review:accept' in audit_ops(store)
    store.save(token, 'profile', [{'fact_key': 'profile.goals', 'content': '读研',
                                   'evidence': '对话'}], 'au-2')
    store.review(store.pending()[0]['id'], store.pending()[0]['current_revision'], False)
    assert 'review:reject' in audit_ops(store)


def test_delete_and_rules_are_recorded(store):
    item = owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                              'evidence': 'e'}, 'au-3')
    store.delete(item['id'])
    assert 'memory:delete' in audit_ops(store)
    store.block(category='profile.skills')
    store.block(keyword='绝密')
    rule_id = store.rules()[0]['id']
    store.unblock(rule_id)
    assert 'rules:block' in audit_ops(store)
    assert 'rules:unblock' in audit_ops(store)


def test_entry_deny_changes_are_recorded(store):
    credential = connect(store)
    item = owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                              'evidence': 'e'}, 'au-4')
    store.set_entry_deny(credential['id'], item['id'])
    assert 'entry:deny' in audit_ops(store)
    store.clear_entry_deny(credential['id'], item['id'])
    assert 'entry:allow' in audit_ops(store)


def test_source_grants_are_recorded(store):
    credential = connect(store)
    sources = Sources(store)
    imported = sources.import_content('合成导入', '我从事硬件工作')['source']
    sources.grant(credential['id'], imported, 'content')
    assert 'source:grant' in audit_ops(store)
    sources.grant(credential['id'], imported, 'content', enabled=False)
    assert 'source:revoke' in audit_ops(store)


def test_backup_and_restore_are_recorded(store, tmp_path):
    owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                       'evidence': 'e'}, 'au-5')
    archive = tmp_path / 'backup.zip'
    backup(store, str(archive))
    assert 'backup' in audit_ops(store)
    restore(str(archive), str(tmp_path / 'restored'))
    restored = Store(tmp_path / 'restored')
    assert 'restore' in [row['operation'] for row in restored.config_audit()]


def test_config_audit_never_contains_memory_content(store):
    marker_content = '本科二年级绝密标记'
    marker_evidence = '来自私信的唯一依据'
    item = owner_save(store, {'fact_key': 'profile.background',
                              'content': marker_content,
                              'evidence': marker_evidence}, 'au-6')
    credential = connect(store)
    store.set_entry_deny(credential['id'], item['id'])
    store.revoke(credential['id'])
    store.delete(item['id'])
    store.block(keyword='绝密')
    store.unblock(store.rules()[-1]['id'])
    everything = json.dumps(store.config_audit(limit=1000), ensure_ascii=False)
    assert marker_content not in everything
    assert marker_evidence not in everything
    assert 'pcp_' not in everything  # no credential tokens either


def test_audit_endpoint_is_owner_only_and_metadata_only(tmp_path):
    """The Gate 4 operation history view reads real audit rows over HTTP."""
    store = Store(tmp_path)
    credential = connect(store)
    store.save(None, 'profile', [{'fact_key': 'profile.background',
                                  'content': '本科生绝密', 'evidence': 'e'}], 'au-http-2')
    client = TestClient(create_app(tmp_path, 'owner'), base_url='http://127.0.0.1:8798')
    assert client.get('/api/audit').status_code == 401
    origin = {'Origin': 'http://127.0.0.1:8798'}
    login = client.post('/api/login', json={'secret': 'owner'}, headers=origin)
    assert login.status_code == 200
    # An agent call through the Service layer leaves an access row; the
    # content it proposed must not appear in the audit view.
    agent_headers = {'Authorization': 'Bearer ' + credential['token']}
    submitted = client.post('/agent/context_record_observations',
                            json={'entries': [{'fact_key': 'profile.skills',
                                               'content': 'Rust', 'evidence': '对话'}],
                                  'idempotency_key': 'au-http'},
                            headers=agent_headers)
    assert submitted.status_code == 200
    response = client.get('/api/audit', headers=origin)
    assert response.status_code == 200
    body = json.dumps(response.json(), ensure_ascii=False)
    assert 'client:connect' in body
    assert 'context_record_observations' in body
    assert '本科生绝密' not in body
    assert '对话' not in body
    assert 'Rust' not in body
    assert 'pcp_' not in body
