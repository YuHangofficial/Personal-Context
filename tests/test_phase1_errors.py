"""Structured error codes on the agent transport (P2-1).

Status codes keep exactly the behaviour the existing suites pin down; the new
`code` field lets a client branch without parsing sentences. Synthetic data.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from pac.profile import Store
from pac.web import create_app
from pac.store import PROFILE_KEYS


def make(tmp_path):
    store = Store(tmp_path)
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    client = TestClient(create_app(tmp_path, 'owner'), base_url='http://127.0.0.1:8798')
    headers = {'Authorization': 'Bearer ' + credential['token']}
    return store, client, headers, credential


def post(client, headers, method, payload):
    return client.post(f'/agent/{method}', json=payload, headers=headers)


def test_missing_credential_is_unauthorized(tmp_path):
    _, client, _, _ = make(tmp_path)
    response = client.post('/agent/context_get_profile', json={})
    assert response.status_code == 401
    assert response.json()['code'] == 'UNAUTHORIZED'


def test_revoked_credential_is_forbidden(tmp_path):
    store, client, headers, credential = make(tmp_path)
    store.revoke(credential['id'])
    response = post(client, headers, 'context_get_profile', {})
    assert response.status_code == 403
    assert response.json()['code'] == 'FORBIDDEN'


def test_unknown_operation_is_invalid_input(tmp_path):
    _, client, headers, _ = make(tmp_path)
    response = post(client, headers, 'delete', {})
    assert response.status_code == 400
    assert response.json()['code'] == 'INVALID_INPUT'


def test_unexpected_arguments_are_invalid_input(tmp_path):
    _, client, headers, _ = make(tmp_path)
    response = post(client, headers, 'context_get_profile', {'max_chars': 100, 'bogus': 1})
    assert response.status_code == 400
    assert response.json()['code'] == 'INVALID_INPUT'


def test_missing_target_is_not_found(tmp_path):
    store, client, headers, _ = make(tmp_path)
    store.save(None, 'profile', [{'fact_key': 'profile.background',
                                  'content': '本科生', 'evidence': 'e'}], 'e-1')
    response = post(client, headers, 'context_request_removal',
                    {'identifier': 'no-such-id', 'reason': 'r',
                     'expected_version': 1, 'idempotency_key': 'e-2'})
    assert response.status_code == 404
    assert response.json()['code'] == 'NOT_FOUND'


def test_stale_target_version_is_a_conflict(tmp_path):
    store, client, headers, _ = make(tmp_path)
    item = store.save(None, 'profile', [{'fact_key': 'profile.goals',
                                         'content': '读研', 'evidence': 'e'}], 'e-3')['items'][0]
    response = post(client, headers, 'context_submit_memory_reports', {
        'report': {'protocol': 'personal-context/memory-report', 'version': 1,
                   'agent': {'name': 'codex'},
                   'reports': [{'operation': 'update', 'category': 'profile.goals',
                                'content': '读博', 'evidence': '对话', 'reason': 'r',
                                'target': {'id': item['id'],
                                           'version': item['version'] + 5}}]},
        'idempotency_key': 'e-4'})
    assert response.status_code == 409
    assert response.json()['code'] == 'CONFLICT'


def test_reused_idempotency_key_with_different_content_is_a_duplicate_request(tmp_path):
    store, client, headers, _ = make(tmp_path)
    payload = {'entries': [{'fact_key': 'profile.skills', 'content': 'Rust',
                            'evidence': '对话'}], 'idempotency_key': 'e-5'}
    first = post(client, headers, 'context_record_observations', payload)
    assert first.status_code == 200
    payload['entries'][0]['content'] = 'Go'
    second = post(client, headers, 'context_record_observations', payload)
    assert second.status_code == 409
    assert second.json()['code'] == 'DUPLICATE_REQUEST'


def test_malformed_json_body_is_invalid_input(tmp_path):
    _, client, headers, _ = make(tmp_path)
    response = client.post('/agent/context_get_profile',
                           content='{not json',
                           headers={**headers, 'Content-Type': 'application/json'})
    assert response.status_code == 400
    assert response.json()['code'] == 'INVALID_INPUT'


def test_successful_calls_carry_no_error_envelope(tmp_path):
    _, client, headers, _ = make(tmp_path)
    response = post(client, headers, 'context_get_profile', {})
    assert response.status_code == 200
    assert 'code' not in response.json()
