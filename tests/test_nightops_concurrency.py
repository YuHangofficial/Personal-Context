"""NightOps 01 — Gate B3: barrier-synchronised concurrency with explicit timeouts.

Every test uses `threading.Barrier` (or an Event handshake) and joins with a
deadline; a hang is a failure, not a wait. Synthetic throwaway data only.
"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS, Denied


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def connect(store, name='codex'):
    return store.connect_user(name, can_write=True, categories=sorted(PROFILE_KEYS))


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def test_parallel_identical_submissions_replay_a_single_result(store):
    """B1/B3: 相同幂等键同时提交 → 恰好一个批次，两个调用拿到同一结果。"""
    client = connect(store)
    entry = {'content': '并行观察', 'evidence': 'e'}
    barrier = threading.Barrier(2)
    results, errors = [], []

    def submit():
        try:
            barrier.wait(timeout=5)
            results.append(store.save(client['token'], 'profile', [entry], 'cc-1'))
        except Exception as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors
    assert len(results) == 2
    assert results[0]['status'] == results[1]['status'] == 'pending'
    assert results[0]['batch_id'] == results[1]['batch_id']
    with store.db() as db:
        count = db.execute('SELECT count(*) FROM batches WHERE actor=? AND idem=?',
                           (client['id'], 'cc-1')).fetchone()[0]
    assert count == 1


def test_two_clients_proposing_one_fact_keep_history_continuous(store):
    """B3: 两个客户端同时提议同一事实 → 两个待审批次，批准后版本 1..2 连续。"""
    first = connect(store, 'codex')
    second = connect(store, 'claude-code')
    barrier = threading.Barrier(2)
    results, errors = [], []

    def propose(token, content, key):
        try:
            barrier.wait(timeout=5)
            results.append(store.save(token, 'profile',
                                      [{'fact_key': 'profile.skills', 'content': content,
                                        'evidence': 'e'}], key))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=propose, args=(first['token'], 'A 的提议', 'cc-2a')),
               threading.Thread(target=propose, args=(second['token'], 'B 的提议', 'cc-2b'))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors
    assert all(r['status'] == 'pending' for r in results)
    assert len(store.pending()) == 2
    # 每次批准前重新读取队列：上一条批准已推进 revision，旧快照会误报“资料再次变化”
    for _ in range(2):
        batch = store.pending()[0]
        store.review(batch['id'], batch['current_revision'], True)
    assert store.pending() == []
    with store.db() as db:
        rows = db.execute("SELECT version,status FROM memory WHERE scope='profile' "
                          "AND fact_key='profile.skills' ORDER BY version").fetchall()
        assert [r[0] for r in rows] == [1, 2]
        assert [r[1] for r in rows] == ['superseded', 'active']
    active = next(x for x in store.profile(None, max_chars=48000)['items']
                  if x['fact_key'] == 'profile.skills')
    assert active['content'] in ('A 的提议', 'B 的提议')
    assert active['version'] == 2


def test_review_and_revoke_racing_leave_a_consistent_state(store):
    """B3: 审核与撤权同时发生 → 两种顺序都收敛到同一终态。

    Pinned semantics: the owner's approval of a queued proposal applies even if
    the proposing client was revoked in the same instant - the owner decided with
    the card in front of them. What must never appear is a half-applied batch.
    """
    client = connect(store)
    owner_save(store, {'fact_key': 'profile.goals', 'content': '旧', 'evidence': 'e'}, 'cc-3a')
    view = store.profile(client['token'], max_chars=48000)
    goal = next(x for x in view['items'] if x['fact_key'] == 'profile.goals')
    store.save(client['token'], 'profile',
               [{'fact_key': 'profile.goals', 'content': '新', 'evidence': 'e',
                 'supersedes': goal['id'], 'expected_version': goal['version']}], 'cc-3b')
    batch = store.pending()[0]
    barrier = threading.Barrier(2)
    outcomes, errors = [], []

    def approve():
        barrier.wait(timeout=5)
        try:
            outcomes.append(store.review(batch['id'], batch['current_revision'], True))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def revoke():
        barrier.wait(timeout=5)
        store.revoke(client['id'])

    approve_thread = threading.Thread(target=approve)
    revoke_thread = threading.Thread(target=revoke)
    approve_thread.start()
    revoke_thread.start()
    approve_thread.join(10)
    revoke_thread.join(10)

    assert not errors
    assert len(outcomes) == 1 and outcomes[0]['status'] == 'saved'
    active = next(x for x in store.profile(None, max_chars=48000)['items']
                  if x['fact_key'] == 'profile.goals')
    assert active['content'] == '新'
    with pytest.raises(Denied):
        store.profile(client['token'])
    with store.db() as db:
        status = db.execute("SELECT status FROM batches WHERE id=?", (batch['id'],)).fetchone()[0]
    assert status == 'saved'


def test_backup_while_owner_writes_restores_to_a_consistent_store(store, tmp_path):
    """B3: 备份与写入交错 → 归档可恢复，恢复后不变量成立。"""
    from pac.transfer import backup, restore
    owner_save(store, {'fact_key': 'profile.background', 'content': '初始', 'evidence': 'e'}, 'cc-4')
    stop = threading.Event()
    first_written = threading.Event()

    def writer():
        iteration = 0
        while not stop.is_set():
            view = store.profile(None, max_chars=48000)
            current = next((x for x in view['items'] if x['fact_key'] == 'profile.background'), None)
            entry = {'fact_key': 'profile.background', 'content': f'版本{iteration}', 'evidence': 'e'}
            if current:
                entry.update(supersedes=current['id'], expected_version=current['version'])
            store.save(None, 'profile', [entry], f'cc-4-{iteration}')
            if iteration == 0:
                first_written.set()
            iteration += 1

    writer_thread = threading.Thread(target=writer, daemon=True)
    writer_thread.start()
    assert first_written.wait(5)
    archive = tmp_path / 'cc.zip'
    backup(store, str(archive))
    stop.set()
    writer_thread.join(10)

    restore(str(archive), str(tmp_path / 'restored'))
    reopened = Store(tmp_path / 'restored')
    with sqlite3.connect(reopened.path) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    active = [x for x in reopened.profile(None, max_chars=48000)['items']
              if x['fact_key'] == 'profile.background']
    assert len(active) == 1 and active[0]['status'] == 'active'
    with reopened.db() as db:
        assert not db.execute(
            "SELECT id FROM batches WHERE status='pending' AND payload IS NULL").fetchall()
        assert not db.execute(
            "SELECT id FROM batches WHERE status='saved' AND result IS NULL").fetchall()


def test_readers_never_observe_a_half_deleted_entry(store):
    """B3: 读取与删除交错 → 读者只会看到完整条目，删除终态无正文残留。"""
    identifiers = []
    for index in range(8):
        item = owner_save(store, {'content': f'笔记{index}', 'evidence': 'e'}, f'cc-5-{index}')
        identifiers.append(item['id'])
    stop = threading.Event()
    problems = []

    def reader():
        while not stop.is_set():
            for item in store.profile(None, max_chars=48000)['items']:
                if not (item.get('content') or '').strip():
                    problems.append(('half', item['id']))
                if item['status'] != 'active':
                    problems.append(('status', item['id'], item['status']))

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()
    for identifier in identifiers:
        store.delete(identifier)
    stop.set()
    reader_thread.join(5)
    assert problems == []
    with store.db() as db:
        remaining = db.execute('SELECT count(*) FROM memory WHERE content IS NOT NULL').fetchone()[0]
    assert remaining == 0
