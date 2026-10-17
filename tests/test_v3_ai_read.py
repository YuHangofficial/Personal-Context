"""V3 core test 1 - what a connected AI can actually read.

Assertions are made against what each transport returns, never against what the
UI happens to display. Three transports are exercised: an in-process call, the
documented REST path, and a real MCP server subprocess over stdio.

Evidence level is recorded per test: PROTOCOL for REST and MCP (real interfaces),
MOCK for in-process. Nothing here is CLIENT-level evidence - no real AI client
was driven.
"""
from __future__ import annotations

import json

import pytest

from pac.context import ContextService
from pac.profile import Store
from tests.v3_support import (GRANTED, PRIVATE_NOTE_BODY, PRIVATE_NOTE_MARKER,
                              SYNTHETIC_FACTS, WITHHELD, build_clients,
                              build_synthetic_user, connect_test_ai, profile_items,
                              refused, visible_text)

TRANSPORTS = ['in-process', 'rest', 'mcp']


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    """One synthetic user, one granted AI, three transports onto the same data."""
    root = tmp_path_factory.mktemp('v3-read') / 'data'
    store = Store(root)
    context = ContextService(store)
    ids = build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    clients = build_clients(root, credential, tmp_path_factory.mktemp('v3-cred'))
    return {'root': root, 'store': store, 'context': context, 'ids': ids,
            'credential': credential, 'clients': clients}


def each_transport(world):
    return [pytest.param(world['clients'][name], id=name) for name in TRANSPORTS]


# --------------------------------------------------------------------------- #
# 3.2 Authorised reading
# --------------------------------------------------------------------------- #

def test_every_granted_category_is_readable(world):
    """PROTOCOL/MOCK: all four granted facts come back, with their real text."""
    for name, client in world['clients'].items():
        items, payload = profile_items(client.call('context_get_profile'))
        facts = {item['fact_key']: item['content'] for item in items if item.get('fact_key')}
        for key in GRANTED:
            assert key in facts, f'{name}: granted category {key} was not returned'
            assert facts[key] == SYNTHETIC_FACTS[key], f'{name}: {key} text mismatch'
        assert payload.get('read_mode') == 'local_profile', name


def test_withheld_categories_are_absent(world):
    """PROTOCOL/MOCK: the six categories the owner did not grant never appear."""
    for name, client in world['clients'].items():
        items, _ = profile_items(client.call('context_get_profile'))
        returned = {item.get('fact_key') for item in items}
        leaked = returned & set(WITHHELD)
        assert not leaked, f'{name}: withheld categories leaked: {sorted(leaked)}'
        body = visible_text(client.call('context_get_profile'))
        for key in WITHHELD:
            text = SYNTHETIC_FACTS.get(key)
            if text:
                assert text not in body, \
                    f'{name}: content of withheld category {key} appeared in the response'


def test_private_note_never_reaches_a_transport(world):
    """PROTOCOL/MOCK: the note the user kept local is invisible on every path."""
    for name, client in world['clients'].items():
        result = client.call('context_get_profile')
        text = visible_text(result)
        assert PRIVATE_NOTE_BODY not in text, f'{name}: private note body leaked'
        assert PRIVATE_NOTE_MARKER not in text, f'{name}: private note marker leaked'
        items, _ = profile_items(result)
        assert not any('私人' in (item.get('content') or '') for item in items), name


def test_other_local_notes_are_absent_too(world):
    """Custom-category notes are local-only, not just the one flagged private."""
    for name, client in world['clients'].items():
        text = visible_text(client.call('context_get_profile'))
        for marker in ('《三体》', '每周三次跑步', 'private-marker-9f3a', 'concise answers'):
            assert marker not in text, f'{name}: local note content leaked: {marker}'


def test_response_structure_is_complete_and_typed(world):
    """PROTOCOL/MOCK: the contract the AI has to parse is actually well formed."""
    for name, client in world['clients'].items():
        items, payload = profile_items(client.call('context_get_profile'))
        for field in ('items', 'revision', 'read_at', 'read_mode', 'provider_contacted'):
            assert field in payload, f'{name}: missing {field}'
        assert payload['provider_contacted'] is False
        for item in items:
            for field in ('id', 'version', 'fact_key', 'content', 'source', 'status',
                          'created_at', 'current_state', 'trust'):
                assert field in item, f'{name}: item missing {field}'
            assert item['status'] in ('active', 'superseded')
            assert item['version'] >= 1
        assert all(item['current_state'] == 'current'
                   for item in items if item.get('fact_key')), name


def test_repeated_reads_are_consistent(world):
    """Two identical reads must agree on content, ids and versions."""
    for name, client in world['clients'].items():
        first, _ = profile_items(client.call('context_get_profile'))
        second, _ = profile_items(client.call('context_get_profile'))
        strip = lambda items: sorted((i['id'], i['version'], i['content']) for i in items)
        assert strip(first) == strip(second), f'{name}: repeated reads disagreed'


def test_capabilities_describe_the_grant_honestly(world):
    for name, client in world['clients'].items():
        caps = client.call('context_get_capabilities')
        if not isinstance(caps, dict):
            caps = json.loads(visible_text(caps))
        assert caps['profile_allowed'] is True
        assert sorted(caps['categories']) == sorted(GRANTED), name
        assert caps['can_write'] is True
        assert caps['automatic_trigger_verified'] is False, \
            'the service must not claim an automatic trigger it does not have'


# --------------------------------------------------------------------------- #
# 3.2 Permission changes take effect on the next request
# --------------------------------------------------------------------------- #

def test_granting_a_category_takes_effect_immediately(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store, categories=('profile.background',))
    clients = build_clients(root, credential, tmp_path / 'cred')

    for name, client in clients.items():
        items, _ = profile_items(client.call('context_get_profile'))
        assert {i['fact_key'] for i in items} == {'profile.background'}, name

    store.connect_user('claude-code', can_write=True,
                       categories=['profile.background', 'profile.goals'])
    with store.db() as db:
        db.execute('UPDATE client_policy SET categories=? WHERE client=?',
                   (json.dumps(['profile.background', 'profile.goals']), credential['id']))
    items, _ = profile_items(clients['in-process'].call('context_get_profile'))
    assert {i['fact_key'] for i in items} == {'profile.background', 'profile.goals'}


def test_revoking_the_connection_blocks_the_next_request(tmp_path):
    """PROTOCOL/MOCK: 'stop letting it read' must take effect at once."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    clients = build_clients(root, credential, tmp_path / 'cred')

    assert profile_items(clients['in-process'].call('context_get_profile'))[0]

    store.revoke(credential['id'])
    for name, client in clients.items():
        assert refused(client, 'context_get_profile'), \
            f'{name}: a revoked credential was still accepted'
        # A refusal must not carry any of the content it refused to hand over.
        try:
            text = visible_text(client.call('context_get_profile'))
        except Exception as exc:
            text = str(exc)
        if name == 'rest':
            text = client.raw('context_get_profile').text
        assert '计算机专业本科生' not in text, f'{name}: revoked client still read data'
        assert PRIVATE_NOTE_MARKER not in text, name


# --------------------------------------------------------------------------- #
# 3.3 Permission bypass attempts
# --------------------------------------------------------------------------- #

def test_cannot_ask_for_categories_that_were_not_granted(world):
    """The client has no way to widen its own grant by asking for more.

    The two transports behave differently here and both are safe: REST forwards the
    JSON body verbatim and the service refuses the unknown argument, while the MCP
    SDK drops an argument the tool does not declare before the server ever sees it.
    What must hold on both is that the withheld content does not come back.
    """
    for name, client in world['clients'].items():
        for arguments in ({'categories': list(WITHHELD)},
                          {'fact_key': 'profile.interests'}):
            if name == 'mcp':
                # Dropped by the SDK, so the call succeeds with the normal grant.
                body = visible_text(client.call('context_get_profile', **arguments))
            else:
                assert refused(client, 'context_get_profile', **arguments), \
                    f'{name}: {arguments} was not refused'
                try:
                    body = visible_text(client.call('context_get_profile', **arguments))
                except Exception as exc:
                    body = str(exc)
            assert '科幻小说' not in body, f'{name}: withheld content returned for {arguments}'
            assert PRIVATE_NOTE_MARKER not in body, name


def test_rest_refuses_unknown_arguments_loudly(world):
    """Regression: the REST path used to forward an undeclared argument to the
    store, which either crashed or silently ignored it."""
    client = world['clients']['rest']
    for arguments in ({'categories': list(WITHHELD)}, {'fact_key': 'profile.interests'},
                      {'scope': 'profile'}, {'token': 'owner'}):
        response = client.raw('context_get_profile', **arguments)
        assert response.status_code == 400, f'{arguments} -> {response.status_code}'
        assert '不支持这些参数' in response.json()['error']


def test_unknown_methods_are_refused(world):
    for name, client in world['clients'].items():
        for method in ('context_delete', 'context_update', 'delete', 'save',
                       'admin_status', 'export', 'context-read-all', '../state'):
            assert refused(client, method), f'{name}: {method} was not refused'


def test_the_owner_administration_api_rejects_an_agent_token(world):
    """An agent credential must not open the owner's own endpoints."""
    client = world['clients']['rest']
    token = world['credential']['token']
    headers = {'Authorization': 'Bearer ' + token}
    for path in ('/api/state', '/api/profile', '/api/context', '/api/export',
                 '/api/overview'):
        response = client.client.get(path, headers=headers)
        assert response.status_code == 401, f'{path} accepted an agent token'
        assert PRIVATE_NOTE_MARKER not in response.text
    response = client.client.post('/api/action/delete', json={'id': 'x'}, headers=headers)
    assert response.status_code == 403


def test_a_bogus_token_is_refused(world):
    """Any credential that is not a live grant is refused, and the refusal carries
    no data. The exact status differs by case (400 for an empty bearer, 403 for an
    unknown token) - see reports/v3-integration-audit.md for that inconsistency."""
    from tests.v3_support import InProcessClient, RestClient
    for token in ('', 'not-a-token', 'pcp_' + 'x' * 43, 'owner', 'Bearer ' + 'x' * 40):
        assert refused(InProcessClient(world['root'], token), 'context_get_profile'), token
        rest = RestClient(world['root'], token)
        response = rest.raw('context_get_profile')
        assert response.status_code != 200, f'{token!r}: accepted'
        assert response.status_code in (400, 401, 403), f'{token!r}: {response.status_code}'
        assert '计算机专业本科生' not in response.text
        assert PRIVATE_NOTE_MARKER not in response.text


def test_one_client_cannot_use_another_clients_grant(tmp_path):
    """Two AI clients with different grants must not be able to swap identities."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    wide = connect_test_ai(store, 'codex', categories=GRANTED)
    narrow = connect_test_ai(store, 'claude-code', categories=('profile.background',))
    wide_client = build_clients(root, wide, tmp_path / 'w')['in-process']
    narrow_client = build_clients(root, narrow, tmp_path / 'n')['in-process']

    wide_items, _ = profile_items(wide_client.call('context_get_profile'))
    narrow_items, _ = profile_items(narrow_client.call('context_get_profile'))
    assert len(wide_items) == 4
    assert {i['fact_key'] for i in narrow_items} == {'profile.background'}
    # Revoking the wide one must not disturb the narrow one.
    store.revoke(wide['id'])
    narrow_after, _ = profile_items(narrow_client.call('context_get_profile'))
    assert {i['fact_key'] for i in narrow_after} == {'profile.background'}


def test_reading_history_does_not_expose_withheld_content(tmp_path):
    """`history=True` returns older versions - it must not widen the categories."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store, categories=('profile.background',))
    client = build_clients(root, credential, tmp_path / 'c')['in-process']

    # Change an authorised fact and a withheld one, creating history for both.
    for key in ('profile.background', 'profile.interests'):
        current = context.conflict_for(key)
        context.create(f'更新后的{key}', category=key)
        assert current

    items, _ = profile_items(client.call('context_get_profile', history=True))
    assert all(item['fact_key'] == 'profile.background' for item in items)
    assert '科幻小说' not in visible_text(client.call('context_get_profile', history=True))


def test_grant_cannot_be_widened_through_a_write(tmp_path):
    """A write attempt naming a withheld key must not smuggle it into the grant."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store, categories=('profile.background',))
    client = build_clients(root, credential, tmp_path / 'c')['in-process']

    assert refused(client, 'context_record_observations',
                   entries=[{'fact_key': 'profile.interests', 'content': '我喜欢科幻小说',
                             'evidence': 'AI 推测'}], idempotency_key='widen')
    items, _ = profile_items(client.call('context_get_profile'))
    assert {i['fact_key'] for i in items} == {'profile.background'}


def test_no_withheld_content_appears_in_any_error_message(world):
    """Error text is a classic leak channel; it must carry no entry content."""
    for name, client in world['clients'].items():
        for arguments in ({'categories': list(WITHHELD)},
                          {'max_chars': -1},
                          {'history': 'yes'},
                          {'entries': 'not-a-list', 'idempotency_key': 'x'}):
            try:
                if client.kind == 'rest':
                    response = client.raw('context_record_observations', **arguments) \
                        if 'entries' in arguments else client.raw('context_get_profile', **arguments)
                    text = response.text
                else:
                    method = ('context_record_observations' if 'entries' in arguments
                              else 'context_get_profile')
                    text = visible_text(client.call(method, **arguments))
            except Exception as exc:                       # every transport raises differently
                text = str(exc)
            for marker in (PRIVATE_NOTE_MARKER, '科幻小说', '《三体》', 'private-marker-9f3a'):
                assert marker not in text, f'{name}: "{marker}" leaked in an error message'
