"""First-class `nous` connection name: issuance, claim and regression guards.

`nous` is the claim client's own identity. Before this change PAC only admitted
`codex` and `claude-code`, so the synthetic Nous credential had to borrow the
`codex` slot. These tests pin the new name as an ordinary first-class connection
name and prove the wire behaviour a claim client relies on: a one-time agent
share can be claimed exactly once by the `nous`-named connection.

Everything here uses a temporary store and synthetic owner facts, never a real
profile or credential.
"""
import hashlib

import pytest

from pac import connections
from pac.clients import CONNECTION_NAMES
from pac.decision import DecisionService
from pac.profile import Store
from pac.store import Denied, Store as LegacyStore


def owner_fact(store):
    return store.save(None, 'profile', [{
        'fact_key': 'profile.skills',
        'content': 'Synthetic Python learner for the isolated nous connection',
        'evidence': 'Synthetic owner confirmation; isolated disposable store',
    }], 'nous-connection-fixture')['items'][0]


def test_registry_is_the_single_authoritative_list():
    assert CONNECTION_NAMES == ('codex', 'claude-code', 'nous')


def test_nous_issuance_records_its_name_and_claims_once(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)

    credential = store.connect_user(
        'nous', can_write=False, categories=['profile.skills'])
    assert store.principal(credential['token']) == credential['id']
    named = [c for c in store.clients() if c['id'] == credential['id']]
    assert [c['name'] for c in named] == ['nous']
    audit = [r for r in store.config_audit(200) if r['target'] == credential['id']]
    assert audit and any('nous' in (r['detail'] or '') for r in audit), \
        'the audit trail must label the connection as nous'

    decision = decisions.create(
        'Which synthetic subject should the nous claim client study?')['id']
    items = [{'id': fact['id'], 'version': fact['version']}]
    preview = decisions.preview(decision, items, 'agent', credential['id'])
    issued = decisions.release(
        decision, items, 'agent', preview['sha256'], credential['id'])
    assert issued['status'] == 'available'

    claimed = decisions.claim(credential['token'], issued['share_id'])
    assert claimed['status'] == 'delivered'
    assert claimed['share_id'] == issued['share_id']
    assert hashlib.sha256(claimed['packet'].encode()).hexdigest() == issued['sha256']
    with pytest.raises(Denied):
        decisions.claim(credential['token'], issued['share_id'])


def test_legacy_connect_entry_also_admits_nous(tmp_path):
    store = LegacyStore(tmp_path)
    credential = store.connect('nous', profile=True)
    assert store.capabilities(credential['token'])['profile_allowed'] is True
    assert [c['name'] for c in store.clients()] == ['nous']


@pytest.mark.parametrize('name', ['generic', 'nous2', 'Nous', 'claude', ''])
def test_unregistered_connection_names_are_still_refused(tmp_path, name):
    profile_store = Store(tmp_path)
    with pytest.raises(ValueError):
        profile_store.connect_user(
            name, can_write=False, categories=['profile.goals'])
    with pytest.raises(ValueError):
        LegacyStore(tmp_path).connect(name, profile=True)
    assert profile_store.clients() == []


def test_existing_connection_names_keep_working(tmp_path):
    store = Store(tmp_path)
    for name in ('codex', 'claude-code'):
        credential = store.connect_user(
            name, can_write=False, categories=['profile.goals'])
        assert store.principal(credential['token']) == credential['id']
        assert [c['name'] for c in store.clients()
                if c['id'] == credential['id']] == [name]


def test_nous_is_a_connection_name_not_a_client_config_target(tmp_path):
    # The claim client reads its token from a key file; there is no client
    # configuration for PAC to rewrite, so the config planner says so clearly
    # instead of pretending this is an unknown client.
    with pytest.raises(ValueError, match='密钥文件'):
        connections.plan(tmp_path / 'data', 'nous', tmp_path, 'fake-id')
    with pytest.raises(ValueError, match='未知客户端'):
        connections.plan(tmp_path / 'data', 'generic', tmp_path, 'fake-id')
