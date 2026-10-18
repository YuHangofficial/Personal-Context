"""P1-2/P1-3: backup snapshot consistency and migration grant isolation.

The backup holds the memory write lock, then the bus write lock, in the same
order the decision service uses - a concurrent bus writer must not deadlock
it, and the resulting archive must restore cleanly. Source migration never
hands an old grant to a client that already exists in the target store.
Synthetic throwaway data only.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from pac.profile import Store
from pac.sources import Sources
from pac.store import PROFILE_KEYS
from pac.transfer import backup, migrate_sources, restore
from tests.grants import FULL


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def test_backup_proceeds_while_a_bus_writer_holds_the_write_lock(store, tmp_path):
    store.save(None, 'profile', [{'fact_key': 'profile.background',
                                  'content': '本科生', 'evidence': 'e'}], 'r-1')
    locked = threading.Event()
    release = threading.Event()

    def hold_bus_lock():
        with store.bus.db() as db:
            db.execute('BEGIN IMMEDIATE')
            locked.set()
            release.wait(5)

    writer = threading.Thread(target=hold_bus_lock, daemon=True)
    writer.start()
    assert locked.wait(5)
    archive = tmp_path / 'backup.zip'
    result = backup(store, str(archive))
    release.set()
    writer.join(5)
    assert Path(result['path']).is_file()
    restored = restore(str(archive), str(tmp_path / 'restored'))
    assert restored['status'] == 'restored_reauthorize_clients_and_platforms'


def test_backup_restore_round_trip_keeps_profile_and_source_rows(store, tmp_path):
    sources = Sources(store)
    imported = sources.import_content('合成导入', '我从事硬件工作')['source']
    store.save(None, 'profile', [{'fact_key': 'profile.background',
                                  'content': '本科生', 'evidence': 'e'}], 'r-2')
    archive = tmp_path / 'backup.zip'
    backup(store, str(archive))
    restore(str(archive), str(tmp_path / 'restored'))
    reopened = Store(tmp_path / 'restored')
    contents = [item['content'] for item in reopened.profile(None)['items']]
    assert '本科生' in contents
    with sqlite3.connect(reopened.bus.root / 'bus.sqlite3') as db:
        count = db.execute('SELECT count(*) FROM items').fetchone()[0]
    assert count >= 1


def test_migration_never_hands_old_grants_to_same_id_clients(tmp_path):
    shared_client_id = '11111111-1111-1111-1111-111111111111'
    source_store = Store(tmp_path / 'source')
    source_sources = Sources(source_store)
    imported = source_sources.import_content('旧导入', '旧内容')['source']
    client = source_store.connect_user('codex', identifier=shared_client_id, **FULL)
    source_sources.grant(client['id'], imported, 'content')

    target = Store(tmp_path / 'target')
    # A restored-from-backup target can contain a client with the same id.
    target.connect_user('codex', identifier=shared_client_id, **FULL)

    result = migrate_sources(target, str(tmp_path / 'source'), [imported])
    # One grant covers read/search/changes, so three rows are skipped.
    assert result['skipped_grants'] == 3
    # The same-id client gained nothing from the old grant.
    assert not target.bus.allowed(shared_client_id, imported, 'content')
    # The migration itself is audited.
    operations = [row['operation'] for row in target.config_audit()]
    assert 'migration:apply' in operations


def test_migration_still_copies_grants_for_unknown_clients(tmp_path):
    source_store = Store(tmp_path / 'source2')
    source_sources = Sources(source_store)
    imported = source_sources.import_content('旧导入二', '旧内容二')['source']
    source_store.connect_user('codex', identifier='22222222-2222-2222-2222-222222222222', **FULL)
    source_sources.grant('22222222-2222-2222-2222-222222222222', imported, 'content')

    target = Store(tmp_path / 'target2')
    result = migrate_sources(target, str(tmp_path / 'source2'), [imported])
    assert result['skipped_grants'] == 0
    # The dormant grant rows are copied but name a client that does not exist
    # here, so nothing is actually readable by anyone connected to the target.
    with sqlite3.connect(target.bus.root / 'bus.sqlite3') as db:
        grants = db.execute('SELECT count(*) FROM grants').fetchone()[0]
    assert grants == 3
    assert not any(target.bus.allowed(row['id'], imported, 'content')
                   for row in target.clients())
