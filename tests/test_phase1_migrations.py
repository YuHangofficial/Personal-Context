"""Versioned migrations for memory.sqlite3 (T39/T40, T36/T37).

A database stamped with a future version must be refused untouched; a
pre-versioning database must be adopted and upgraded; opening twice must be
harmless. Synthetic throwaway data only.
"""
from __future__ import annotations

import sqlite3

import pytest

from pac.store import LATEST_SCHEMA, Store


@pytest.fixture
def root(tmp_path):
    return tmp_path / 'data'


def version_of(path):
    with sqlite3.connect(path) as conn:
        return conn.execute('SELECT max(version) FROM schema_version').fetchone()[0]


def client_columns(path):
    with sqlite3.connect(path) as conn:
        return {row[1] for row in conn.execute('PRAGMA table_info(clients)')}


def memory_columns(path):
    with sqlite3.connect(path) as conn:
        return {row[1] for row in conn.execute('PRAGMA table_info(memory)')}


def save_fact(store, fact_key, content, key):
    result = store.save(None, 'profile',
                        [{'fact_key': fact_key, 'content': content, 'evidence': '合成测试'}],
                        key)
    assert result['status'] == 'saved'
    return result


def test_a_fresh_database_arrives_at_the_latest_schema(root):
    store = Store(root)
    assert version_of(store.path) == LATEST_SCHEMA
    assert {'last_read_at', 'last_saved_at'} <= client_columns(store.path)
    assert 'reviewed_at' in memory_columns(store.path)


def test_reopening_is_idempotent_and_keeps_data(root):
    store = Store(root)
    save_fact(store, 'profile.goals', '学习操作系统与 Rust', 'mig-1')
    reopened = Store(root)
    assert version_of(reopened.path) == LATEST_SCHEMA
    contents = [item['content'] for item in reopened.memory(None, 'profile')['items']]
    assert '学习操作系统与 Rust' in contents


def test_a_pre_versioning_database_is_bootstrapped_and_upgraded(root):
    # Build the V6-era shape: create a store, then remove the version table so
    # the next open sees exactly what a database from before versioning looked
    # like. Its data must survive the adoption.
    store = Store(root)
    save_fact(store, 'profile.skills', 'Rust', 'mig-2')
    with sqlite3.connect(store.path) as conn:
        conn.execute('DROP TABLE schema_version')
    upgraded = Store(root)
    assert version_of(upgraded.path) == LATEST_SCHEMA
    assert {'last_read_at', 'last_saved_at'} <= client_columns(upgraded.path)
    assert 'reviewed_at' in memory_columns(upgraded.path)
    contents = [item['content'] for item in upgraded.memory(None, 'profile')['items']]
    assert 'Rust' in contents


def test_an_unknown_future_schema_is_refused_without_changes(root):
    store = Store(root)
    save_fact(store, 'profile.interests', '阅读', 'mig-3')
    with sqlite3.connect(store.path) as conn:
        conn.execute('DELETE FROM schema_version')
        conn.execute('INSERT INTO schema_version VALUES(?)', (LATEST_SCHEMA + 7,))
    with pytest.raises(ValueError, match='Unsupported'):
        Store(root)
    # The refusal must not have migrated or rewritten anything.
    assert version_of(store.path) == LATEST_SCHEMA + 7
    with sqlite3.connect(store.path) as conn:
        rows = conn.execute("SELECT content FROM memory WHERE status='active'").fetchall()
    assert any(row[0] == '阅读' for row in rows)


def test_repeated_migration_runs_never_duplicate_the_version_stamp(root):
    for _ in range(3):
        Store(root)
    with sqlite3.connect(root / 'memory.sqlite3') as conn:
        versions = sorted(row[0] for row in conn.execute('SELECT version FROM schema_version'))
    # The table keeps the history of every applied migration, one row each.
    assert versions == list(range(1, LATEST_SCHEMA + 1))
