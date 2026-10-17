"""Prepared regression tests for the planned _policy default-deny migration.

The migration is NOT implemented yet (see docs/engineering/policy-migration-plan.md):
migration 4 backfills explicit deny rows for policy-less clients, the _policy
fallback switches to deny, and a repair tool restores access by explicit client
id. Every test here is xfail until the plan is approved and implemented; the
xfail markers must then be removed.
"""
from __future__ import annotations

import sqlite3

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def make_policy_less_client(store):
    """Create a connection, then remove its policy row to simulate a legacy row."""
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    with sqlite3.connect(store.path) as db:
        db.execute('DELETE FROM client_policy WHERE client=?', (credential['id'],))
    return credential


@pytest.mark.xfail(reason='planned migration not yet implemented (freeze 1.5)',
                   strict=False)
def test_migration_backfills_an_explicit_deny_for_policy_less_clients(store):
    credential = make_policy_less_client(store)
    reopened = Store(store.root)  # migration 4 runs here
    with sqlite3.connect(reopened.path) as db:
        row = db.execute('SELECT can_write,categories FROM client_policy WHERE client=?',
                         (credential['id'],)).fetchone()
    assert row is not None
    assert row[0] == 0
    assert row[1] == '[]'
    assert any(entry['operation'] == 'policy:backfilled-deny'
               for entry in reopened.config_audit())


@pytest.mark.xfail(reason='planned migration not yet implemented (freeze 1.5)',
                   strict=False)
def test_backfill_never_grants_full_access(store):
    credential = make_policy_less_client(store)
    Store(store.root)
    with sqlite3.connect(store.path) as db:
        can_write, categories = db.execute(
            'SELECT can_write,categories FROM client_policy WHERE client=?',
            (credential['id'],)).fetchone()
    assert can_write == 0
    assert categories == '[]'


@pytest.mark.xfail(reason='planned migration not yet implemented (freeze 1.5)',
                   strict=False)
def test_missing_policy_row_denies_reads_and_writes(store):
    credential = make_policy_less_client(store)
    reopened = Store(store.root)
    assert reopened.profile(credential['token'])['items'] == []
    from pac.store import Denied
    with pytest.raises(Denied):
        reopened.save(credential['token'], 'profile',
                      [{'fact_key': 'profile.skills', 'content': 'Rust',
                        'evidence': 'e'}], 'pm-1')


@pytest.mark.xfail(reason='planned repair tool not yet implemented (freeze 1.5)',
                   strict=False)
def test_repair_tool_restores_access_by_explicit_client_id(store):
    from scripts.repair_client_policy import repair  # planned tool
    credential = make_policy_less_client(store)
    Store(store.root)  # backfilled as deny
    repair(store.root, credential['id'], can_write=True,
           categories=sorted(PROFILE_KEYS))
    reopened = Store(store.root)
    assert reopened.profile(credential['token'])['items'] == []  # no facts yet, but readable
    assert reopened.capabilities(credential['token'])['can_write'] is True
    assert any(entry['operation'] == 'policy:repaired'
               for entry in reopened.config_audit())
