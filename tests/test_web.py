import pytest
from fastapi.testclient import TestClient
from pac.web import create_app
from pac.profile import Store
from pac import connections
from tests.grants import FULL


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, 'test-local-secret')
    return TestClient(app, base_url='http://127.0.0.1:8798')


def login(client):
    h = {'Origin': 'http://127.0.0.1:8798'}
    r = client.post('/api/login', json={'secret':'test-local-secret'}, headers=h)
    assert r.status_code == 200
    h['X-CSRF-Token'] = r.json()['csrf']
    assert 'HttpOnly' in r.headers['set-cookie']
    assert 'SameSite=strict' in r.headers['set-cookie']
    return h


def test_security(client, tmp_path):
    assert client.get('/api/state').status_code == 401
    assert client.get('/', headers={'Host':'evil.example'}).status_code == 403
    assert client.post('/api/login', json={'secret':'test-local-secret'}, headers={'Origin':'https://evil.example'}).status_code == 403
    assert client.post('/api/login', json={'secret':'test-local-secret'}).status_code == 403
    h = login(client)
    assert client.get('/api/state').status_code == 200
    assert client.post('/api/action/project', json={'name':'A','path':r'D:\a'}, headers={'Origin':h['Origin']}).status_code == 403
    assert client.post('/api/action/project', json={'name':'A','path':str(tmp_path)}, headers=h).status_code == 200
    assert client.get('/api/state', headers={'Origin':'null'}).status_code == 403
    assert 'frame-ancestors' in client.get('/').headers['content-security-policy']
    assert client.post('/api/logout', json={}, headers=h).status_code == 200
    assert client.get('/api/state').status_code == 401


def test_user_flow_and_stats(client, tmp_path):
    h = login(client)
    p = client.post('/api/action/project', json={'name':'A','path':str(tmp_path)}, headers=h).json()['id']
    payload = {'scope':p,'idempotency_key':'first','entries':[{'fact_key':'project.status','content':'完成','evidence':'用户确认'}]}
    r = client.post('/api/action/save', json=payload, headers=h)
    assert r.status_code == 200
    item = client.get('/api/memory', params={'scope':p}).json()['items'][0]
    assert client.post('/api/action/delete', json={'id':item['id']}, headers=h).status_code == 200
    assert client.get('/api/memory', params={'scope':p}).json()['items'] == []
    assert client.post('/api/action/feedback', json={'success':True,'corrections':0}, headers=h).status_code == 200
    export = client.get('/api/export?statistics=true').json()
    assert export['uploaded'] is False
    assert export['events'][-1]['kind'] == 'handoff_completed'


def test_body_limit(client):
    assert client.post('/api/login', content='x'*270000, headers={'Origin':'http://127.0.0.1:8798','Content-Type':'application/json'}).status_code == 413


def test_nonexistent_project_is_not_registered(client, tmp_path):
    h = login(client)
    r = client.post('/api/action/project', json={'name':'Missing','path':str(tmp_path/'does-not-exist')}, headers=h)
    assert r.status_code == 400
    assert client.get('/api/state').json()['projects'] == []


def test_connection_preview_apply_restore(client, tmp_path):
    h = login(client)
    p = client.post('/api/action/project', json={'name':'A','path':str(tmp_path)}, headers=h).json()['id']
    r = client.post('/api/action/connect-preview', json={'client':'claude-code','project':p,'path':str(tmp_path),'profile':True,'categories':['profile.background']}, headers=h)
    assert r.status_code == 200
    preview = r.json()
    assert not (tmp_path/'.mcp.json').exists()
    assert 'pcp_' not in preview['content']
    applied = client.post('/api/action/connect-apply', json={'preview_id':preview['preview_id']}, headers=h)
    assert applied.status_code == 200
    assert (tmp_path/'.mcp.json').exists()
    restored = client.post('/api/action/restore-config', json={'backup_id':applied.json()['backup_id']}, headers=h)
    assert restored.status_code == 200
    assert not (tmp_path/'.mcp.json').exists()
    assert client.post('/api/action/revoke', json={'id':preview['client_id']}, headers=h).status_code == 200
    assert client.get('/api/state').json()['clients'][0]['revoked'] == 1


def test_user_agent_preview_is_side_effect_free_and_unique(tmp_path):
    c = TestClient(create_app(tmp_path, 'test-local-secret', test_mode=True), base_url='http://127.0.0.1:8798')
    h = login(c)
    request = {'client':'codex','can_write':True,'categories':['profile.background']}
    first = c.post('/api/action/connect-preview', json=request, headers=h).json()
    second = c.post('/api/action/connect-preview', json=request, headers=h).json()
    assert first['client_id'] != second['client_id']
    assert c.get('/api/state').json()['clients'] == []
    assert c.post('/api/action/connect-apply', json={'preview_id':first['preview_id']}, headers=h).status_code == 200
    active = [x for x in c.get('/api/state').json()['clients'] if not x['revoked']]
    assert len(active) == 1 and active[0]['id'] == first['client_id']
    assert c.post('/api/action/connect-apply', json={'preview_id':second['preview_id']}, headers=h).status_code == 400
    assert c.post('/api/action/connect-preview', json=request, headers=h).status_code == 400
    assert len([x for x in c.get('/api/state').json()['clients'] if not x['revoked']]) == 1


def test_old_duplicate_keeps_configured_connection(tmp_path):
    import hashlib
    root = tmp_path/'data'
    home = root/'test-client-home'
    home.mkdir(parents=True)
    store = Store(root)
    current = store.connect_user('codex', **FULL)
    with store.db() as db:
        db.execute('INSERT INTO clients(id,name,project,profile,digest,revoked,created_at) VALUES(?,?,?,?,?,0,?)',
                   ('old-extra','codex',None,1,hashlib.sha256(b'unused').hexdigest(),'2099-01-01'))
    planned = connections.plan(root,'codex',None,current['id'],user_level=True,home=home)
    connections.apply(root,planned)
    c = TestClient(create_app(root,'test-local-secret',test_mode=True),base_url='http://127.0.0.1:8798')
    h = login(c)
    active = [x for x in c.get('/api/state').json()['clients'] if not x['revoked']]
    assert len(active) == 1 and active[0]['id'] == current['id']


def test_launch_ticket_one_use(tmp_path):
    c = TestClient(create_app(tmp_path, 'fallback', launch_ticket='one-use'), base_url='http://127.0.0.1:8798')
    body = {'ticket': 'one-use'}
    h = {'Origin':'http://127.0.0.1:8798'}
    assert c.post('/api/login', json=body, headers={'Origin':'https://evil.example'}).status_code == 403
    assert c.post('/api/login', json={'ticket':'wrong'}, headers=h).status_code == 401
    r = c.post('/api/login', json=body, headers=h)
    assert r.status_code == 200
    assert 'HttpOnly' in r.headers['set-cookie']
    assert c.post('/api/login', json=body, headers=h).status_code == 401
    assert c.get('/api/state').status_code == 200


def test_launch_ticket_expires(tmp_path, monkeypatch):
    from pac import web
    clock = [100.0]
    monkeypatch.setattr(web.time, 'monotonic', lambda: clock[0])
    c = TestClient(create_app(tmp_path, 'fallback', launch_ticket='expired'), base_url='http://127.0.0.1:8798')
    clock[0] += 121
    assert c.post('/api/login', json={'ticket':'expired'}, headers={'Origin':'http://127.0.0.1:8798'}).status_code == 401
    assert c.get('/api/state').status_code == 401
