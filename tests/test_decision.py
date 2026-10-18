"""V7 consent and storage tests use synthetic, isolated owner and Agent data."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient

from pac import transfer
from pac.context import ContextService
from pac.decision import DecisionService
from pac.profile import Store
from pac.service import Service
from pac.sources import Sources
from pac.store import Denied
from pac.web import create_app
from tests.grants import FULL


def owner_fact(store, key='profile.skills', content='Synthetic Python learner', **extra):
    result = store.save(None, 'profile', [{
        'fact_key': key, 'content': content, 'evidence': 'Synthetic user confirmation',
        **extra,
    }], 'decision-fixture-' + str(len(store.profile(None)['items'])))
    assert result['status'] == 'saved'
    return result['items'][0]


def selected(fact):
    return [{'id': fact['id'], 'version': fact['version']}]


def release(service, decision, facts, mode='manual', client_id=None):
    items = [fact for fact in facts]
    preview = service.preview(decision, items, mode, client_id)
    return service.release(decision, items, mode, preview['sha256'], client_id)


def test_candidate_provenance_history_dispute_observation_and_expiry(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    current = owner_fact(store)
    old = owner_fact(store, 'profile.occupation', 'Synthetic student')
    store.save(None, 'profile', [{
        'fact_key': 'profile.occupation', 'content': 'Synthetic graduate student',
        'evidence': 'Synthetic correction', 'supersedes': old['id'],
        'expected_version': old['version'],
    }], 'owner-correction')
    expired = owner_fact(store, 'profile.current_needs', 'Synthetic short-term deadline',
                         expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    observation = store.save(None, 'profile', [{
        'content': 'Synthetic passing thought', 'evidence': 'Synthetic note',
    }], 'owner-observation')['items'][0]
    agent = store.connect_user('codex', **FULL)
    queued = store.save(agent['token'], 'profile', [{
        'fact_key': 'profile.skills', 'content': 'Unapproved expert claim',
        'evidence': 'Synthetic AI suggestion', 'supersedes': current['id'],
        'expected_version': current['version'],
    }], 'unapproved-correction')
    assert queued['status'] == 'pending'
    decision = decisions.create('Which synthetic subject should I study?')['id']
    response = decisions.candidates(decision, 'student')
    assert response['query'] == 'student'
    entries = decisions.candidates(decision)['items']
    assert {(x['id'], x['version']): x['current_state'] for x in entries} == {
        (current['id'], 1): 'disputed',
        (old['id'], 1): 'historical',
        (old['id'], 2): 'current',
        (expired['id'], 1): 'needs_reconfirmation',
        (observation['id'], 1): 'observation',
    }
    assert all(not x['eligible'] for x in entries if x['current_state'] != 'current')
    assert all('match_reason' in x and 'reason' in x and 'trust' in x for x in entries)
    with pytest.raises(ValueError, match='争议'):
        decisions.preview(decision, selected(current), 'manual')
    assert decisions.preview(decision, [{'id': old['id'], 'version': 2}], 'manual')['items']
    with pytest.raises(ValueError):
        decisions.candidates(decision, 'x' * 201)


def test_preview_is_not_release_and_binds_exact_selection_mode_and_recipient(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    one = owner_fact(store)
    two = owner_fact(store, 'profile.goals', 'Synthetic goal')
    codex = store.connect_user('codex', **FULL)
    claude = store.connect_user('claude-code', **FULL)
    decision = decisions.create('Choose a synthetic subject')['id']
    items = [*selected(two), *selected(one)]
    preview = decisions.preview(decision, items, 'agent', codex['id'])
    packet = json.loads(preview['packet'])
    assert packet['question'] == 'Choose a synthetic subject'
    assert [row['id'] for row in packet['background']] == sorted([one['id'], two['id']])
    assert packet['delivery'] == {'mode': 'agent', 'client_id': codex['id'], 'client_name': 'codex'}
    assert packet['notice'] and packet['background'][0]['trust'] == 'user_confirmed'
    assert preview['sha256'] == hashlib.sha256(preview['packet'].encode()).hexdigest()
    assert decisions.preview(decision, list(reversed(items)), 'agent', codex['id'])['sha256'] == preview['sha256']
    assert decisions.list()['items'][0]['shares'] == []
    with pytest.raises(Denied):
        decisions.claim(codex['token'], 'not-a-share')
    with pytest.raises(ValueError, match='预览'):
        decisions.release(decision, items, 'agent', preview['sha256'], claude['id'])
    with pytest.raises(ValueError, match='预览'):
        decisions.release(decision, items, 'manual', preview['sha256'])
    with pytest.raises(ValueError, match='预览'):
        decisions.release(decision, selected(one), 'agent', preview['sha256'], codex['id'])
    issued = decisions.release(decision, list(reversed(items)), 'agent', preview['sha256'], codex['id'])
    assert issued['status'] == 'available' and 'packet' not in issued
    assert issued['share_id'] in issued['invitation']
    assert decisions.list()['items'][0]['shares'][0]['items'] == sorted(items, key=lambda x: x['id'])
    with store.db() as db:
        assert db.execute('SELECT packet FROM decision_shares WHERE id=?',
                          (issued['share_id'],)).fetchone()[0] is None
    with pytest.raises(ValueError, match='预览'):
        decisions.release(decision, items, 'agent', preview['sha256'], codex['id'])


def test_once_only_claim_identity_revocation_and_expiry(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    codex = store.connect_user('codex', **FULL)
    claude = store.connect_user('claude-code', **FULL)
    decision = decisions.create('Synthetic program choice')['id']
    issued = release(decisions, decision, selected(fact), 'agent', codex['id'])
    with pytest.raises(Denied):
        Service(tmp_path).call(claude['token'], 'decision_claim_packet', {'share_id': issued['share_id']})
    with pytest.raises(ValueError, match='参数'):
        Service(tmp_path).call(codex['token'], 'decision_claim_packet', {
            'share_id': issued['share_id'], 'decision_id': decision})
    claim = Service(tmp_path).call(codex['token'], 'decision_claim_packet',
                                   {'share_id': issued['share_id']})
    assert claim['status'] == 'delivered' and claim['sha256'] == issued['sha256']
    assert json.loads(claim['packet'])['background'][0]['content'] == 'Synthetic Python learner'
    with pytest.raises(Denied):
        decisions.claim(codex['token'], issued['share_id'])
    assert decisions.list()['items'][0]['shares'][0]['delivered_at']
    to_revoke = release(decisions, decision, selected(fact), 'agent', codex['id'])
    assert decisions.revoke(decision, to_revoke['share_id'])['status'] == 'revoked'
    with pytest.raises(Denied):
        decisions.claim(codex['token'], to_revoke['share_id'])
    to_expire = release(decisions, decision, selected(fact), 'agent', codex['id'])
    with store.db() as db:
        db.execute('UPDATE decision_shares SET expires_at=? WHERE id=?',
                   ('2000-01-01T00:00:00+00:00', to_expire['share_id']))
    with pytest.raises(Denied):
        decisions.claim(codex['token'], to_expire['share_id'])
    assert next(x for x in decisions.list()['items'][0]['shares']
                if x['id'] == to_expire['share_id'])['status'] == 'expired'
    with pytest.raises(ValueError, match='无法收回'):
        decisions.revoke(decision, issued['share_id'])
    assert next(x for x in decisions.list()['items'][0]['shares']
                if x['id'] == issued['share_id'])['status'] == 'delivered'
    store.revoke(codex['id'])
    with pytest.raises(Denied):
        decisions.claim(codex['token'], to_revoke['share_id'])


def test_profile_access_category_and_source_rechecked_on_claim(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store, 'profile.skills', 'Synthetic secret category detail')
    narrow = store.connect_user('codex', categories=['profile.goals'], can_write=True)
    decision = decisions.create('Synthetic career question')['id']
    with pytest.raises(Denied, match='类别'):
        decisions.preview(decision, selected(fact), 'agent', narrow['id'])
    with pytest.raises(ValueError, match='连接'):
        decisions.preview(decision, selected(fact), 'agent', 'unknown-client')
    with store.db() as db:
        db.execute('UPDATE clients SET profile=0 WHERE id=?', (narrow['id'],))
    with pytest.raises(Denied, match='画像'):
        decisions.preview(decision, selected(fact), 'agent', narrow['id'])
    project = store.create_project('Synthetic', str(tmp_path))
    project_client = store.connect('claude-code', project=project, profile=False)
    with pytest.raises(Denied, match='画像'):
        decisions.preview(decision, selected(fact), 'agent', project_client['id'])

    source = Sources(store)
    imported = source.import_content('Synthetic source', 'Synthetic public sample')['source']
    # Owner can cite a local source, but the recipient cannot receive the fact
    # without its independent, current read grant.
    with store.bus.db() as db:
        source_row = db.execute('SELECT id,version FROM items WHERE source=?', (imported,)).fetchone()
    fact_with_ref = owner_fact(store, 'profile.goals', 'Synthetic source-backed goal',
                               references=[{'id': source_row['id'], 'version': source_row['version']}])
    with store.db() as db:
        db.execute('UPDATE clients SET profile=1 WHERE id=?', (narrow['id'],))
    with pytest.raises(Denied, match='来源'):
        decisions.preview(decision, selected(fact_with_ref), 'agent', narrow['id'])
    source.grant(narrow['id'], imported, 'content')
    issued = release(decisions, decision, selected(fact_with_ref), 'agent', narrow['id'])
    source.grant(narrow['id'], imported, 'content', False)
    assert decisions.claim(narrow['token'], issued['share_id'])['status'] == 'invalidated'
    with pytest.raises(Denied):
        decisions.claim(narrow['token'], issued['share_id'])
    source.grant(narrow['id'], imported, 'content')
    issued = release(decisions, decision, selected(fact_with_ref), 'agent', narrow['id'])
    with store.bus.db() as db:
        db.execute('UPDATE items SET version=? WHERE id=?',
                   ('synthetic-changed', source_row['id']))
    assert decisions.claim(narrow['token'], issued['share_id'])['status'] == 'invalidated'


def test_facts_and_client_changes_invalidate_unclaimed_packets(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    agent = store.connect_user('codex', **FULL)
    decision = decisions.create('Synthetic next steps')['id']
    for mutate in ('reconfirm', 'dispute', 'expire', 'change-client-name', 'delete'):
        issued = release(decisions, decision, selected(fact), 'agent', agent['id'])
        if mutate == 'reconfirm':
            store.save(None, 'profile', [{
                'fact_key': 'profile.skills', 'content': 'Synthetic new skill',
                'evidence': 'Synthetic correction', 'supersedes': fact['id'],
                'expected_version': fact['version'],
            }], 'synthetic-reconfirmed')
            fact = {'id': fact['id'], 'version': fact['version'] + 1}
        elif mutate == 'dispute':
            store.save(agent['token'], 'profile', [{
                'fact_key': 'profile.skills', 'content': 'Unapproved claim',
                'evidence': 'Synthetic suggestion', 'supersedes': fact['id'],
                'expected_version': fact['version'],
            }], 'synthetic-dispute')
        elif mutate == 'expire':
            with store.db() as db:
                from pac.store import encode
                db.execute('UPDATE profile_meta SET metadata=? WHERE id=? AND version=?',
                           (encode({'references': [], 'expires_at': '2000-01-01T00:00:00+00:00'}),
                            fact['id'], fact['version']))
        elif mutate == 'change-client-name':
            with store.db() as db:
                db.execute('UPDATE clients SET name=? WHERE id=?',
                           ('renamed-synthetic-client', agent['id']))
        else:
            store.delete(fact['id'])
        assert decisions.claim(agent['token'], issued['share_id'])['status'] == 'invalidated'
        if mutate == 'dispute':
            batch = store.pending()[0]
            store.review(batch['id'], batch['current_revision'], False)
        elif mutate == 'expire':
            with store.db() as db:
                db.execute('UPDATE profile_meta SET metadata=? WHERE id=? AND version=?',
                           (encode({'references': [], 'expires_at': None}), fact['id'], fact['version']))
        elif mutate == 'change-client-name':
            with store.db() as db:
                db.execute('UPDATE clients SET name=? WHERE id=?', ('codex', agent['id']))


def test_source_revoke_waits_until_multi_fact_claim_finishes(tmp_path, monkeypatch):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    sources = Sources(store)
    imported = sources.import_content('Synthetic source', 'Synthetic public text')['source']
    with store.bus.db() as bus:
        source_row = bus.execute('SELECT id,version FROM items WHERE source=?', (imported,)).fetchone()
    first = owner_fact(store, 'profile.skills', 'Synthetic source-backed skill',
                       references=[{'id': source_row['id'], 'version': source_row['version']}])
    second = owner_fact(store, 'profile.goals', 'Synthetic source-backed goal',
                        references=[{'id': source_row['id'], 'version': source_row['version']}])
    agent = store.connect_user('codex', **FULL)
    sources.grant(agent['id'], imported, 'content')
    decision = decisions.create('Synthetic source authorization race')['id']
    issued = release(decisions, decision, [*selected(first), *selected(second)], 'agent', agent['id'])
    checked = Event()
    continue_claim = Event()
    revoked = Event()
    result = {}
    original = DecisionService._sources_allowed
    calls = 0

    def pause_after_first(bus, client_id, references):
        nonlocal calls
        allowed = original(bus, client_id, references)
        calls += 1
        if calls == 1:
            checked.set()
            assert continue_claim.wait(5)
        return allowed

    monkeypatch.setattr(DecisionService, '_sources_allowed', staticmethod(pause_after_first))
    def claim():
        try:
            result['claim'] = decisions.claim(agent['token'], issued['share_id'])
        except Exception as exc:
            result['claim_error'] = exc

    def revoke():
        try:
            sources.grant(agent['id'], imported, 'content', False)
        except Exception as exc:
            result['revoke_error'] = exc
        finally:
            revoked.set()

    claim_thread = Thread(target=claim)
    revoke_thread = Thread(target=revoke)
    try:
        claim_thread.start()
        assert checked.wait(5)
        revoke_thread.start()
        assert not revoked.wait(0.2), 'a source revocation interleaved with a packet claim'
    finally:
        continue_claim.set()
        claim_thread.join(8)
        revoke_thread.join(8)
    assert not claim_thread.is_alive() and not revoke_thread.is_alive()
    assert not result.get('claim_error') and not result.get('revoke_error')
    assert result['claim']['status'] == 'delivered' and revoked.is_set()
    with pytest.raises(Denied):
        decisions.claim(agent['token'], issued['share_id'])


def test_manual_delivery_records_are_not_memory_or_reclaimable(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    decision = decisions.create('Synthetic graduate track?')['id']
    preview = decisions.preview(decision, selected(fact), 'manual')
    assert len(decisions.list()['items'][0]['shares']) == 0
    delivered = decisions.release(decision, selected(fact), 'manual', preview['sha256'])
    assert delivered['status'] == 'delivered'
    assert delivered['packet'] == preview['packet']
    assert json.loads(delivered['packet'])['delivery'] == {'mode': 'manual'}
    recipient = store.connect_user('codex', **FULL)
    with pytest.raises(Denied):
        decisions.claim(recipient['token'], delivered['share_id'])
    for kind, content in [('analysis', 'Synthetic AI analysis, unverified'),
                          ('choice', 'Synthetic final selection'),
                          ('review', 'Synthetic six-month outcome')]:
        decisions.record(decision, kind, content)
    records = decisions.list()['items'][0]['records']
    assert [row['kind'] for row in records] == ['analysis', 'choice', 'review']
    assert '未经模型身份验证' in records[0]['source_label']
    assert [x['content'] for x in store.profile(None)['items']] == ['Synthetic Python learner']
    with store.db() as db:
        assert db.execute('SELECT packet FROM decision_shares WHERE id=?',
                          (delivered['share_id'],)).fetchone()[0] is None
    with pytest.raises(ValueError):
        decisions.record(decision, 'profile', 'A synthetic inference')
    with pytest.raises(ValueError, match='凭据'):
        decisions.record(decision, 'analysis', 'api_key=synthetic-secret')
    with pytest.raises(ValueError, match='凭据'):
        decisions.create('password=synthetic-secret')
    with pytest.raises(ValueError, match='无法收回'):
        decisions.revoke(decision, delivered['share_id'])
    assert decisions.list()['items'][0]['shares'][0]['status'] == 'delivered'


def test_short_previews_selection_validation_and_deletion(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    decision = decisions.create('Synthetic choice')['id']
    with pytest.raises(ValueError):
        decisions.preview(decision, [*selected(fact), *selected(fact)], 'manual')
    with pytest.raises(ValueError):
        decisions.preview(decision, [], 'manual')
    with pytest.raises(ValueError):
        decisions.preview(decision, [{'id': fact['id'], 'version': True}], 'manual')
    with pytest.raises(ValueError):
        decisions.preview(decision, selected(fact), 'manual', 'client-not-allowed')
    preview = decisions.preview(decision, selected(fact), 'manual')
    with store.db() as db:
        db.execute('UPDATE decision_previews SET expires_at=? WHERE decision_id=?',
                   ('2000-01-01T00:00:00+00:00', decision))
    with pytest.raises(ValueError, match='预览'):
        decisions.release(decision, selected(fact), 'manual', preview['sha256'])
    issued = release(decisions, decision, selected(fact))
    decisions.record(decision, 'choice', 'Synthetic choice')
    assert decisions.delete(decision)['status'] == 'deleted'
    assert decisions.list()['items'] == []
    with store.db() as db:
        for table in ('decision_shares', 'decision_share_items', 'decision_previews', 'decision_records'):
            assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    with pytest.raises(Denied):
        decisions.claim(store.connect_user('codex', **FULL)['token'], issued['share_id'])
    assert store.profile(None)['items'][0]['content'] == 'Synthetic Python learner'


def test_owner_http_and_bearer_boundaries(tmp_path):
    store = Store(tmp_path)
    fact = owner_fact(store)
    agent = store.connect_user('codex', **FULL)
    client = TestClient(create_app(tmp_path, 'synthetic-login', test_mode=True),
                        base_url='http://127.0.0.1:8798')
    assert client.get('/api/decisions').status_code == 401
    assert client.post('/api/action/decision-create', json={'question': 'Synthetic decision'},
                       headers={'Authorization': 'Bearer ' + agent['token'],
                                'Origin': 'http://127.0.0.1:8798'}).status_code == 401
    login = client.post('/api/login', json={'secret': 'synthetic-login'},
                        headers={'Origin': 'http://127.0.0.1:8798'})
    csrf = login.json()['csrf']
    headers = {'Origin': 'http://127.0.0.1:8798', 'X-CSRF-Token': csrf}
    assert client.post('/api/action/decision-create', json={'question': 'Synthetic decision'},
                       headers={'Origin': headers['Origin']}).status_code == 403
    created = client.post('/api/action/decision-create', json={'question': 'Synthetic decision'},
                          headers=headers)
    assert created.status_code == 200
    decision = created.json()['id']
    path = f'/api/decisions/{decision}/candidates'
    assert client.get(path).json()['items'][0]['id'] == fact['id']
    assert client.get(path, headers={'Origin': 'http://hostile.example'}).status_code == 403
    assert client.post('/agent/decision_claim_packet', json={'share_id': 'x'},
                       headers=headers).status_code == 401
    assert client.post('/agent/decision-create', json={'question': 'wrong'},
                       headers={'Authorization': 'Bearer ' + agent['token']}).status_code == 400
    data = {'id': decision, 'items': selected(fact), 'mode': 'agent', 'client_id': agent['id']}
    preview = client.post('/api/action/decision-preview', json=data, headers=headers)
    assert preview.status_code == 200
    issued = client.post('/api/action/decision-release', json=data | {
        'sha256': preview.json()['sha256']}, headers=headers)
    assert issued.status_code == 200 and issued.json()['status'] == 'available'
    bearer = {'Authorization': 'Bearer ' + agent['token']}
    claim = client.post('/agent/decision_claim_packet', json={
        'share_id': issued.json()['share_id']}, headers=bearer)
    assert claim.status_code == 200 and claim.json()['status'] == 'delivered'
    assert client.post('/api/action/decision-record', json={'id': decision,
        'kind': 'analysis', 'content': 'Synthetic response'}, headers=headers).status_code == 200
    assert client.get('/api/decisions').json()['items'][0]['records'][0]['kind'] == 'analysis'
    assert client.post('/api/action/decision-delete', json={'id': decision}, headers=headers).status_code == 200
    long_question = 'Synthetic choice? ' + 'x' * 300
    long_created = client.post('/api/action/decision-create', json={
        'question': long_question}, headers=headers)
    assert long_created.status_code == 200
    long_candidates = f"/api/decisions/{long_created.json()['id']}/candidates"
    assert client.get(long_candidates).json()['query'] == long_question
    assert client.get(long_candidates, params={'query': 'x' * 201}).status_code == 400


def test_existing_v6_database_and_restored_archive_require_fresh_consent(tmp_path):
    original = tmp_path / 'original'
    store = Store(original)
    ContextService(store)
    fact = owner_fact(store)
    # The pre-V7 memory database has no decision tables, but must not be rebuilt.
    with store.db() as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='decisions'").fetchone()
    decisions = DecisionService(store)
    agent = store.connect_user('codex', **FULL)
    decision = decisions.create('Synthetic archival choice')['id']
    issued = release(decisions, decision, selected(fact), 'agent', agent['id'])
    decisions.record(decision, 'choice', 'Synthetic archival answer')
    archive = tmp_path / 'synthetic-v7-backup.zip'
    transfer.backup(store, archive)
    transfer.restore(archive, tmp_path / 'restored')
    restored = Store(tmp_path / 'restored')
    restored_decisions = DecisionService(restored)
    assert restored_decisions.list()['items'][0]['records'][0]['content'] == 'Synthetic archival answer'
    assert restored.profile(None)['items'][0]['content'] == 'Synthetic Python learner'
    with pytest.raises(Denied):
        restored_decisions.claim(agent['token'], issued['share_id'])
    new_agent = restored.connect_user('codex', **FULL)
    with pytest.raises(Denied):
        restored_decisions.claim(new_agent['token'], issued['share_id'])
    assert restored_decisions.list()['items'][0]['shares'][0]['status'] == 'invalidated'
    assert release(restored_decisions, decision, selected(fact), 'agent', new_agent['id'])['status'] == 'available'


def test_decision_schema_creation_is_atomic_and_versioned(tmp_path, monkeypatch):
    store = Store(tmp_path)
    original_db = store.db

    @contextmanager
    def interrupted_db():
        with original_db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='decision_schema'").fetchone():
                db.execute('CREATE TABLE decision_schema(version INTEGER PRIMARY KEY)')
                raise RuntimeError('synthetic interrupted migration')
            yield db

    monkeypatch.setattr(store, 'db', interrupted_db)
    with pytest.raises(RuntimeError, match='interrupted migration'):
        DecisionService(store)
    monkeypatch.setattr(store, 'db', original_db)
    with original_db() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='decision_schema'").fetchone()
    DecisionService(store)
    with original_db() as db:
        assert db.execute('SELECT version FROM decision_schema').fetchall()[0][0] == 1
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='decision_shares'").fetchone()
        # Simulate an existing database written by a future schema version.
        db.execute('DROP TABLE decision_schema')
        db.execute('CREATE TABLE decision_schema(version INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO decision_schema(version) VALUES(2)')
    with pytest.raises(ValueError, match='Unsupported decision database schema'):
        DecisionService(store)


def test_legacy_stored_packet_is_invalidated_on_upgrade(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    agent = store.connect_user('codex', **FULL)
    decision = decisions.create('Synthetic legacy development share')['id']
    issued = release(decisions, decision, selected(fact), 'agent', agent['id'])
    with store.db() as db:
        db.execute('UPDATE decision_shares SET packet=? WHERE id=?',
                   ('synthetic legacy retained body', issued['share_id']))
    DecisionService(store)
    with store.db() as db:
        row = db.execute('SELECT packet,status FROM decision_shares WHERE id=?',
                         (issued['share_id'],)).fetchone()
        assert row['packet'] is None and row['status'] == 'invalidated'
    with pytest.raises(Denied):
        decisions.claim(agent['token'], issued['share_id'])


def test_two_concurrent_claims_cannot_both_deliver(tmp_path):
    store = Store(tmp_path)
    decisions = DecisionService(store)
    fact = owner_fact(store)
    agent = store.connect_user('codex', **FULL)
    decision = decisions.create('Synthetic one-use question')['id']
    issued = release(decisions, decision, selected(fact), 'agent', agent['id'])
    def attempt(_):
        try:
            return decisions.claim(agent['token'], issued['share_id'])['status']
        except Denied:
            return 'denied'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ['delivered', 'denied']
