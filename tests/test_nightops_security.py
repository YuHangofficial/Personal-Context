"""NightOps 01 — Gate A2/A4/B4: permission boundaries, adapter parity, malformed input.

Synthetic throwaway data only. The three `client_policy` tests are Gate D
regression tests: they fail on the pre-fix tree and document the amplification
they close.

- test_a_project_profile_connection_gets_the_requested_policy  (A2-1)
- test_a_crash_between_client_and_policy_creation_leaves_nothing (A2-1)
- test_a_profile_connection_always_has_an_explicit_policy     (A2-1)
- test_lone_surrogates_are_refused_as_invalid_input_without_data_change (B4)
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from pac.profile import Store
from pac.store import PROFILE_KEYS, Denied
from pac.web import create_app
from tests.grants import FULL


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


@pytest.fixture
def app_client(tmp_path):
    app = create_app(tmp_path, 'test-local-secret')
    return TestClient(app, base_url='http://127.0.0.1:8798')


def login(client):
    headers = {'Origin': 'http://127.0.0.1:8798'}
    response = client.post('/api/login', json={'secret': 'test-local-secret'}, headers=headers)
    assert response.status_code == 200
    headers['X-CSRF-Token'] = response.json()['csrf']
    return headers


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


# --------------------------------------------------------------------------- #
# A2: the client_policy row is part of the connection, not a separate best effort
# --------------------------------------------------------------------------- #

def test_a_project_profile_connection_gets_the_requested_policy(app_client, tmp_path):
    """A2-1: REST 的 project+profile 连接必须落实请求里声明的 can_write/categories。

    Pre-fix this path called the legacy `connect()` which writes no policy row,
    and `_policy` fell back to can_write=True + every category - so an AI the
    owner restricted to one read-only category silently received the whole
    profile. The existing suite even exercises this path
    (test_web::test_connection_preview_apply_restore) without asserting the read.
    """
    h = login(app_client)
    project = app_client.post('/api/action/project', json={
        'name': 'P', 'path': str(tmp_path)}, headers=h).json()['id']
    for key, content in (('profile.goals', '读研'), ('profile.background', '本科')):
        response = app_client.post('/api/action/save', json={
            'scope': 'profile', 'idempotency_key': f'sec-{key}',
            'entries': [{'fact_key': key, 'content': content, 'evidence': 'e'}]}, headers=h)
        assert response.status_code == 200

    preview = app_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'project': project, 'path': str(tmp_path),
        'profile': True, 'can_write': False, 'categories': ['profile.goals']}, headers=h)
    assert preview.status_code == 200
    applied = app_client.post('/api/action/connect-apply', json={
        'preview_id': preview.json()['preview_id']}, headers=h)
    assert applied.status_code == 200

    token = (tmp_path / 'credentials' / (preview.json()['client_id'] + '.key')) \
        .read_text(encoding='utf-8').strip()
    reopened = Store(tmp_path)
    view = reopened.profile(token, max_chars=48000)
    assert {x['fact_key'] for x in view['items']} == {'profile.goals'}
    capabilities = reopened.capabilities(token)
    assert capabilities['can_write'] is False
    assert capabilities['categories'] == ['profile.goals']


def test_a_crash_between_client_and_policy_creation_leaves_nothing(store, monkeypatch):
    """A2-1: 连接与授权策略必须同一事务。中途崩溃 → 整个连接都不存在。

    Pre-fix `connect_user` committed the client row first and the policy in a
    second transaction; a crash in between left a policy-less profile client
    that `_policy` then treated as fully trusted.
    """
    original = Store._config_audit
    calls = {'n': 0}

    def flaky(self, *args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 2:
            raise RuntimeError('断电')
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, '_config_audit', flaky)
    with pytest.raises(RuntimeError, match='断电'):
        store.connect_user('codex', **FULL)
    assert store.clients() == []
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM client_policy').fetchone()[0] == 0


def test_a_profile_connection_always_has_an_explicit_policy(store):
    """A2-1 / G01: 任何 profile 连接（含 legacy connect）都必须携带显式策略行，
    并且这条策略不能是隐式的全量授权。

    This test used to pin the opposite: a legacy `connect(profile=True)` was
    handed a full-access policy because the old `_policy` fallback was "allow
    everything". The legacy flag carries no category or write evidence, so it
    now creates an explicit deny-all row (never policy-less, never full), and
    only the owner's audited `update_client_policy` opens anything.
    """
    owner_save(store, {'fact_key': 'profile.goals', 'content': '读研', 'evidence': 'e'}, 'legacy-1')
    connection = store.connect('codex', profile=True)
    with store.db() as db:
        row = db.execute('SELECT can_write,categories FROM client_policy WHERE client=?',
                         (connection['id'],)).fetchone()
    assert row is not None                              # explicit, never policy-less
    assert json.loads(row['categories']) == []          # no category granted
    assert row['can_write'] == 0                        # and no write
    caps = store.capabilities(connection['token'])
    assert caps['categories'] == [] and caps['can_write'] is False
    assert store.profile(connection['token'])['items'] == []
    with pytest.raises(Denied):
        store.save(connection['token'], 'profile',
                   [{'fact_key': 'profile.goals', 'content': 'x', 'evidence': 'e'}], 'legacy-2')
    assert any(e['operation'] == 'client:policy' and e['target'] == connection['id']
               for e in store.config_audit())
    # The owner's explicit, audited choice is what opens access.
    store.update_client_policy(connection['id'], False, ['profile.goals'])
    assert [i['content'] for i in store.profile(connection['token'])['items']] == ['读研']


# --------------------------------------------------------------------------- #
# A2: isolation between principals, on every read path
# --------------------------------------------------------------------------- #

def test_denied_and_withheld_content_stays_hidden_on_every_read_path(store):
    """A2: 类别授权与条目禁止在 profile/history/search/preview 四条路径一致生效。"""
    codex = store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
    claude = store.connect_user('claude-code', can_write=True, categories=['profile.goals'])
    goal = owner_save(store, {'fact_key': 'profile.goals', 'content': '读研', 'evidence': 'e'}, 'sec-1a')
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科', 'evidence': 'e'}, 'sec-1b')
    store.set_entry_deny(codex['id'], goal['id'])

    readers = (lambda: store.profile(codex['token'], max_chars=48000),
               lambda: store.profile(codex['token'], max_chars=48000, history=True),
               lambda: store.memory(codex['token'], 'profile', query='读研', max_chars=48000),
               lambda: store.memory(codex['token'], 'profile', query='', history=True, max_chars=48000))
    for reader in readers:
        assert all(x['id'] != goal['id'] for x in reader()['items'])
    preview = store.preview(codex['id'])
    assert all(x['id'] != goal['id'] for x in preview['items'])

    for reader in (lambda: store.profile(claude['token'], max_chars=48000),
                   lambda: store.profile(claude['token'], max_chars=48000, history=True)):
        assert {x['fact_key'] for x in reader()['items']} == {'profile.goals'}
    # 其他客户端与 owner 不受条目禁止影响
    assert any(x['id'] == goal['id'] for x in store.profile(claude['token'], max_chars=48000)['items'])
    assert any(x['id'] == goal['id'] for x in store.profile(None, max_chars=48000)['items'])
    assert any(x['id'] == background['id'] for x in store.profile(codex['token'], max_chars=48000)['items'])


def test_search_and_metadata_do_not_infer_withheld_content(store):
    """A2: 搜索与元信息不能推断被扣留类别的内容。"""
    claude = store.connect_user('claude-code', can_write=True, categories=['profile.goals'])
    owner_save(store, {'fact_key': 'profile.goals', 'content': '研究', 'evidence': 'e'}, 'sec-2a')
    owner_save(store, {'fact_key': 'profile.background',
                       'content': 'X秘密项目', 'evidence': 'e'}, 'sec-2b')
    for reader in (lambda: store.memory(claude['token'], 'profile', query='秘密', max_chars=48000),
                   lambda: store.memory(claude['token'], 'profile', query='', max_chars=48000)):
        result = reader()
        assert all(x.get('fact_key') == 'profile.goals' for x in result['items'])
    full = store.profile(claude['token'], max_chars=48000)
    assert '秘密' not in json.dumps(full, ensure_ascii=False)


def test_revocation_is_immediate_and_the_old_token_cannot_impersonate(store):
    """A2: 撤权立即生效；旧 token 不能冒充新连接；预览拒绝已撤销客户端。"""
    client = store.connect_user('codex', **FULL)
    owner_save(store, {'fact_key': 'profile.goals', 'content': '读研', 'evidence': 'e'}, 'sec-3')
    assert store.profile(client['token'], max_chars=48000)['items']
    store.revoke(client['id'])
    with pytest.raises(Denied):
        store.profile(client['token'])
    with pytest.raises(Denied):
        store.capabilities(client['token'])
    with pytest.raises(ValueError, match='撤销'):
        store.preview(client['id'])
    # 重连产生新凭据；旧 token 依旧无效，新 token 才有效
    fresh = store.connect_user('codex', **FULL)
    assert fresh['token'] != client['token']
    with pytest.raises(Denied):
        store.profile(client['token'])
    assert store.profile(fresh['token'], max_chars=48000)['items']


# --------------------------------------------------------------------------- #
# A4: the agent surface has no adapter path around the core
# --------------------------------------------------------------------------- #

def test_no_owner_operation_is_reachable_through_the_agent_surface(store):
    """A4: Service 白名单不含任何 owner 操作；MCP 与 REST 都经同一个 Service.call。"""
    from pac.service import ACCEPTED, Service
    owner_methods = {'pending', 'review', 'delete', 'preview', 'set_entry_deny',
                     'clear_entry_deny', 'entry_denies', 'block', 'unblock', 'rules',
                     'revoke', 'export', 'config_audit', 'access_log', 'connect',
                     'connect_user', 'feedback', 'projects', 'create_project',
                     'archive', 'associate', 'locate'}
    assert not (set(ACCEPTED) & owner_methods)
    client = store.connect_user('codex', **FULL)
    service = Service(store.root)
    for method in ('pending', 'review', 'delete', 'preview', 'block', 'revoke', 'export', 'backup'):
        with pytest.raises(ValueError, match='Unknown Agent operation'):
            service.call(client['token'], method)
    # 两个 adapter 使用同一个契约：REST 端对 owner 方法名给出干净的 400
    token = client['token']
    headers = {'Authorization': f'Bearer {token}', 'Origin': 'http://127.0.0.1:8798',
               'Content-Type': 'application/json'}
    app = create_app(store.root, 'test-local-secret')
    rest = TestClient(app, base_url='http://127.0.0.1:8798')
    response = rest.post('/agent/review', json={}, headers=headers)
    assert response.status_code == 400
    assert response.json()['code'] == 'INVALID_INPUT'


# --------------------------------------------------------------------------- #
# B4: malformed input must fail with a typed error and change nothing
# --------------------------------------------------------------------------- #

def test_malformed_extra_fields_are_refused_without_any_data_change(store):
    client = store.connect_user('codex', **FULL)

    def counts():
        with store.db() as db:
            return (db.execute('SELECT count(*) FROM batches').fetchone()[0],
                    db.execute('SELECT count(*) FROM memory').fetchone()[0],
                    db.execute('SELECT count(*) FROM profile_meta').fetchone()[0])

    baseline = counts()
    cases = [
        {'content': 'x', 'evidence': 'e', 'references': 'not-a-list'},
        {'content': 'x', 'evidence': 'e', 'references': [{}]},
        {'content': 'x', 'evidence': 'e', 'related': [{'id': 'nope', 'version': 'x'}]},
        {'content': 'x', 'evidence': 'e', 'valid_from': '2026-13-99'},
        {'content': 'x', 'evidence': 'e', 'expires_at': '2026-01-01'},
        {'content': 'x', 'evidence': 'e', 'basis': 'fiction'},
        {'content': 'x', 'evidence': 'e', 'removal': 'yes'},
        {'content': 'x', 'evidence': 'e', 'temporary': True},
        {'content': 'x', 'evidence': 'e', 'observed_at': 'not-a-time'},
    ]
    for index, entry in enumerate(cases):
        with pytest.raises(ValueError):
            store.save(client['token'], 'profile', [entry], f'sec-7-{index}')
        assert counts() == baseline, f'case {index} 改变了数据'


def test_review_argument_garbage_changes_nothing(store):
    client = store.connect_user('codex', **FULL)
    owner_save(store, {'fact_key': 'profile.goals', 'content': '原值', 'evidence': 'e'}, 'sec-8a')
    store.save(client['token'], 'profile',
               [{'fact_key': 'profile.goals', 'content': '新值', 'evidence': 'e'}], 'sec-8b')
    batch = store.pending()[0]
    for args in ((batch['id'], 'x', True), (batch['id'], 1.5, True),
                 ('nope', batch['current_revision'], True),
                 (batch['id'], batch['current_revision'], 'yes')):
        with pytest.raises(ValueError):
            store.review(*args)
    assert [b['id'] for b in store.pending()] == [batch['id']]
    active = next(x for x in store.profile(None, max_chars=48000)['items']
                  if x['fact_key'] == 'profile.goals')
    assert active['content'] == '原值'


def test_lone_surrogates_are_refused_as_invalid_input_without_data_change(store):
    """B4: 孤立代理字符在验证层被拒绝为输入错误，而不是在事务中途抛编码异常。

    Pre-fix a lone surrogate passed validation, blew up with a raw
    UnicodeEncodeError while binding parameters, and surfaced as an ugly
    codec message at the transport edge.
    """
    client = store.connect_user('codex', **FULL)
    with pytest.raises(ValueError, match='无法编码'):
        store.save(client['token'], 'profile', [{'content': 'bad\ud800x', 'evidence': 'e'}], 'sec-9')
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM batches').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM memory').fetchone()[0] == 0
