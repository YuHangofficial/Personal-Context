"""PAC-G01 · 默认拒绝：没有明确授权，就没有读取与写入权限。

不变量（均由后端强制，MCP / Agent REST / 进程内服务共用同一套检查）：

1. 缺失 client_policy ⇒ 拒绝；迁移与每次打开都会补上显式拒绝行，从不猜测旧授权。
2. 没有明确说出读取类别 ⇒ 不授予任何类别，更不会是「全部」。
3. 没有明确要求写入 ⇒ 只读。
4. 所有可被生产代码调用的连接创建入口，在没有授权证据时都不会隐式放行。
5. 已有的显式授权既不被放宽，也不被收窄；已有的显式拒绝不被恢复。
6. 迁移事务化、幂等、失败可回滚，升级前留有可恢复的快照，并有可理解的修复路径。

合成数据，全部使用 pytest 临时目录。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import pac.store as legacy_store
from pac.profile import Store
from pac.protocol import sample_document
from pac.service import Service
from pac.store import PROFILE_KEYS, Denied
from pac.web import create_app
from tests.g01_support import mcp_calls

ALL = sorted(PROFILE_KEYS)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def owner_fact(store, key, content, number):
    result = store.save(None, 'profile', [{'fact_key': key, 'content': content, 'evidence': 'e'}],
                        f'g01-fact-{number}')
    assert result['status'] == 'saved', result
    return result['items'][0]


def policy_row(store, client_id):
    with store.db() as db:
        row = db.execute('SELECT can_write,categories FROM client_policy WHERE client=?',
                         (client_id,)).fetchone()
    return None if row is None else {'can_write': row['can_write'],
                                     'categories': json.loads(row['categories'])}


def drop_policy(store, client_id):
    """A profile client whose policy row is gone: legacy upgrade, crash, old backup."""
    with sqlite3.connect(store.path) as db:
        db.execute('DELETE FROM client_policy WHERE client=?', (client_id,))


def audit_operations(store):
    return [entry['operation'] for entry in store.config_audit()]


# ── 连接创建入口：没有授权证据就没有授权 ────────────────────────────────────

@pytest.mark.parametrize('kwargs', [
    {},                                                      # 什么都没说
    {'can_write': True},                                     # 要写入，却没说读哪些
    {'categories': None, 'can_write': False},
    {'categories': []},
    {'categories': ['profile.not_a_category']},
    {'categories': 'profile.goals'},                         # 裸字符串不是类别列表
    {'categories': ['profile.goals'], 'can_write': 'yes'},   # 写入必须是真正的是/否
    {'categories': ['profile.goals'], 'can_write': 1},
])
def test_connect_user_refuses_to_guess_what_to_authorize(store, kwargs):
    with pytest.raises(ValueError):
        store.connect_user('codex', **kwargs)
    assert store.clients() == []                             # 被拒绝的连接不留下任何东西
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM client_policy').fetchone()[0] == 0


def test_a_connection_is_read_only_unless_write_access_is_asked_for(store):
    owner_fact(store, 'profile.goals', '读研', 1)
    reader = store.connect_user('codex', categories=['profile.goals'])
    caps = store.capabilities(reader['token'])
    assert caps['can_write'] is False and caps['categories'] == ['profile.goals']
    assert [i['content'] for i in store.profile(reader['token'])['items']] == ['读研']
    with pytest.raises(Denied):
        store.save(reader['token'], 'profile',
                   [{'fact_key': 'profile.goals', 'content': 'x', 'evidence': 'e'}], 'w1')
    writer = store.connect_user('claude-code', can_write=True, categories=['profile.goals'])
    assert store.capabilities(writer['token'])['can_write'] is True


def test_the_legacy_connect_path_grants_nothing_by_itself(store, tmp_path):
    owner_fact(store, 'profile.goals', '读研', 2)
    legacy = store.connect('codex', profile=True)            # 旧入口：只有「可触及画像」的旧标记
    assert policy_row(store, legacy['id']) == {'can_write': 0, 'categories': []}
    assert store.profile(legacy['token'])['items'] == []
    assert store.capabilities(legacy['token'])['categories'] == []
    folder = tmp_path / 'project'
    folder.mkdir()
    project = store.create_project('P', str(folder))
    scoped = store.connect('claude-code', project, False)    # 仅项目的旧连接
    assert policy_row(store, scoped['id']) is None
    with pytest.raises(Denied):
        store.profile(scoped['token'])                       # 没有画像权限，也没有策略行
    assert 'client:policy' in audit_operations(store)


# ── REST 连接入口：缺少授权证据直接拒绝，也不会默认放开写入 ──────────────────

def web(tmp_path):
    client = TestClient(create_app(tmp_path, 'test-local-secret', test_mode=True),
                        base_url='http://127.0.0.1:8798')
    headers = {'Origin': 'http://127.0.0.1:8798'}
    login = client.post('/api/login', json={'secret': 'test-local-secret'}, headers=headers)
    headers['X-CSRF-Token'] = login.json()['csrf']
    return client, headers


@pytest.mark.parametrize('payload', [
    {'client': 'codex'},                                              # 没有 categories
    {'client': 'codex', 'categories': []},
    {'client': 'codex', 'categories': ['profile.not_a_category']},
    {'client': 'codex', 'categories': ['profile.goals'], 'can_write': 'true'},
])
def test_connect_preview_requires_the_owners_explicit_choice(tmp_path, payload):
    client, headers = web(tmp_path)
    assert client.post('/api/action/connect-preview', json=payload, headers=headers).status_code == 400
    assert client.get('/api/state').json()['clients'] == []           # 什么都没有被创建
    stale = client.post('/api/action/connect-apply', json={'preview_id': 'forged'}, headers=headers)
    assert stale.status_code == 400


def test_a_user_connection_without_a_write_choice_is_read_only(tmp_path):
    client, headers = web(tmp_path)
    preview = client.post('/api/action/connect-preview', headers=headers,
                          json={'client': 'codex', 'categories': ['profile.goals']}).json()
    applied = client.post('/api/action/connect-apply', json={'preview_id': preview['preview_id']},
                          headers=headers)
    assert applied.status_code == 200
    store = Store(tmp_path)
    assert policy_row(store, preview['client_id']) == {'can_write': 0, 'categories': ['profile.goals']}


def test_a_project_connection_with_profile_access_needs_categories_too(tmp_path):
    client, headers = web(tmp_path)
    folder = tmp_path / 'work'
    folder.mkdir()
    project = client.post('/api/action/project', json={'name': 'A', 'path': str(folder)},
                          headers=headers).json()['id']
    base = {'client': 'claude-code', 'project': project, 'path': str(folder)}
    refused = client.post('/api/action/connect-preview', headers=headers,
                          json=base | {'profile': True})
    assert refused.status_code == 400                                  # 要画像权限就必须说清类别
    plain = client.post('/api/action/connect-preview', headers=headers, json=base)
    assert plain.status_code == 200                                    # 仅项目的连接不需要画像授权
    applied = client.post('/api/action/connect-apply', headers=headers,
                          json={'preview_id': plain.json()['preview_id']})
    assert applied.status_code == 200
    store = Store(tmp_path)
    assert policy_row(store, plain.json()['client_id']) is None        # 没有画像权限，也没有策略行
    token = (tmp_path / 'credentials' / (plain.json()['client_id'] + '.key')).read_text(encoding='utf-8')
    with pytest.raises(Denied):
        store.profile(token)


def test_a_policy_update_never_turns_write_access_on_by_omission(tmp_path):
    client, headers = web(tmp_path)
    store = Store(tmp_path)
    granted = store.connect_user('codex', can_write=True, categories=['profile.goals'])
    read_only = store.connect_user('claude-code', categories=['profile.goals'])
    def update(target, **extra):
        return client.post('/api/action/client-policy-update', headers=headers,
                           json={'client': target, 'categories': ['profile.goals', 'profile.skills']} | extra)
    assert update(granted['id']).status_code == 200                    # 省略 can_write
    assert update(read_only['id']).status_code == 200
    assert policy_row(store, granted['id'])['can_write'] == 1          # 已有的显式授权不被破坏……
    assert policy_row(store, read_only['id'])['can_write'] == 0        # ……省略也不会升级成可写
    assert update(granted['id'], can_write='yes').status_code == 400   # 非布尔值被拒绝
    drop_policy(store, granted['id'])                                  # 没有策略行的旧连接
    assert update(granted['id']).status_code == 200
    assert policy_row(store, granted['id'])['can_write'] == 0          # 从未被允许写入，仍然只读
    assert audit_operations(store).count('client:policy-update') == 3


# ── 缺失策略行 ⇒ 拒绝：进程内、Service、REST、真实 MCP 同一结果 ─────────────

def seeded_client(store):
    goals = owner_fact(store, 'profile.goals', '读研', 10)
    owner_fact(store, 'profile.background', '本科生', 11)
    client = store.connect_user('codex', can_write=True, categories=ALL)
    assert len(store.profile(client['token'])['items']) == 2
    return client, goals


def test_a_missing_policy_row_denies_every_read_and_write_path(store):
    client, goals = seeded_client(store)
    drop_policy(store, client['id'])               # 不重新打开 Store：这里只剩 _policy 的兜底
    token = client['token']
    caps = store.capabilities(token)
    assert caps['categories'] == [] and caps['can_write'] is False
    assert store.profile(token)['items'] == []
    assert store.profile(token, history=True)['items'] == []
    assert store.memory(token, 'profile')['items'] == []
    assert store.preview(client['id'])['items'] == []
    entry = [{'fact_key': 'profile.goals', 'content': 'x', 'evidence': 'e'}]
    for attempt in (lambda: store.save(token, 'profile', entry, 'k1'),
                    lambda: store.request_removal(token, goals['id'], '过时了', goals['version'], 'k2'),
                    lambda: store.submit_memory_reports(token, sample_document(), 'k3')):
        with pytest.raises(Denied):
            attempt()
    assert store.pending() == []                   # 被拒绝的写入没有留下待审批提议
    from pac.decision import DecisionService       # 决策包是另一条把画像交给 AI 的通道
    decisions = DecisionService(store)
    question = decisions.create('我下个月该学什么？')['id']
    with pytest.raises(Denied):
        decisions.preview(question, [{'id': goals['id'], 'version': goals['version']}],
                          'agent', client['id'])


def test_mcp_rest_and_the_service_share_one_deny_for_a_missing_policy(store, tmp_path):
    client, _ = seeded_client(store)
    token = client['token']
    service = Service(store.root)
    rest = TestClient(create_app(store.root, 'test-local-secret'), base_url='http://127.0.0.1:8798')
    headers = {'Authorization': 'Bearer ' + token}
    drop_policy(store, client['id'])               # 两个入口都已构造完毕之后才丢失策略行
    write = {'entries': [{'fact_key': 'profile.goals', 'content': 'x', 'evidence': 'e'}],
             'idempotency_key': 'p1'}

    caps = service.call(token, 'context_get_capabilities')
    assert caps['categories'] == [] and caps['can_write'] is False
    assert service.call(token, 'context_get_profile')['items'] == []
    with pytest.raises(Denied):
        service.call(token, 'context_record_observations', write)
    with pytest.raises(Denied):
        service.call(token, 'context_submit_memory_reports',
                     {'report': sample_document(), 'idempotency_key': 'p2'})
    assert service.call(token, 'bus_search')['count'] == 0           # 没有任何来源授权

    assert rest.post('/agent/context_get_profile', json={}, headers=headers).json()['items'] == []
    denied = rest.post('/agent/context_record_observations', json=write | {'idempotency_key': 'p3'},
                       headers=headers)
    assert denied.status_code == 403 and denied.json()['code'] == 'FORBIDDEN'
    assert rest.post('/agent/context_get_capabilities', json={}, headers=headers).json()['categories'] == []

    key = tmp_path / 'codex.key'
    key.write_text(token, encoding='utf-8')
    capabilities, profile, record, search = mcp_calls(store.root, key, [
        ('context_get_capabilities', {}), ('context_get_profile', {}),
        ('context_record_observations', write | {'idempotency_key': 'p4'}), ('bus_search', {})])
    assert capabilities[1]['categories'] == [] and capabilities[1]['can_write'] is False
    assert profile[0] is False and profile[1]['items'] == []
    assert '读研' not in profile[2] and '本科生' not in profile[2]
    assert record[0] is True                                         # 真实 MCP 的写入被拒绝
    assert search[1]['count'] == 0
    assert store.pending() == []


def test_reopening_never_widens_narrows_or_restores_an_explicit_policy(store):
    narrow = store.connect_user('codex', categories=['profile.goals'])
    shrunk = store.connect_user('claude-code', can_write=True, categories=ALL)
    store.update_client_policy(shrunk['id'], False, ['profile.goals'])
    goals = owner_fact(store, 'profile.goals', '读研', 20)
    owner_fact(store, 'profile.background', '本科生', 21)
    store.set_entry_deny(shrunk['id'], goals['id'])                  # 显式的单条拒绝
    before = {c['id']: policy_row(store, c['id']) for c in (narrow, shrunk)}
    for _ in range(3):
        store = Store(store.root)                                    # 重新打开 = 重新跑迁移与回填
    assert {cid: policy_row(store, cid) for cid in before} == before
    assert [i['content'] for i in store.profile(narrow['token'])['items']] == ['读研']
    assert store.profile(shrunk['token'])['items'] == []             # 单条拒绝仍然有效
    assert 'policy:backfilled-deny' not in audit_operations(store)   # 已有显式策略的客户端未被触碰


# ── 迁移：事务化、幂等、失败可回滚、升级前有快照 ────────────────────────────

def legacy_database(root):
    """A schema-3 database whose two profile clients never had a policy row."""
    old = Store(root)
    first = old.connect_user('codex', can_write=True, categories=ALL)
    second = old.connect_user('claude-code', can_write=True, categories=ALL)
    owner_fact(old, 'profile.goals', '读研', 30)
    with sqlite3.connect(old.path) as db:
        db.execute('DELETE FROM schema_version WHERE version>=4')
        db.execute('DELETE FROM client_policy')
        db.execute('DELETE FROM config_audit')
    return first, second


def counts(root):
    with sqlite3.connect(root / 'memory.sqlite3') as db:
        return {
            'schema': db.execute('SELECT max(version) FROM schema_version').fetchone()[0],
            'policies': db.execute('SELECT count(*) FROM client_policy').fetchone()[0],
            'audits': db.execute("SELECT count(*) FROM config_audit "
                                 "WHERE operation='policy:backfilled-deny'").fetchone()[0]}


def test_the_default_deny_migration_is_idempotent(tmp_path):
    root = tmp_path / 'data'
    first, second = legacy_database(root)
    assert counts(root) == {'schema': 3, 'policies': 0, 'audits': 0}
    for _ in range(3):
        Store(root)
    assert counts(root) == {'schema': 4, 'policies': 2, 'audits': 2}   # 多次打开不重复写
    reopened = Store(root)
    for client in (first, second):
        assert policy_row(reopened, client['id']) == {'can_write': 0, 'categories': []}
        assert reopened.profile(client['token'])['items'] == []        # 绝不猜测旧授权


def test_a_failed_migration_changes_nothing_and_can_be_retried(tmp_path, monkeypatch):
    root = tmp_path / 'data'
    legacy_database(root)
    real_now, calls = legacy_store.now, {'n': 0}

    def flaky_now():
        calls['n'] += 1
        if calls['n'] == 2:                          # 回填第二个客户端时崩溃
            raise RuntimeError('simulated crash during the migration')
        return real_now()
    monkeypatch.setattr(legacy_store, 'now', flaky_now)
    with pytest.raises(RuntimeError, match='simulated crash'):
        Store(root)
    monkeypatch.undo()
    assert counts(root) == {'schema': 3, 'policies': 0, 'audits': 0}   # 第一条回填也一并回滚
    Store(root)                                                        # 原因排除后重试成功
    assert counts(root) == {'schema': 4, 'policies': 2, 'audits': 2}


def test_an_upgrade_keeps_a_snapshot_that_can_be_restored(tmp_path):
    root = tmp_path / 'data'
    legacy_database(root)
    Store(root)
    snapshots = sorted(root.glob('memory.sqlite3.pre-schema-4-*.bak'))
    assert len(snapshots) == 1
    with sqlite3.connect(snapshots[0]) as db:                          # 升级之前的完整状态
        assert db.execute('SELECT max(version) FROM schema_version').fetchone()[0] == 3
        assert db.execute('SELECT count(*) FROM clients').fetchone()[0] == 2
        assert db.execute('SELECT count(*) FROM client_policy').fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM memory WHERE content='读研'").fetchone()[0] == 1
    restored = tmp_path / 'restored'                                   # 回滚 = 把快照放回去
    restored.mkdir()
    shutil.copy(snapshots[0], restored / 'memory.sqlite3')
    assert counts(restored)['schema'] == 3
    Store(restored)                                                    # 再升级得到同样的结果
    assert counts(restored) == {'schema': 4, 'policies': 2, 'audits': 2}


def test_no_snapshot_is_made_for_a_new_or_current_database(tmp_path):
    root = tmp_path / 'data'
    Store(root)
    Store(root)
    assert list(root.glob('*.bak')) == []


def test_an_upgrade_is_refused_when_the_snapshot_cannot_be_made(tmp_path, monkeypatch):
    root = tmp_path / 'data'
    legacy_database(root)

    class FixedClock:
        @staticmethod
        def now(tz=None):
            return datetime(2026, 10, 18, 9, 30, 0, 123456, tzinfo=timezone.utc)
    monkeypatch.setattr(legacy_store, 'datetime', FixedClock)
    (root / 'memory.sqlite3.pre-schema-4-20261018T093000123456Z.bak').mkdir()   # 占住快照文件名
    with pytest.raises(RuntimeError, match='升级前无法备份数据库'):
        Store(root)
    monkeypatch.undo()
    assert counts(root) == {'schema': 3, 'policies': 0, 'audits': 0}   # 没有备份就不升级，库原样不动


# ── 可理解的修复路径：所有者按客户端逐个恢复，没有「一键全放开」 ─────────────

def test_the_repair_command_restores_one_client_and_explains_itself(tmp_path, capsys):
    from scripts.repair_client_policy import main
    root = tmp_path / 'data'
    first, second = legacy_database(root)
    Store(root)                                                       # 迁移：两个都是显式拒绝
    assert main([first['id'], '--data-dir', str(root), '--grant-categories', 'profile.goals']) == 0
    said = capsys.readouterr().out
    assert first['id'] in said and 'profile.goals' in said and 'policy:repaired' in said
    store = Store(root)
    assert policy_row(store, first['id']) == {'can_write': 0, 'categories': ['profile.goals']}
    assert [i['content'] for i in store.profile(first['token'])['items']] == ['读研']
    assert policy_row(store, second['id']) == {'can_write': 0, 'categories': []}   # 另一个仍然拒绝
    assert store.profile(second['token'])['items'] == []
    repaired = [e for e in store.config_audit() if e['operation'] == 'policy:repaired']
    assert len(repaired) == 1 and repaired[0]['target'] == first['id']
    assert main([first['id'], '--data-dir', str(root), '--deny']) == 0     # 也可以明确拒绝
    assert policy_row(Store(root), first['id']) == {'can_write': 0, 'categories': []}


def test_the_repair_command_refuses_bad_input_and_has_no_bulk_mode(tmp_path):
    from scripts.repair_client_policy import main, repair
    root = tmp_path / 'data'
    first, _ = legacy_database(root)
    Store(root)
    with pytest.raises(ValueError, match='找不到'):
        repair(root, 'no-such-client', False, ['profile.goals'])
    with pytest.raises(ValueError):
        repair(root, first['id'], False, ['profile.not_a_category'])
    with pytest.raises(ValueError):
        repair(root, first['id'], True, [])                   # 要写入就必须说清读取类别
    assert policy_row(Store(root), first['id']) == {'can_write': 0, 'categories': []}
    with pytest.raises(SystemExit):                           # 必须点名一个客户端
        main(['--data-dir', str(root), '--grant-full'])


# ── 结构性守卫：隐式授权入口的处理结果在代码层面被固定下来 ────────────────────

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def production_files():
    for base in ('pac', 'scripts', 'tools'):
        yield from sorted((ROOT / base).rglob('*.py'))
    yield ROOT / 'main.py'


def relative(path):
    return path.relative_to(ROOT).as_posix()


def test_only_known_code_writes_clients_and_policies_and_legacy_writers_only_deny():
    """新增任何写 clients / client_policy 的代码都会让这里失败，迫使人工复核。"""
    client_rows, policy_rows = {}, {}
    for path in production_files():
        text = path.read_text(encoding='utf-8')
        found = len(re.findall(r'INSERT INTO clients\b', text))
        writes = len(re.findall(r'(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE)\s+client_policy\b', text))
        if found:
            client_rows[relative(path)] = found
        if writes:
            policy_rows[relative(path)] = writes
    assert client_rows == {'pac/store.py': 1, 'pac/profile.py': 1}
    assert policy_rows == {'pac/store.py': 2, 'pac/profile.py': 2, 'scripts/repair_client_policy.py': 1}
    # 旧层（pac/store.py）的两处写入——升级回填与旧版 connect——只能写「无写入、无类别」。
    legacy = (ROOT / 'pac/store.py').read_text(encoding='utf-8')
    inserts = re.findall(r"INSERT INTO client_policy VALUES\(\?,\?,\?\)',\s*\(\s*[\w\[\]']+,\s*0,\s*'\[\]'\s*\)", legacy)
    assert len(inserts) == 2


def test_every_connection_creator_in_production_code_states_its_authorization():
    seen = {}
    for path in production_files():
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            receiver = ast.unparse(node.func.value)
            if node.func.attr == 'connect_user':
                keys = {k.arg for k in node.keywords if k.arg}
                assert ('can_write' in keys or len(node.args) >= 2) and (
                    'categories' in keys or len(node.args) >= 3), \
                    f'{relative(path)}:{node.lineno} 创建连接时没有明确写出读取类别与写入权限'
                seen[(relative(path), 'connect_user')] = seen.get((relative(path), 'connect_user'), 0) + 1
            elif node.func.attr == 'connect' and receiver in ('store', 'self.store'):
                profile = node.args[2] if len(node.args) >= 3 else next(
                    (k.value for k in node.keywords if k.arg == 'profile'), None)
                assert not (isinstance(profile, ast.Constant) and profile.value is True), \
                    f'{relative(path)}:{node.lineno} 旧版 connect 不应再以 profile=True 创建连接'
                seen[(relative(path), 'connect')] = seen.get((relative(path), 'connect'), 0) + 1
    assert seen == {('pac/web.py', 'connect_user'): 2, ('pac/web.py', 'connect'): 1,
                    ('scripts/verify_ui_screens.py', 'connect_user'): 1,
                    ('tools/real_client.py', 'connect_user'): 1}


# ── 只读预检：升级之前先看有哪些连接会被拒绝，且不改动任何东西 ───────────────

def test_the_audit_is_read_only_and_names_the_clients_the_upgrade_would_deny(tmp_path, capsys):
    from scripts.audit_client_policy import audit, main
    root = tmp_path / 'data'
    first, second = legacy_database(root)
    database = root / 'memory.sqlite3'
    before = database.read_bytes()
    report = audit(root)
    assert report['schema'] == 3 and report['profile_clients'] == 2
    assert {row['id'] for row in report['without_policy']} == {first['id'], second['id']}
    assert main(['--data-dir', str(root)]) == 0
    said = capsys.readouterr().out
    assert first['id'] in said and second['id'] in said and '没有迁移' in said
    assert database.read_bytes() == before            # 主数据库文件一个字节都没变
    assert list(root.glob('*.bak')) == []             # 没有留下快照
    assert counts(root)['schema'] == 3                # 没有迁移


def test_the_audit_handles_a_database_that_predates_policies_and_a_missing_one(tmp_path, capsys):
    from scripts.audit_client_policy import audit, main
    root = tmp_path / 'data'
    first, _ = legacy_database(root)
    with sqlite3.connect(root / 'memory.sqlite3') as db:
        db.execute('DROP TABLE client_policy')        # 比策略表更早的库
    assert len(audit(root)['without_policy']) == 2
    assert main(['--data-dir', str(tmp_path / 'nowhere')]) == 2
    assert '不存在' in capsys.readouterr().out
    Store(root)                                       # 升级后没有任何连接缺策略
    assert audit(root)['without_policy'] == []


def test_production_code_only_uses_the_store_that_enforces_policy():
    """基类 pac.store.Store 没有类别策略；生产代码只能经由 pac.profile.Store 使用它。"""
    offenders = []
    for path in production_files():
        if relative(path).startswith('pac/bus/'):
            continue                                    # 总线自己的 Store，不是记忆库
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom) and node.module in ('store', 'pac.store'):
                if any(alias.name == 'Store' and alias.asname is None for alias in node.names):
                    offenders.append(f'{relative(path)}:{node.lineno}')
    assert offenders == []
