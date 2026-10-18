"""PAC-G01 · 外部来源生命周期：删除 / 移出 / 撤权 / 同步失败 / 路径越界。

对象是本地文件夹来源（localdir）。规则（均由真实后端强制，不是前端状态）：

* 文件被删除、重命名或移出授权目录：下一次**有效同步**把它从 AI 可读缓存中撤下
  （墓碑 + 搜索索引移除 + changes 流里有 deleted 事件），不留历史缓存或旧路径别名。
* 撤销某个 AI 对来源的授权：立即阻断该 AI 读取，不需要等同步。
* 三类结果必须区分：明确删除（visibility=deleted）、来源不可访问
  （status=blocked，错误码 localdir_*）、普通同步失败（status=pending，sync_error_*）。
  后两类都不会产生删除事件，也不会删任何东西——只是在无法证明缓存仍有效时
  暂停对外提供，等待恢复。
* 链接（符号链接、Windows 目录联接）从不跟随；根目录被换成链接则拒绝整个来源。

全部使用合成数据与 pytest 临时目录。
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

import pac.bus.store as bus_store
from pac.bus.connectors import LocalDir
from pac.bus.store import Unavailable
from pac.bus.worker import step
from pac.profile import Store
from pac.service import Service
from pac.sources import Sources
from tests.g01_support import mcp_calls
from tests.grants import FULL, READ_ALL

windows_only = pytest.mark.skipif(sys.platform != 'win32',
                                  reason='目录联接（junction）只存在于 Windows')


@pytest.fixture
def world(tmp_path):
    """A synced localdir source with two files, read-granted to two AI clients."""
    data = tmp_path / 'data'
    folder = tmp_path / 'notes'
    folder.mkdir()
    (folder / 'intro.md').write_text('# 自我介绍\n\n一名本科生。', encoding='utf-8')
    (folder / 'todo.txt').write_text('明天去图书馆。', encoding='utf-8')
    store = Store(data)
    sources = Sources(store)
    source = sources.configure('localdir', '本地知识库', str(folder), {})['source']
    codex = store.connect_user('codex', **FULL)
    claude = store.connect_user('claude-code', **READ_ALL)
    for client in (codex, claude):
        sources.grant(client['id'], source, 'markdown', enabled=True)
    ctx = types.SimpleNamespace(
        tmp=tmp_path, data=data, folder=folder, store=store, sources=sources,
        source=source, codex=codex, claude=claude)
    first = step(store.bus, source=source)
    assert first['worked'] and first['complete'] is True
    return ctx


# ── helpers ────────────────────────────────────────────────────────────────

def sync(w):
    """Make the collection due now and run exactly one sync step."""
    with w.store.bus.db() as db:
        db.execute('UPDATE jobs SET due=0 WHERE source=?', (w.source,))
    return step(w.store.bus, source=w.source)


def titles(w, client):
    rows = w.store.bus.search(client['id'], include_body=True)['results']
    return {r['title'] for r in rows}


def active_native_ids(w):
    with w.store.bus.db() as db:
        return {r['native_id'] for r in db.execute(
            "SELECT native_id FROM items WHERE source=? AND visibility='active'", (w.source,))}


def item_id(w, native_id):
    with w.store.bus.db() as db:
        return db.execute('SELECT id FROM items WHERE source=? AND native_id=?',
                          (w.source, native_id)).fetchone()['id']


def collection(w):
    with w.store.bus.db() as db:
        return dict(db.execute('SELECT status,error,authorized FROM collections WHERE source=?',
                               (w.source,)).fetchone())


def visibility_trail(w, native_id):
    """Every visibility an item has been announced with, oldest first."""
    iid = item_id(w, native_id)
    with w.store.bus.db() as db:
        return [r['visibility'] for r in db.execute(
            'SELECT visibility FROM events WHERE id=? ORDER BY seq', (iid,))]


def deleted_event_count(w):
    with w.store.bus.db() as db:
        return db.execute("SELECT count(*) FROM events WHERE source=? AND visibility='deleted'",
                          (w.source,)).fetchone()[0]


def make_junction(link, target):
    done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                          capture_output=True)
    if done.returncode != 0:
        pytest.skip('此环境无法创建目录联接')


def make_symlink(link, target, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip('此环境没有创建符号链接所需的权限（Windows 需要开发者模式或管理员）')


# ── 删除 / 移出 / 重命名 ────────────────────────────────────────────────────

def test_deleted_file_leaves_every_ai_read_path_at_the_next_sync(world):
    w = world
    gone = item_id(w, 'todo.txt')
    assert titles(w, w.codex) == titles(w, w.claude) == {'intro', 'todo'}
    (w.folder / 'todo.txt').unlink()
    # 约定：删除在「下一次有效同步」时才被识别——同步之前缓存仍是上次看到的状态。
    assert titles(w, w.claude) == {'intro', 'todo'}

    assert sync(w)['complete'] is True

    for client in (w.codex, w.claude):
        assert titles(w, client) == {'intro'}
        with pytest.raises(Unavailable):
            w.store.bus.get(client['id'], gone)
        assert w.store.bus.search(client['id'], '图书馆')['count'] == 0     # 搜索索引也撤下
        bundle = w.store.bus.bundle(client['id'], ids=[gone, item_id(w, 'intro.md')])
        assert [i['title'] for i in bundle['items']] == ['intro']
        assert {'id': gone, 'reason': 'unavailable'} in bundle['omitted']
        announced = [(c['id'], c['visibility'])
                     for c in w.store.bus.changes(client['id'])['changes']]
        assert (gone, 'deleted') in announced                                # changes 流可见
    assert collection(w) == {'status': 'ok', 'error': None, 'authorized': 1}


def test_a_file_moved_out_of_the_root_is_treated_as_leaving_the_scope(world):
    w = world
    outside = w.tmp / 'elsewhere'
    outside.mkdir()
    (w.folder / 'todo.txt').rename(outside / 'todo.txt')
    assert sync(w)['complete'] is True
    assert titles(w, w.claude) == {'intro'}
    assert active_native_ids(w) == {'intro.md'}
    # 移出去的文件没有以新路径出现：没有历史缓存，也没有别名。
    with w.store.bus.db() as db:
        assert db.execute("SELECT count(*) FROM items WHERE native_id LIKE '%elsewhere%'"
                          ).fetchone()[0] == 0
    with pytest.raises(Unavailable):
        w.store.bus.get(w.claude['id'], item_id(w, 'todo.txt'))


def test_rename_withdraws_the_old_name_and_serves_the_new_one(world):
    w = world
    (w.folder / 'todo.txt').rename(w.folder / 'plans.txt')
    assert sync(w)['complete'] is True
    assert titles(w, w.codex) == {'intro', 'plans'}
    assert active_native_ids(w) == {'intro.md', 'plans.txt'}
    assert visibility_trail(w, 'todo.txt')[-1] == 'deleted'


def test_hidden_folders_are_never_read_and_hiding_a_folder_withdraws_it(world):
    w = world
    (w.folder / '.private').mkdir()
    (w.folder / '.private' / 'secret.md').write_text('隐藏目录里的内容', encoding='utf-8')
    (w.folder / 'sub').mkdir()
    (w.folder / 'sub' / 'inner.md').write_text('# 子目录笔记', encoding='utf-8')
    assert sync(w)['complete'] is True
    assert active_native_ids(w) == {'intro.md', 'todo.txt', 'sub/inner.md'}
    (w.folder / 'sub').rename(w.folder / '.sub')            # 事后把目录改成隐藏目录
    assert sync(w)['complete'] is True
    assert active_native_ids(w) == {'intro.md', 'todo.txt'}
    assert 'inner' not in titles(w, w.claude)


def test_a_file_that_comes_back_is_served_again_and_announced(world):
    w = world
    (w.folder / 'todo.txt').unlink()
    sync(w)
    assert titles(w, w.claude) == {'intro'}
    (w.folder / 'todo.txt').write_text('明天去图书馆。', encoding='utf-8')
    sync(w)
    assert titles(w, w.claude) == {'intro', 'todo'}
    # 内容完全相同、版本哈希相同：回归也必须作为变化出现在 changes 流里。
    assert visibility_trail(w, 'todo.txt') == ['active', 'deleted', 'active']


def test_repeated_sync_changes_nothing(world):
    w = world
    with w.store.bus.db() as db:
        before = db.execute('SELECT count(*) FROM events').fetchone()[0]
    for _ in range(3):
        assert sync(w)['complete'] is True
    assert active_native_ids(w) == {'intro.md', 'todo.txt'}
    with w.store.bus.db() as db:
        assert db.execute('SELECT count(*) FROM events').fetchone()[0] == before
        assert db.execute('SELECT count(*) FROM items WHERE source=?',
                          (w.source,)).fetchone()[0] == 2


def test_item_active_reports_withdrawn_and_unknown_items(world):
    w = world
    gone = item_id(w, 'todo.txt')
    assert w.store.bus.item_active(gone) is True
    (w.folder / 'todo.txt').unlink()
    sync(w)
    assert w.store.bus.item_active(gone) is False
    assert w.store.bus.item_active('not-an-item') is False


# ── 撤权即断（后端 ACL，不依赖同步或前端） ──────────────────────────────────

def test_revoking_one_clients_grant_blocks_that_client_at_once(world):
    w = world
    todo = item_id(w, 'todo.txt')
    assert titles(w, w.codex) == titles(w, w.claude) == {'intro', 'todo'}
    w.sources.grant(w.codex['id'], w.source, 'markdown', enabled=False)    # 没有同步
    assert titles(w, w.codex) == set()
    with pytest.raises(Unavailable):
        w.store.bus.get(w.codex['id'], todo)
    assert w.store.bus.bundle(w.codex['id'], ids=[todo])['items'] == []
    assert w.store.bus.changes(w.codex['id'])['changes'] == []
    assert w.store.bus.sources(w.codex['id'])['sources'] == []
    assert titles(w, w.claude) == {'intro', 'todo'}                         # 另一个 AI 不受影响


def test_a_disabled_source_blocks_every_client_at_once(world):
    w = world
    with w.store.bus.db() as db:
        db.execute('UPDATE sources SET enabled=0 WHERE id=?', (w.source,))
    for client in (w.codex, w.claude):
        assert titles(w, client) == set()
        with pytest.raises(Unavailable):
            w.store.bus.get(client['id'], item_id(w, 'todo.txt'))
    with w.store.bus.db() as db:
        db.execute('UPDATE sources SET enabled=1 WHERE id=?', (w.source,))
    assert titles(w, w.claude) == {'intro', 'todo'}


# ── 三类结果必须区分：明确删除 / 来源不可访问 / 普通同步失败 ────────────────

def test_an_unreachable_root_blocks_the_source_without_declaring_deletions(world):
    w = world
    shutil.rmtree(w.folder)
    result = sync(w)
    assert result['status'] == 'blocked' and result['reason'] == 'localdir_root_missing'
    assert collection(w) == {'status': 'blocked', 'error': 'localdir_root_missing', 'authorized': 0}
    # 来源「不可访问」不是「被删除」：没有任何墓碑，也没有 deleted 事件……
    with w.store.bus.db() as db:
        assert db.execute("SELECT count(*) FROM items WHERE visibility='deleted'").fetchone()[0] == 0
    assert deleted_event_count(w) == 0
    # ……但在无法证明缓存仍有效时，共享缓存向拒绝方向失效。
    for client in (w.codex, w.claude):
        assert titles(w, client) == set()
        with pytest.raises(Unavailable):
            w.store.bus.get(client['id'], item_id(w, 'intro.md'))
    # 被阻断的来源不会自己恢复：路径回来后也要所有者重新检查。
    w.folder.mkdir()
    (w.folder / 'intro.md').write_text('# 自我介绍\n\n一名本科生。', encoding='utf-8')
    assert step(w.store.bus, source=w.source) == {'worked': False}
    assert titles(w, w.claude) == set()
    w.sources.schedule(w.source)
    assert step(w.store.bus, source=w.source)['complete'] is True
    assert titles(w, w.claude) == {'intro'}
    assert active_native_ids(w) == {'intro.md'}              # 这时 todo 才因确实不在而被撤下


def test_an_unreadable_directory_walk_fails_closed_instead_of_faking_deletions(world, monkeypatch):
    w = world
    import pac.bus.connectors as connectors

    def broken_walk(top, onerror=None, **kwargs):
        onerror(PermissionError('denied for test'))
        return iter(())
    monkeypatch.setattr(connectors.os, 'walk', broken_walk)
    result = sync(w)
    assert result['status'] == 'blocked' and result['reason'] == 'localdir_unreadable'
    assert collection(w)['error'] == 'localdir_unreadable'
    with w.store.bus.db() as db:        # 把「读不了」当成「空清单」会误删全部缓存
        assert db.execute("SELECT count(*) FROM items WHERE visibility='active'").fetchone()[0] == 2
    assert deleted_event_count(w) == 0
    assert titles(w, w.claude) == set()


def test_an_unexpected_sync_error_suspends_reads_and_recovers_by_itself(world, monkeypatch):
    w = world

    def hiccup(self, collection_config, cursor):
        raise OSError('simulated disk hiccup')
    monkeypatch.setattr(LocalDir, 'page', hiccup)
    result = sync(w)
    assert result['status'] == 'retry_scheduled' and result['error_type'] == 'OSError'
    # 普通同步失败：既不是 blocked，也不是删除。
    assert collection(w) == {'status': 'pending', 'error': 'sync_error_OSError', 'authorized': 1}
    assert deleted_event_count(w) == 0
    assert titles(w, w.claude) == set()                      # 无法证明有效：暂停提供
    status = w.store.bus.sources(w.codex['id'])['sources'][0]
    assert status['status'] == 'pending' and status['error'] == 'sync_error_OSError'
    assert status['cache_available'] is False
    monkeypatch.undo()
    assert sync(w)['complete'] is True                       # 不需要所有者介入
    assert collection(w) == {'status': 'ok', 'error': None, 'authorized': 1}
    assert titles(w, w.claude) == {'intro', 'todo'}
    assert deleted_event_count(w) == 0


def test_a_commit_that_dies_midway_deletes_nothing(world, monkeypatch):
    """墓碑与新记录在同一个事务里：事务中途失败时一条都不能生效。"""
    w = world
    (w.folder / 'todo.txt').unlink()
    calls = {'n': 0}
    real_now = bus_store.now

    def flaky_now():
        calls['n'] += 1
        if calls['n'] == 2:         # 第 1 次在事务外准备记录；第 2 次是事务内写墓碑事件
            raise RuntimeError('simulated crash inside the commit transaction')
        return real_now()
    monkeypatch.setattr(bus_store, 'now', flaky_now)
    result = sync(w)
    assert result['status'] == 'retry_scheduled' and result['error_type'] == 'RuntimeError'
    monkeypatch.undo()
    assert active_native_ids(w) == {'intro.md', 'todo.txt'}  # 一半的删除不存在
    assert deleted_event_count(w) == 0
    assert titles(w, w.claude) == set()                      # 同步失败：暂停提供，而不是读到旧状态
    assert sync(w)['complete'] is True                       # 下一次完整提交整体生效
    assert active_native_ids(w) == {'intro.md'}
    assert titles(w, w.claude) == {'intro'}


def test_an_unreadable_file_keeps_its_slot_but_never_serves_stale_content(world, monkeypatch):
    w = world
    real_read = Path.read_text

    def locked(self, *args, **kwargs):
        if self.name == 'todo.txt':
            raise OSError('locked by another program')
        return real_read(self, *args, **kwargs)
    with monkeypatch.context() as patched:
        patched.setattr(Path, 'read_text', locked)
        assert sync(w)['complete'] is True
    rows = {r['title']: r for r in w.store.bus.search(w.claude['id'], include_body=True)['results']}
    assert set(rows) == {'intro', 'todo'}                    # 文件还在，不能当成删除
    assert rows['todo']['body'] == '' and rows['todo']['missing_reasons'] == ['unreadable']
    assert deleted_event_count(w) == 0
    assert sync(w)['complete'] is True                       # 能读了就恢复
    rows = {r['title']: r for r in w.store.bus.search(w.claude['id'], include_body=True)['results']}
    assert '图书馆' in rows['todo']['body']


def test_an_oversized_folder_is_partial_and_only_the_verified_inventory_is_served(world, monkeypatch):
    w = world
    for number in range(1, 6):
        (w.folder / f'a{number}.md').write_text(f'# 笔记 {number}', encoding='utf-8')
    monkeypatch.setattr(LocalDir, 'MAX_FILES', 3)
    assert sync(w)['complete'] is True
    assert collection(w)['status'] == 'partial'
    assert titles(w, w.claude) == {'a1', 'a2', 'a3'}         # 排序后的前 3 个；其余不在有效范围内
    monkeypatch.setattr(LocalDir, 'MAX_FILES', 1000)
    assert sync(w)['complete'] is True
    assert collection(w)['status'] == 'ok'
    assert titles(w, w.claude) == {'a1', 'a2', 'a3', 'a4', 'a5', 'intro', 'todo'}


# ── 并发：多个 AI 同时读取，同时删除 / 重命名 ───────────────────────────────

def test_concurrent_reads_never_see_half_states_during_delete_and_rename(world):
    w = world
    legal = {frozenset({'intro', 'todo'}), frozenset({'intro', 'plans'}), frozenset({'intro'})}
    stop, removed = threading.Event(), threading.Event()
    problems, observed, reads_after = [], [], {}

    def reader(client):
        while not stop.is_set():
            was_removed = removed.is_set()      # 先取标记再读：标记之后开始的读取必须看到删除
            try:
                seen = frozenset(r['title'] for r in w.store.bus.search(
                    client['id'], include_body=True)['results'])
            except Exception as exc:            # pragma: no cover - only a real defect lands here
                problems.append(repr(exc))
                return
            observed.append(seen)
            if was_removed:
                reads_after[client['id']] = reads_after.get(client['id'], 0) + 1
                if seen != frozenset({'intro'}):
                    problems.append(f'read after deletion still saw {sorted(seen)}')
            time.sleep(0.003)

    threads = [threading.Thread(target=reader, args=(c,), daemon=True) for c in (w.codex, w.claude)]
    for thread in threads:
        thread.start()
    try:
        name = 'todo.txt'
        for _ in range(6):                      # todo ↔ plans 来回重命名，每轮一次同步
            other = 'plans.txt' if name == 'todo.txt' else 'todo.txt'
            (w.folder / name).rename(w.folder / other)
            name = other
            assert sync(w)['complete'] is True
        (w.folder / name).unlink()
        assert sync(w)['complete'] is True
        removed.set()
        deadline = time.time() + 15
        while time.time() < deadline and min(
                reads_after.get(c['id'], 0) for c in (w.codex, w.claude)) < 5:
            time.sleep(0.02)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=15)
    assert problems == []
    assert set(observed) <= legal               # 只能是完整的旧状态或完整的新状态
    assert all(reads_after.get(c['id'], 0) >= 5 for c in (w.codex, w.claude))


# ── 路径越界：目录联接、符号链接、真实路径 ──────────────────────────────────

@windows_only
def test_a_directory_junction_inside_the_root_is_never_followed(world):
    w = world
    outside = w.tmp / 'outside'
    outside.mkdir()
    (outside / 'escape.md').write_text('# 越界内容\n\n这条在授权目录之外。', encoding='utf-8')
    portal, loop = w.folder / 'portal', w.folder / 'loop'
    make_junction(portal, outside)          # 指向目录之外
    make_junction(loop, w.folder)           # 指回根目录：若被跟随会无限递归/重复
    try:
        assert sync(w)['complete'] is True
        assert active_native_ids(w) == {'intro.md', 'todo.txt'}
        assert titles(w, w.claude) == {'intro', 'todo'}
        with w.store.bus.db() as db:
            assert db.execute("SELECT count(*) FROM items WHERE body LIKE '%越界内容%'"
                              ).fetchone()[0] == 0
    finally:
        os.rmdir(portal)
        os.rmdir(loop)


@windows_only
def test_a_junction_swapped_in_for_an_ingested_folder_withdraws_its_files(world):
    w = world
    (w.folder / 'sub').mkdir()
    (w.folder / 'sub' / 'inner.md').write_text('# 子目录笔记', encoding='utf-8')
    sync(w)
    assert 'inner' in titles(w, w.claude)
    outside = w.tmp / 'outside'
    outside.mkdir()
    (outside / 'planted.md').write_text('# 被换进来的内容', encoding='utf-8')
    shutil.rmtree(w.folder / 'sub')
    make_junction(w.folder / 'sub', outside)
    try:
        assert sync(w)['complete'] is True
        assert titles(w, w.claude) == {'intro', 'todo'}      # 旧缓存撤下，新内容没进来
        assert 'planted.md' not in {n.split('/')[-1] for n in active_native_ids(w)}
    finally:
        os.rmdir(w.folder / 'sub')


@windows_only
def test_a_root_replaced_by_a_junction_is_refused_and_nothing_leaks(world):
    w = world
    elsewhere = w.tmp / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 'secret.md').write_text('# 不属于授权目录的内容', encoding='utf-8')
    shutil.rmtree(w.folder)
    make_junction(w.folder, elsewhere)       # 同一路径，现在指向别处
    try:
        result = sync(w)
        assert result['status'] == 'blocked' and result['reason'] == 'localdir_root_changed'
        assert collection(w)['error'] == 'localdir_root_changed'
        assert titles(w, w.claude) == set()
        with w.store.bus.db() as db:
            assert db.execute("SELECT count(*) FROM items WHERE native_id LIKE '%secret%'"
                              ).fetchone()[0] == 0
        assert deleted_event_count(w) == 0
    finally:
        os.rmdir(w.folder)


def test_real_symbolic_links_inside_the_root_are_never_followed(world):
    w = world
    outside = w.tmp / 'outside.md'
    outside.write_text('# 越界内容\n\n这条在授权目录之外。', encoding='utf-8')
    (w.tmp / 'outdir').mkdir()
    (w.tmp / 'outdir' / 'deep.md').write_text('# 更深处的越界内容', encoding='utf-8')
    make_symlink(w.folder / 'link.md', outside)
    make_symlink(w.folder / 'linkdir', w.tmp / 'outdir', directory=True)
    assert sync(w)['complete'] is True
    assert active_native_ids(w) == {'intro.md', 'todo.txt'}
    assert titles(w, w.claude) == {'intro', 'todo'}


def test_link_detection_does_not_depend_on_this_hosts_privileges(world, monkeypatch):
    """No symlink privilege here? Make the OS *report* a link and check we drop it."""
    w = world
    flagged = os.path.normcase(str(Path(os.path.realpath(w.folder)) / 'todo.txt'))
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        if os.path.normcase(str(path)) == flagged:
            fields = list(info)
            fields[0] = stat.S_IFLNK | 0o777
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(os, 'lstat', lstat)
    assert sync(w)['complete'] is True
    # 已缓存的文件被换成链接：不再属于有效清单，缓存同步撤下。
    assert titles(w, w.claude) == {'intro'}
    assert active_native_ids(w) == {'intro.md'}


def test_a_relative_folder_is_refused_at_setup_instead_of_resolving_against_the_cwd(world, monkeypatch):
    w = world
    monkeypatch.chdir(w.tmp)                  # 此刻 'notes' 相对当前目录恰好存在
    with pytest.raises(ValueError, match='完整路径'):
        w.sources.configure('localdir', 'relative', 'notes', {})


# ── 原始缓存 / 来源派生记忆 / 用户创建记录 / 已确认长期记忆 / 审核队列 ──────

def cite(w, native_id='intro.md'):
    iid = item_id(w, native_id)
    return [{'id': iid, 'version': w.store.bus.get(w.claude['id'], iid)['version']}]


def owner_memory(w, key, content, references=None):
    entry = {'fact_key': key, 'content': content, 'evidence': '所有者确认'}
    if references:
        entry['references'] = references
    result = w.store.save(None, 'profile', [entry], 'g01-' + key + '-' + str(len(content)))
    assert result['status'] == 'saved', result
    return result['items'][0]


def profile_contents(w, client=None):
    return {i['content'] for i in w.store.profile(client['token'] if client else None)['items']}


def test_a_memory_derived_from_a_withdrawn_file_is_hidden_from_ai_but_kept_for_the_owner(world):
    w = world
    derived, own = '来自本地知识库的背景', '与来源无关的长期目标'
    owner_memory(w, 'profile.background', derived, cite(w))
    owner_memory(w, 'profile.goals', own)                    # 所有者自己确认、没有引用任何来源
    assert {derived, own} <= profile_contents(w, w.claude)
    (w.folder / 'intro.md').unlink()
    sync(w)
    seen = profile_contents(w, w.claude)
    assert derived not in seen and own in seen               # 派生记忆撤下；独立的长期记忆不受影响
    assert derived in profile_contents(w)                    # 所有者的档案原样保留，由所有者决定
    assert {i['content'] for i in w.store.preview(w.claude['id'])['items']} == seen
    (w.folder / 'intro.md').write_text('# 自我介绍\n\n一名本科生。', encoding='utf-8')
    sync(w)
    assert derived in profile_contents(w, w.claude)          # 文件回来，同一版本的有效性随之恢复


def test_a_confirmed_memory_cannot_outlive_the_source_grant(world):
    w = world
    derived = '来自本地知识库的背景'
    owner_memory(w, 'profile.background', derived, cite(w))
    assert derived in profile_contents(w, w.claude)
    w.sources.grant(w.claude['id'], w.source, 'markdown', enabled=False)    # 无需同步，立即生效
    assert derived not in profile_contents(w, w.claude)
    assert derived in profile_contents(w)
    w.sources.grant(w.claude['id'], w.source, 'markdown', enabled=True)
    assert derived in profile_contents(w, w.claude)


def test_source_removal_never_touches_what_the_owner_created(world):
    w = world
    from pac.context import ContextService
    note = ContextService(w.store).create('这是我自己写的私人笔记', category='notes',
                                          title='私人笔记')['entry']['id']
    kept = owner_memory(w, 'profile.goals', '我自己确认的目标')
    for name in ('intro.md', 'todo.txt'):
        (w.folder / name).unlink()
    sync(w)
    assert active_native_ids(w) == set()
    assert {note, kept['id']} <= {i['id'] for i in w.store.profile(None)['items']}
    assert '我自己确认的目标' in profile_contents(w, w.claude)
    assert not any('私人笔记' in text for text in profile_contents(w, w.claude))   # 本地笔记从不交给 AI


def test_a_pending_proposal_citing_a_withdrawn_file_cannot_be_approved(world):
    w = world
    refs = cite(w, 'todo.txt')
    proposal = w.store.save(w.codex['token'], 'profile', [{
        'fact_key': 'profile.skills', 'content': '明天会去图书馆学习',
        'evidence': '读自本地知识库', 'references': refs}], 'g01-proposal')
    assert proposal['status'] == 'pending'
    (w.folder / 'todo.txt').unlink()
    sync(w)
    batch = w.store.pending()[0]
    with pytest.raises(ValueError):
        w.store.review(batch['id'], batch['current_revision'], True)
    assert '明天会去图书馆学习' not in profile_contents(w)    # 审批没能让它生效
    with pytest.raises(Unavailable):                         # AI 也不能再引用已撤下的文件
        w.store.save(w.codex['token'], 'profile', [{
            'fact_key': 'profile.skills', 'content': '另一条', 'evidence': 'e',
            'references': refs}], 'g01-proposal-2')
    batch = w.store.pending()[0]
    w.store.review(batch['id'], batch['current_revision'], False)   # 所有者可以直接拒绝
    assert w.store.pending() == []


def test_a_decision_packet_cannot_be_claimed_after_its_source_is_withdrawn(world):
    w = world
    from pac.decision import DecisionService
    from pac.store import Denied
    fact = owner_memory(w, 'profile.goals', '来自本地知识库的目标', cite(w))
    decisions = DecisionService(w.store)
    decision = decisions.create('我下个月该学什么？')['id']
    items = [{'id': fact['id'], 'version': fact['version']}]
    preview = decisions.preview(decision, items, 'agent', w.claude['id'])
    issued = decisions.release(decision, items, 'agent', preview['sha256'], w.claude['id'])
    (w.folder / 'intro.md').unlink()
    sync(w)
    # 契约：来源失效时认领不交付任何内容，而是告知「已失效」并作废这个共享包。
    claimed = decisions.claim(w.claude['token'], issued['share_id'])
    assert claimed['status'] == 'invalidated' and 'packet' not in claimed
    assert '来自本地知识库的目标' not in str(claimed)
    with pytest.raises(Denied):
        decisions.claim(w.claude['token'], issued['share_id'])


# ── 同一事实、三条传输：进程内 Service、REST、真实 MCP stdio ────────────────

def test_every_transport_stops_serving_a_deleted_file(world):
    w = world
    from fastapi.testclient import TestClient
    from pac.web import create_app
    gone = item_id(w, 'todo.txt')
    (w.folder / 'todo.txt').unlink()
    sync(w)
    token = w.claude['token']

    service = Service(w.data)                # MCP 与 REST 共用的唯一入口
    found = service.call(token, 'bus_search', {'include_body': True})
    assert {r['title'] for r in found['results']} == {'intro'}
    with pytest.raises(Unavailable):
        service.call(token, 'bus_get_item', {'identifier': gone})

    rest = TestClient(create_app(w.data, 'test-local-secret'), base_url='http://127.0.0.1:8798')
    headers = {'Authorization': 'Bearer ' + token}
    searched = rest.post('/agent/bus_search', json={'include_body': True}, headers=headers)
    assert searched.status_code == 200
    assert {r['title'] for r in searched.json()['results']} == {'intro'}
    fetched = rest.post('/agent/bus_get_item', json={'identifier': gone}, headers=headers)
    assert fetched.status_code >= 400 and '图书馆' not in fetched.text

    key = w.tmp / 'claude.key'
    key.write_text(token, encoding='utf-8')
    search, get = mcp_calls(w.data, key, [('bus_search', {'include_body': True}),
                                          ('bus_get_item', {'identifier': gone})])
    assert search[0] is False and {r['title'] for r in search[1]['results']} == {'intro'}
    assert get[0] is True and '图书馆' not in get[2]


def test_revoking_a_grant_blocks_every_transport_at_once(world):
    w = world
    from fastapi.testclient import TestClient
    from pac.web import create_app
    token = w.claude['token']
    todo = item_id(w, 'todo.txt')
    w.sources.grant(w.claude['id'], w.source, 'markdown', enabled=False)    # 没有同步
    assert Service(w.data).call(token, 'bus_search', {'include_body': True})['count'] == 0
    with pytest.raises(Unavailable):
        Service(w.data).call(token, 'bus_get_item', {'identifier': todo})
    rest = TestClient(create_app(w.data, 'test-local-secret'), base_url='http://127.0.0.1:8798')
    headers = {'Authorization': 'Bearer ' + token}
    assert rest.post('/agent/bus_search', json={'include_body': True},
                     headers=headers).json()['count'] == 0
    assert rest.post('/agent/bus_get_item', json={'identifier': todo},
                     headers=headers).status_code >= 400
    key = w.tmp / 'claude.key'
    key.write_text(token, encoding='utf-8')
    search, get = mcp_calls(w.data, key, [('bus_search', {'include_body': True}),
                                          ('bus_get_item', {'identifier': todo})])
    assert search[1]['count'] == 0 and get[0] is True and '图书馆' not in get[2]
