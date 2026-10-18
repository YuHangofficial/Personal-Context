"""NightOps 01 — Gate A3: deletion and privacy lifecycle, plus restore hardening.

Only synthetic sensitive strings appear here. A deleted memory must leave no
body behind on any read path, and that holds across export, backup, restore and
reopen.
"""
from __future__ import annotations

import json

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS
from tests.grants import FULL


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def test_a_deleted_memory_leaves_no_body_on_any_read_path(store):
    item = owner_save(store, {'fact_key': 'profile.occupation',
                              'content': '被删的工作', 'evidence': 'e'}, 'lc-1')
    store.delete(item['id'])
    assert store.profile(None, max_chars=48000)['items'] == []
    assert store.profile(None, max_chars=48000, history=True)['items'] == []
    assert store.memory(None, 'profile', query='被删', history=True, max_chars=48000)['items'] == []
    export = store.export()
    tombstones = [x for x in export['memory'] if x['id'] == item['id']]
    assert tombstones
    assert all(x['status'] == 'deleted' and x['content'] is None and x['value'] is None
               for x in tombstones)
    with store.db() as db:
        assert all(r[0] is None for r in db.execute(
            'SELECT content FROM memory WHERE id=?', (item['id'],)).fetchall())


def test_backup_and_restore_never_resurrect_a_deleted_body(store, tmp_path):
    from pac.transfer import backup, restore
    item = owner_save(store, {'fact_key': 'profile.occupation',
                              'content': '已删内容', 'evidence': 'e'}, 'lc-2')
    store.delete(item['id'])
    archive = tmp_path / 'lc.zip'
    backup(store, str(archive))
    restore(str(archive), str(tmp_path / 'restored'))
    reopened = Store(tmp_path / 'restored')
    assert reopened.profile(None, max_chars=48000)['items'] == []
    with reopened.db() as db:
        assert all(r[0] is None for r in db.execute('SELECT content FROM memory').fetchall())
        assert all(r[0] == 'deleted' for r in db.execute('SELECT status FROM memory').fetchall())


def test_rules_block_audit_records_the_rule_not_the_memory(store):
    """A3: rules:block 的审计记录配置本身（关键词），绝不记录被拦截的记忆正文。"""
    from pac.service import Service
    store.block(keyword='合成敏感词-9988')
    client = store.connect_user('codex', **FULL)
    service = Service(store.root)
    memory_text = '包含合成敏感词-9988的目标'
    with pytest.raises(ValueError, match='不记录'):
        service.call(client['token'], 'context_record_observations',
                     {'entries': [{'fact_key': 'profile.goals', 'content': memory_text,
                                   'evidence': 'e'}], 'idempotency_key': 'lc-3'})
    audit = store.config_audit()
    assert any(r['operation'] == 'rules:block' and '合成敏感词-9988' in (r['detail'] or '')
               for r in audit)
    assert all(memory_text not in (r['detail'] or '') for r in audit)
    for row in store.access_log():
        assert memory_text not in json.dumps(row, ensure_ascii=False)
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM memory').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM batches').fetchone()[0] == 0


def test_ai_requested_and_owner_deletion_share_the_same_privacy_semantics(store):
    """A3: AI 建议并经用户批准的删除，与用户主动删除走同一隐私语义。"""
    owner_deleted = owner_save(store, {'fact_key': 'profile.occupation',
                                       'content': '岗位A', 'evidence': 'e'}, 'lc-4a')
    ai_deleted = owner_save(store, {'fact_key': 'profile.interests',
                                    'content': '爱好B', 'evidence': 'e'}, 'lc-4b')
    store.delete(owner_deleted['id'])
    client = store.connect_user('codex', **FULL)
    view = store.profile(client['token'], max_chars=48000)
    target = next(x for x in view['items'] if x['fact_key'] == 'profile.interests')
    store.request_removal(client['token'], target['id'], '不再准确',
                          target['version'], 'lc-4c')
    batch = store.pending()[0]
    store.review(batch['id'], batch['current_revision'], True)

    with store.db() as db:
        for identifier in (owner_deleted['id'], ai_deleted['id']):
            rows = db.execute('SELECT status,content,value FROM memory WHERE id=?',
                              (identifier,)).fetchall()
            assert rows and all(r['status'] == 'deleted' and r['content'] is None
                                and r['value'] is None for r in rows)
    assert store.profile(None, max_chars=48000)['items'] == []
    export = store.export()
    for identifier in (owner_deleted['id'], ai_deleted['id']):
        assert all(x['content'] is None for x in export['memory'] if x['id'] == identifier)


def test_reopening_cleans_orphan_context_meta_after_delete(store):
    """A3: 绕过上层直接删除留下的孤儿 context_meta，在下次启动时被收养清理。

    The cleanup runs when the context layer initialises - which the app always
    does at startup (`create_app` constructs `ContextService`) - not on a bare
    `Store` open.
    """
    from pac.context import ContextService
    from pac.store import Store as LegacyStore
    context = ContextService(store)
    context.create('一条上下文笔记', category='notes', title='标题')
    entry = next(x for x in context.list_entries(limit=200)['items'] if x['title'] == '标题')
    LegacyStore.delete(store, entry['id'])
    with store.db() as db:
        assert db.execute('SELECT 1 FROM context_meta WHERE id=?', (entry['id'],)).fetchone()
    reopened = Store(store.root)
    ContextService(reopened)
    with reopened.db() as db:
        assert db.execute('SELECT 1 FROM context_meta WHERE id=?',
                          (entry['id'],)).fetchone() is None


def test_history_keeps_superseded_bodies_but_never_deleted_ones(store):
    first = owner_save(store, {'fact_key': 'profile.goals', 'content': '第一版', 'evidence': 'e'}, 'lc-6a')
    owner_save(store, {'fact_key': 'profile.goals', 'content': '第二版', 'evidence': 'e',
                       'supersedes': first['id'], 'expected_version': first['version']}, 'lc-6b')
    history = store.profile(None, max_chars=48000, history=True)['items']
    versions = sorted((x for x in history if x['id'] == first['id']), key=lambda x: x['version'])
    assert [x['version'] for x in versions] == [1, 2]
    assert [x['content'] for x in versions] == ['第一版', '第二版']
    assert [x['current_state'] for x in versions] == ['historical', 'current']
    store.delete(first['id'])
    assert all(x['id'] != first['id']
               for x in store.profile(None, max_chars=48000, history=True)['items'])


def test_restore_rejects_traversal_duplicate_and_tampered_archives(store, tmp_path):
    """B4: 恶意路径、重复条目、内容篡改三种畸形备份都必须被干净拒绝。"""
    import zipfile
    from pac.transfer import backup, restore
    owner_save(store, {'fact_key': 'profile.goals', 'content': '内容', 'evidence': 'e'}, 'lc-7')
    archive = tmp_path / 'good.zip'
    backup(store, str(archive))

    evil = tmp_path / 'evil.zip'
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(evil, 'w') as target:
        for name in source.namelist():
            target.writestr(name, source.read(name))
        target.writestr('../escape.txt', 'x')
    with pytest.raises(ValueError, match='清单不匹配'):
        restore(str(evil), str(tmp_path / 'r1'))
    assert not (tmp_path / 'r1').exists()

    duplicate = tmp_path / 'dup.zip'
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(duplicate, 'w') as target:
        for name in source.namelist():
            target.writestr(name, source.read(name))
        target.writestr('manifest.json', source.read('manifest.json'))
    with pytest.raises(ValueError, match='重复或过大'):
        restore(str(duplicate), str(tmp_path / 'r2'))
    assert not (tmp_path / 'r2').exists()

    tampered = tmp_path / 'tampered.zip'
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(tampered, 'w') as target:
        for name in source.namelist():
            data = source.read(name)
            if name == 'memory.sqlite3':
                data = b'x' + data[1:]
            target.writestr(name, data)
    with pytest.raises(ValueError, match='校验失败'):
        restore(str(tampered), str(tmp_path / 'r3'))
    assert not (tmp_path / 'r3').exists()
