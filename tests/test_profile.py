import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import pytest
from fastapi.testclient import TestClient
from pac.profile import Store
from pac.store import Denied, PROFILE_KEYS
from pac.sources import Sources
from pac.service import Service
from pac.web import create_app
from pac import transfer
from tests.grants import FULL

def approve_all(store):
    """Approve every queued proposal.

    V5: an AI's write waits for the owner. These tests are about what happens once
    memories exist - inheritance, expiry, concurrency, backup - so they approve
    first rather than assuming the write was applied on its own.
    """
    while True:
        batches = store.pending()
        if not batches:
            return
        batch = batches[0]
        store.review(batch['id'], batch['current_revision'], True)


def entry(key='profile.skills',text='Learning Python',**kw):return {'fact_key':key,'content':text,'evidence':'User explicitly said so',**kw}
def test_one_user_connection_per_agent_under_concurrency(tmp_path):
    s=Store(tmp_path)
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda _: attempt_connect(s), range(2)))
    assert sorted(results)==['already_connected','connected']
    assert len([x for x in s.clients() if x['name']=='codex' and not x['revoked']])==1

def attempt_connect(store):
    try:
        store.connect_user('codex', **FULL)
        return 'connected'
    except ValueError:
        return 'already_connected'

def test_two_agents_correction_and_review_state(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL)['token'];b=s.connect_user('claude-code', **FULL)['token']
    assert s.update_status(a)['last_status']=='never_called'
    x=s.save(a,'profile',[entry()],'a');assert x['status']=='pending'
    assert s.save(a,'profile',[entry()],'a')==x
    approve_all(s)
    s.save(b,'profile',[entry('profile.occupation','Engineer')],'b')
    approve_all(s)
    assert len(s.profile(a)['items'])==2
    m=next(x for x in s.profile(a)['items'] if x['fact_key']=='profile.skills')
    s.save(None,'profile',[entry(text='Learning circuits',supersedes=m['id'],expected_version=m['version'])],'owner')
    for token in (a,b):assert 'Learning circuits' in str(s.profile(token))
    current=next(x for x in s.profile(a)['items'] if x['fact_key']=='profile.skills')
    r=s.save(a,'profile',[entry(text='Expert Python',supersedes=current['id'],expected_version=current['version'])],'change')
    assert r['status']=='pending'
    assert s.update_status(a)['last_status']=='pending'
    assert next(x for x in s.profile(b)['items'] if x['fact_key']=='profile.skills')['current_state']=='disputed'
    s.acknowledge(b);assert s.update_status(b)['last_status']=='no_changes'
    s.revoke(s.principal(b))
    with pytest.raises(Denied):s.profile(b)

def test_rules_temporary_expiry_readonly_and_delete(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL)['token']
    with pytest.raises(ValueError):s.save(a,'profile',[entry(temporary=True)],'temp')
    assert s.update_status(a)['last_status']=='failed'
    s.save(a,'profile',[entry('profile.current_needs','Exam tomorrow',expires_at=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat())],'expired')
    approve_all(s)
    assert s.profile(a)['items'][0]['current_state']=='needs_reconfirmation'
    s.delete(s.profile(a)['items'][0]['id'])
    assert s.save(a,'profile',[entry('profile.current_needs','Exam tomorrow',expires_at='2020-01-01T00:00:00+00:00')],'other')['status']=='pending'
    s.block(category='profile.skills')
    with pytest.raises(ValueError):s.save(a,'profile',[entry()],'blocked')
    b=s.connect_user('claude-code',False, categories=sorted(PROFILE_KEYS))['token']
    with pytest.raises(Denied):s.save(b,'profile',[entry('profile.occupation','Engineer')],'readonly')

def test_source_inheritance_and_revocation(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL);b=s.connect_user('claude-code', **FULL);src=Sources(s)
    imported=src.import_content('Synthetic import','I work in hardware')['source']
    src.grant(a['id'],imported,'content')
    rows=s.bus.search(a['id'],include_body=False)['results'];assert len(rows)==1
    r=rows[0]
    assert not s.bus.search(b['id'])['results']
    result=s.save(a['token'],'profile',[entry('profile.occupation','Hardware engineer',basis='application',references=[{'id':r['id'],'version':r['version']}])],'source')
    assert result['status']=='pending'
    p=s.pending()[0];s.review(p['id'],p['current_revision'],True)
    assert 'Hardware engineer' in str(s.profile(a['token']))
    assert not s.profile(b['token'])['items']
    rev=s.profile(b['token'])['revision']
    src.grant(a['id'],imported,'content',False)
    assert not s.profile(a['token'])['items']
    assert s.profile(b['token'])['revision']==rev

def test_concurrency_keeps_complementary_information(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL)['token'];b=s.connect_user('claude-code', **FULL)['token']
    with ThreadPoolExecutor(2) as pool:
        jobs=[pool.submit(s.save,t,'profile',[entry(k,v)],v) for t,k,v in [(a,'profile.skills','Python'),(b,'profile.occupation','Student')]]
        assert all(j.result()['status']=='pending' for j in jobs)
    approve_all(s)
    assert len(s.profile(a)['items'])==2

def test_rest_auth_and_same_contract(tmp_path):
    s=Store(tmp_path);token=s.connect_user('codex', **FULL)['token'];c=TestClient(create_app(tmp_path,'owner'),base_url='http://127.0.0.1:8798')
    assert c.post('/agent/context_get_profile',json={}).status_code==401
    h={'Authorization':'Bearer '+token}
    assert c.post('/agent/context_get_profile',json={},headers=h).status_code==200
    assert c.post('/agent/delete',json={},headers=h).status_code==400
    assert c.post('/api/action/delete',json={'id':'x'},headers=h).status_code==403
    assert c.post('/agent/context_get_profile',json={},headers=h|{'Origin':'https://evil.example'}).status_code==403
    data={'entries':[entry()],'idempotency_key':'rest'}
    assert c.post('/agent/context_record_observations',json=data,headers=h).json()['status']=='pending'
    approve_all(s)                      # V5: the owner approves before it is readable
    assert Service(tmp_path).call(token,'context_get_profile')['items'][0]['content']=='Learning Python'

def test_backup_restore_and_selected_migration(tmp_path):
    s=Store(tmp_path/'original');a=s.connect_user('codex', **FULL);s.save(a['token'],'profile',[entry()],'first')
    approve_all(s)                      # V5: an AI write waits for the owner
    imported=Sources(s).import_content('Import','Some text')['source']
    Sources(s).grant(a['id'],imported,'content')
    s.block(keyword='never remember')
    path=tmp_path/'backup.zip';transfer.backup(s,path)
    transfer.restore(path,tmp_path/'restored')
    restored=Store(tmp_path/'restored')
    assert restored.profile(None)['items'][0]['id']==s.profile(None)['items'][0]['id']
    assert restored.rules()==s.rules()
    with pytest.raises(Denied):restored.profile(a['token'])
    target=Store(tmp_path/'target');transfer.migrate_sources(target,s.bus.root,[imported])
    with target.bus.db() as db:
        assert db.execute('SELECT count(*) FROM items').fetchone()[0]==1
        assert db.execute('SELECT client FROM grants').fetchone()[0]==a['id']
    with pytest.raises(ValueError):transfer.restore(path,tmp_path/'restored')

def test_pending_blocked_review_and_deleted_retry(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL)['token']
    r=s.save(a,'profile',[entry(inferred=True)],'pending')
    s.block(category='profile.skills')
    with pytest.raises(ValueError):s.review(r['batch_id'],0,True)
    s.save(a,'profile',[entry('profile.interests','Music')],'saved')
    # Approve only this batch: the skills one above is blocked and must stay refused.
    batch=next(b for b in s.pending() if b['entries'][0].get('fact_key')=='profile.interests')
    s.review(batch['id'],batch['current_revision'],True)
    s.delete(s.profile(a)['items'][0]['id'])
    # The retry must not resurrect it, and the batch is flagged as holding a
    # deleted item so the caller can tell what happened.
    assert s.save(a,'profile',[entry('profile.interests','Music')],'saved')['status']=='contains_deleted_items'
    assert not s.profile(a)['items']

def test_needs_retry_and_category_no_free_text_leak(tmp_path):
    s=Store(tmp_path);a=s.connect_user('codex', **FULL)['token'];b=s.connect_user('claude-code',categories=['profile.preferred_name'], can_write=True)['token']
    e=entry('profile.current_needs','Prepare for exam')
    r=s.save(a,'profile',[e],'need')
    assert s.save(a,'profile',[e],'need')==r
    approve_all(s)                      # V5: the owner approves before it is readable
    assert s.profile(a)['items'][0]['expires_at']
    s.save(a,'profile',[{'content':'Private observation','evidence':'User said'}],'free')
    assert not s.profile(b)['items']
    with pytest.raises(Denied):s.save(b,'profile',[{'content':'Cannot categorize','evidence':'User said'}],'free2')

def test_user_connection_config_preserves_global_settings(tmp_path):
    from pac import connections
    home=tmp_path/'home';home.mkdir();root=tmp_path/'data';root.mkdir()
    target=home/'.claude.json';target.write_text(json.dumps({'other':'preserved','mcpServers':{'another':{'command':'example'}}}))
    p=connections.plan(root,'claude-code',None,'fake-id',True,home)
    assert p['target']==str(target)
    result=connections.apply(root,p)
    assert json.loads(target.read_text())['other']=='preserved'
    connections.restore(root,result['backup_id'])
    assert 'personal-context' not in json.loads(target.read_text())['mcpServers']

def test_restore_rejects_tampered_archive(tmp_path):
    import zipfile
    path=tmp_path/'bad.zip'
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('manifest.json',json.dumps({'format_version':2,'sha256':{'../outside':'x'}}))
        z.writestr('../outside','bad')
    with pytest.raises(ValueError):transfer.restore(path,tmp_path/'out')
    assert not (tmp_path/'out').exists()
