"""V5 - the minimal access log.

It has to answer "which AI asked for what, and was it allowed" without becoming a
second copy of the user's private data. So: client, operation, the *categories*
named, the time and the outcome - and nothing else. The tests below check both
halves: that the useful facts are recorded, and that the content is not.
"""
from __future__ import annotations

import json

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.service import Service
from pac.store import PROFILE_KEYS, Denied

SECRET_BODY = '这是一条绝密内容-9F3A，绝不能被审计日志记录'
CREDENTIAL_SHAPED = 'api_key: sk-abcdefghijklmnopqrstuvwxyz012345'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='背景')
    credential = store.connect_user('codex', can_write=True,
                                    categories=['profile.background', 'profile.goals'])
    return {'root': root, 'store': store, 'context': context, 'credential': credential,
            'service': Service(root)}


def entries(world):
    return world['store'].access_log()


def test_an_allowed_request_is_recorded(world):
    world['service'].call(world['credential']['token'], 'context_get_profile', {})
    log = entries(world)
    assert log, 'an allowed request left no trace'
    record = log[0]
    assert record['operation'] == 'context_get_profile'
    assert record['allowed'] is True
    assert record['client'] == world['credential']['id']
    assert record['at']


def test_a_denied_request_is_recorded_with_its_reason(world):
    with pytest.raises(ValueError, match='不支持这些参数'):
        world['service'].call(world['credential']['token'], 'context_get_profile',
                              {'categories': ['profile.interests']})
    record = entries(world)[0]
    assert record['allowed'] is False
    assert record['detail'] == 'unexpected_argument'
    assert record['client'] == world['credential']['id']


def test_the_categories_named_are_recorded_but_not_the_content(world):
    world['service'].call(world['credential']['token'], 'context_record_observations',
                          {'entries': [{'fact_key': 'profile.goals',
                                        'content': SECRET_BODY, 'evidence': SECRET_BODY}],
                           'idempotency_key': 'a1'})
    record = entries(world)[0]
    assert record['requested'] == ['profile.goals'], 'the category is the useful part'
    blob = json.dumps(entries(world), ensure_ascii=False)
    assert SECRET_BODY not in blob, 'the audit log copied the memory content'
    assert 'evidence' not in blob


def test_a_refused_credential_is_recorded_without_the_credential(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    service = Service(root)
    bogus = 'pcp_' + 'z' * 40
    with pytest.raises(Denied):
        service.call(bogus, 'context_get_profile', {})
    log = store.access_log()
    assert log and log[0]['allowed'] is False
    assert log[0]['client'].startswith('unknown:')
    blob = json.dumps(log, ensure_ascii=False)
    assert bogus not in blob, 'the audit log kept the credential'
    assert bogus[:12] not in blob


def test_repeated_bad_attempts_are_correlatable_without_storing_the_token(tmp_path):
    store = Store(tmp_path / 'data')
    service = Service(tmp_path / 'data')
    token = 'pcp_' + 'q' * 40
    for _ in range(3):
        with pytest.raises(Denied):
            service.call(token, 'context_get_profile', {})
    log = store.access_log()
    assert len(log) == 3
    assert len({r['client'] for r in log}) == 1, \
        'the same credential must map to one pseudonym'
    assert log[0]['client'].startswith('unknown:')


def test_a_write_is_recorded_with_its_category_and_outcome(world):
    world['service'].call(world['credential']['token'], 'context_record_observations',
                          {'entries': [{'fact_key': 'profile.goals', 'content': 'x',
                                        'evidence': 'y'}], 'idempotency_key': 'w1'})
    record = entries(world)[0]
    assert record['operation'] == 'context_record_observations'
    assert record['allowed'] is True
    assert record['requested'] == ['profile.goals']


def test_a_write_to_an_ungranted_category_is_recorded_as_denied(world):
    with pytest.raises(Denied):
        world['service'].call(world['credential']['token'],
                              'context_record_observations',
                              {'entries': [{'fact_key': 'profile.skills', 'content': 'x',
                                            'evidence': 'y'}],
                               'idempotency_key': 'denied'})
    record = entries(world)[0]
    assert record['allowed'] is False
    assert record['requested'] == ['profile.skills']
    assert record['detail'] == 'Denied'


def test_revoking_leaves_a_verifiable_result(world):
    world['service'].call(world['credential']['token'], 'context_get_profile', {})
    world['store'].revoke(world['credential']['id'])
    with pytest.raises(Denied):
        world['service'].call(world['credential']['token'], 'context_get_profile', {})
    log = entries(world)
    assert log[0]['allowed'] is False, 'the request after revocation must be recorded'
    assert log[1]['allowed'] is True, 'and the one before it stays as it was'


def test_credential_shaped_content_is_refused_and_never_logged(world):
    with pytest.raises(ValueError):
        world['service'].call(world['credential']['token'],
                              'context_record_observations',
                              {'entries': [{'fact_key': 'profile.goals',
                                            'content': CREDENTIAL_SHAPED,
                                            'evidence': 'y'}],
                               'idempotency_key': 'secret'})
    blob = json.dumps(entries(world), ensure_ascii=False)
    assert 'sk-abcdefghij' not in blob


def test_the_log_survives_a_restart(world):
    world['service'].call(world['credential']['token'], 'context_get_profile', {})
    reopened = Store(world['root'])
    log = reopened.access_log()
    assert log and log[0]['operation'] == 'context_get_profile'


def test_the_log_is_bounded(world, monkeypatch):
    # Patch the class, not one instance: Service holds its own Store, so setting
    # the attribute on world['store'] would leave the writer on the default.
    monkeypatch.setattr(Store, 'ACCESS_LOG_LIMIT', 5)
    for _ in range(12):
        world['service'].call(world['credential']['token'], 'context_get_profile', {})
    assert len(world['store'].access_log(limit=1000)) <= 5, 'the log grew without bound'


def test_no_token_or_key_ever_reaches_the_log(world):
    world['service'].call(world['credential']['token'], 'context_get_profile', {})
    blob = json.dumps(entries(world), ensure_ascii=False)
    token = world['credential']['token']
    assert token not in blob
    assert token[:12] not in blob
    assert 'pcp_' not in blob
    assert 'Bearer' not in blob


def test_a_failing_audit_write_does_not_fail_the_request(world):
    """Auditing is a side channel; it must never take the service down with it."""
    def explode(*args, **kwargs):
        raise RuntimeError('audit store unavailable')
    world['store'].log_access = explode
    result = world['service'].call(world['credential']['token'],
                                   'context_get_profile', {})
    assert result['items'], 'the request itself still succeeded'
