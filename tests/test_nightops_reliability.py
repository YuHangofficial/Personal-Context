"""NightOps 01 — Gate B1/B2: transactional fault injection and a seeded state machine.

Each test pins an invariant the Phase 1 suite does not cover, with synthetic
throwaway data, injected failures and bounded loops only.

Three tests here are the Gate D regression tests: they fail on the pre-fix tree
by design and document the defect they reproduce.

- test_review_with_an_overlong_custom_category_fails_before_committing (A1-1)
- test_review_survives_a_transient_category_filing_failure_honestly   (A1-1)
- test_a_mixed_create_update_removal_batch_bumps_revision_once        (A1-2)
"""
from __future__ import annotations

import random
import sqlite3
import threading

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.store import PROFILE_KEYS


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def connect(store, name='codex'):
    return store.connect_user(name, can_write=True, categories=sorted(PROFILE_KEYS))


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def report(operation, category, content='新内容', target=None):
    item = {'operation': operation, 'category': category, 'content': content,
            'evidence': '合成依据', 'reason': '合成理由', 'confidence': 'stated'}
    if target:
        item['target'] = target
    return {'protocol': 'personal-context/memory-report', 'version': 1,
            'agent': {'name': 'claude-code', 'session': 's'}, 'reports': [item]}


def revision_of(store):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT revision FROM scopes WHERE id='profile'").fetchone()[0]


# --------------------------------------------------------------------------- #
# A1: the review commit is the transaction boundary, and its failure modes
# --------------------------------------------------------------------------- #

def test_review_with_an_overlong_custom_category_fails_before_committing(store):
    """A1-1: 协议允许 64 字类别，但归档层只接受 24 字。批准必须在提交前拒绝。

    Pre-fix the same exception was raised *after* the review transaction had
    committed: the memory was saved, the batch was consumed and the category
    silently fell back to the default bucket - while the caller saw an error.
    """
    client = connect(store)
    submitted = store.submit_memory_reports(
        client['token'], report('create', 'x' * 30, '自定义类别的记忆'), 'rel-1')
    assert submitted['status'] == 'pending'
    batch = store.pending()[0]
    with pytest.raises(ValueError, match='24 字'):
        store.review(batch['id'], batch['current_revision'], True)
    # 审核没有生效：批次仍在队列，记忆没有写入，也没有留下任何元数据
    assert [b['id'] for b in store.pending()] == [batch['id']]
    assert store.profile(None, max_chars=48000)['items'] == []
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM memory').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM profile_meta').fetchone()[0] == 0


def test_review_survives_a_transient_category_filing_failure_honestly(store, monkeypatch):
    """A1-1: 提交后的分类归档失败不能变成一次『报错的成功』。

    The memory write is the commit; the category filing that follows it must
    never fail the whole review, and it must not pretend it succeeded either.
    """
    client = connect(store)
    store.submit_memory_reports(client['token'], report('create', '自定义类别', '一条内容'), 'rel-2')
    batch = store.pending()[0]

    def boom(self, *args, **kwargs):
        raise RuntimeError('数据库忙')

    monkeypatch.setattr(ContextService, 'record_origin', boom)
    result = store.review(batch['id'], batch['current_revision'], True)
    assert result['status'] == 'saved'
    # 记忆已保存；分类写入失败被如实记进结果，而不是抛错或假装成功
    assert any(issue.get('category') == '自定义类别'
               for issue in result.get('filing_issues', []))
    contents = [x['content'] for x in store.profile(None, max_chars=48000)['items']]
    assert '一条内容' in contents
    assert store.pending() == []


def test_a_mixed_create_update_removal_batch_bumps_revision_once(store):
    """A1-2: 同批新增+替代+删除只推进一次 revision。

    Pre-fix, `_apply` bumped once for the writes and the removal branch bumped
    again, so one review advanced the scope revision by two.
    """
    client = connect(store)
    owner_save(store, {'fact_key': 'profile.goals', 'content': '旧目标', 'evidence': 'e'}, 'rel-3a')
    owner_save(store, {'fact_key': 'profile.background', 'content': '待删除背景', 'evidence': 'e'}, 'rel-3b')
    view = store.profile(client['token'], max_chars=48000)
    goals = next(x for x in view['items'] if x['fact_key'] == 'profile.goals')
    background = next(x for x in view['items'] if x['fact_key'] == 'profile.background')

    document = report('create', 'profile.skills', '会 Rust')
    document['reports'].append(
        report('update', 'profile.goals', '新目标',
               {'id': goals['id'], 'version': goals['version']})['reports'][0])
    document['reports'].append(
        report('delete', 'profile.background', '',
               {'id': background['id'], 'version': background['version']})['reports'][0])
    store.submit_memory_reports(client['token'], document, 'rel-3c')
    batch = store.pending()[0]

    before = revision_of(store)
    result = store.review(batch['id'], batch['current_revision'], True)
    after = revision_of(store)
    assert result['status'] == 'saved'
    assert after == before + 1

    items = {x['fact_key']: x for x in store.profile(None, max_chars=48000)['items']}
    assert items['profile.skills']['content'] == '会 Rust'
    assert items['profile.goals']['content'] == '新目标'
    assert 'profile.background' not in items
    goals_versions = sorted(x['version'] for x in store.profile(
        None, max_chars=48000, history=True)['items'] if x['id'] == goals['id'])
    assert goals_versions == [1, 2]
    with sqlite3.connect(store.path) as db:
        rows = db.execute('SELECT version,status,content FROM memory WHERE id=? ORDER BY version',
                          (background['id'],)).fetchall()
        assert rows and all(r[1] == 'deleted' and r[2] is None for r in rows)


def test_a_review_crash_mid_apply_leaves_the_batch_pending(store, monkeypatch):
    """A1: 审核中途进程终止 = 事务回滚；批次仍在队列，什么也没有写入。"""
    client = connect(store)
    store.submit_memory_reports(client['token'], report('create', 'profile.goals', '崩溃测试'), 'rel-4')
    batch = store.pending()[0]
    original = Store._apply

    def crash(self, db, batch_id, actor, scope, entries, reviewed=False):
        original(self, db, batch_id, actor, scope, entries, reviewed)
        raise RuntimeError('进程意外终止')

    monkeypatch.setattr(Store, '_apply', crash)
    with pytest.raises(RuntimeError, match='意外终止'):
        store.review(batch['id'], batch['current_revision'], True)
    assert [b['id'] for b in store.pending()] == [batch['id']]
    assert store.profile(None, max_chars=48000)['items'] == []
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM profile_meta').fetchone()[0] == 0


def test_a_save_crash_mid_apply_persists_nothing(store, monkeypatch):
    """A1: 写入中途崩溃 = 整批消失，连批次行都不留，重试即全新提交。"""
    original = Store._apply

    def crash(self, db, batch_id, actor, scope, entries, reviewed=False):
        original(self, db, batch_id, actor, scope, entries, reviewed)
        raise RuntimeError('进程意外终止')

    monkeypatch.setattr(Store, '_apply', crash)
    with pytest.raises(RuntimeError, match='意外终止'):
        store.save(None, 'profile', [{'fact_key': 'profile.goals', 'content': '崩溃', 'evidence': 'e'}], 'rel-5')
    assert store.profile(None, max_chars=48000)['items'] == []
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM batches').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM memory').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM profile_meta').fetchone()[0] == 0


def test_a_failed_review_state_write_keeps_the_save_replayable(store, monkeypatch):
    """A1: 提交已生效但 review_state 记录失败 → 调用方看到错误，重试幂等且不产生第二行。

    This pins the *designed* behaviour: the batch and its result are committed
    before `_review_result` runs, so a replay with the same idempotency key
    returns the same outcome instead of duplicating the proposal.
    """
    client = connect(store)
    calls = {'n': 0}
    original = Store._review_result

    def flaky(self, *args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('review_state 忙')
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, '_review_result', flaky)
    entry = {'content': '一条观察', 'evidence': 'e'}
    with pytest.raises(RuntimeError, match='忙'):
        store.save(client['token'], 'profile', [entry], 'rel-6')
    replay = store.save(client['token'], 'profile', [entry], 'rel-6')
    assert replay['status'] == 'pending'
    with store.db() as db:
        count = db.execute('SELECT count(*) FROM batches WHERE actor=? AND idem=?',
                           (client['id'], 'rel-6')).fetchone()[0]
    assert count == 1


def test_approving_or_rejecting_the_same_batch_twice_is_a_clean_refusal(store):
    """B1: 审核操作重复请求是可恢复的干净错误，而不是二次生效。"""
    client = connect(store)
    store.submit_memory_reports(client['token'], report('create', 'profile.goals', '只批准一次'), 'rel-7')
    batch = store.pending()[0]
    first = store.review(batch['id'], batch['current_revision'], True)
    assert first['status'] == 'saved'
    with pytest.raises(ValueError, match='待确认记录不存在'):
        store.review(batch['id'], revision_of(store), True)
    with pytest.raises(ValueError, match='待确认记录不存在'):
        store.review(batch['id'], revision_of(store), False)
    active = [x for x in store.profile(None, max_chars=48000)['items']
              if x['fact_key'] == 'profile.goals']
    assert len(active) == 1 and active[0]['version'] == 1


# --------------------------------------------------------------------------- #
# B2: a seeded random state machine over the whole proposal lifecycle
# --------------------------------------------------------------------------- #

FACT_POOL = ['profile.preferred_name', 'profile.occupation', 'profile.skills', 'profile.interests']


def _current(store, fact_key):
    return next((x for x in store.profile(None, max_chars=48000)['items']
                 if x['fact_key'] == fact_key), None)


def _step(store, clients, rng, op):
    if op == 'owner_write':
        fact_key = rng.choice(FACT_POOL)
        entry = {'fact_key': fact_key, 'content': f'owner-{rng.randrange(10 ** 6)}', 'evidence': 'e'}
        current = _current(store, fact_key)
        if current:
            entry.update(supersedes=current['id'], expected_version=current['version'])
        store.save(None, 'profile', [entry], f'sm-{rng.randrange(10 ** 9)}')
    elif op in ('ai_propose', 'ai_update'):
        client = rng.choice(list(clients.values()))
        fact_key = rng.choice(FACT_POOL)
        entry = {'fact_key': fact_key, 'content': f'ai-{rng.randrange(10 ** 6)}', 'evidence': 'e'}
        current = _current(store, fact_key)
        if op == 'ai_update' and current:
            entry.update(supersedes=current['id'], expected_version=current['version'])
        store.save(client['token'], 'profile', [entry], f'sm-{rng.randrange(10 ** 9)}')
    elif op in ('review', 'reject'):
        batches = store.pending()
        if batches:
            batch = rng.choice(batches)
            store.review(batch['id'], batch['current_revision'], op == 'review')
    elif op == 'delete':
        items = store.profile(None, max_chars=48000)['items']
        if items:
            store.delete(rng.choice(items)['id'])
    elif op == 'removal':
        client = rng.choice(list(clients.values()))
        items = [x for x in store.profile(client['token'], max_chars=48000)['items'] if x['fact_key']]
        if items:
            target = rng.choice(items)
            store.request_removal(client['token'], target['id'], '不再准确',
                                  target['version'], f'sm-{rng.randrange(10 ** 9)}')


def _check_invariants(store, clients):
    with store.db() as db:
        duplicated = db.execute(
            "SELECT fact_key FROM memory WHERE scope='profile' AND status='active' "
            "AND fact_key IS NOT NULL GROUP BY fact_key HAVING count(*)>1").fetchall()
        assert not duplicated, '同一事实键出现多个 active 版本'
        gapped = db.execute(
            'SELECT id FROM memory GROUP BY id HAVING count(*)!=max(version)').fetchall()
        assert not gapped, '版本号不连续'
        leaked = db.execute(
            "SELECT id FROM memory WHERE status='deleted' AND (content IS NOT NULL OR value IS NOT NULL)"
        ).fetchall()
        assert not leaked, '已删除条目仍保留正文'
        assert not db.execute(
            "SELECT id FROM batches WHERE status='pending' AND payload IS NULL").fetchall()
        assert not db.execute(
            "SELECT id FROM batches WHERE status='saved' AND result IS NULL").fetchall()
    denied = {r['item_id'] for r in store.entry_denies()}
    for client in clients.values():
        view = store.profile(client['token'], max_chars=48000)
        visible = {x['id'] for x in view['items']}
        assert not (visible & {d for d in denied if d in visible}), '被禁止条目仍可见'
        for x in view['items']:
            assert x['status'] == 'active'
            assert (x.get('content') or '').strip(), '读到半删除条目'
    preview = store.preview(clients['codex']['id'])
    real = store.profile(clients['codex']['token'], max_chars=48000)
    assert {x['id'] for x in preview['items']} == {x['id'] for x in real['items']}


def test_seeded_random_sequences_preserve_invariants(store):
    """B2: 固定种子的随机操作序列；每一步之后核对事实唯一性、版本连续性与可见性。

    Expected failures (ValueError/Denied) are part of the sequence; what must
    never happen is an invariant violation. Bounded: 6 seeds x 40 steps.
    """
    clients = {'codex': connect(store, 'codex'), 'claude-code': connect(store, 'claude-code')}
    for seed in range(6):
        rng = random.Random(seed)
        for step in range(40):
            op = rng.choice(['owner_write', 'ai_propose', 'ai_update', 'review',
                             'reject', 'delete', 'removal'])
            try:
                _step(store, clients, rng, op)
            except (ValueError, PermissionError):
                pass
            if step % 5 == 0:
                _check_invariants(store, clients)
        _check_invariants(store, clients)
        with sqlite3.connect(store.path) as db:
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
