"""V5 - an AI can ask for a memory to be removed, and only the owner can agree.

Before this, an AI that noticed a memory had gone stale had no way to say so: it
could only propose a replacement value, which silently rewrites rather than
removes. The new operation is a request on the same queue as any other proposal,
so it inherits the same conflict checks, the same audit trail, and the same
inability to act on its own.
"""
from __future__ import annotations

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.store import PROFILE_KEYS, Denied

REASON = '用户说这件事已经不再做了'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我希望从事 AI Infrastructure 工作', category='profile.occupation',
                   title='工作方向')
    context.create('一条本地笔记', category='notes', title='笔记')
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    return {'root': root, 'store': store, 'context': context, 'credential': credential}


def ask_removal(world, identifier, version, key='rm1', reason=REASON):
    from pac.service import Service
    return Service(world['root']).call(
        world['credential']['token'], 'context_request_removal',
        {'identifier': identifier, 'reason': reason,
         'expected_version': version, 'idempotency_key': key})


def by_key(context, fact_key):
    return next((e for e in context.list_entries(limit=200)['items']
                 if e['fact_key'] == fact_key), None)


def test_a_removal_request_is_only_a_request(world):
    target = by_key(world['context'], 'profile.occupation')
    result = ask_removal(world, target['id'], target['version'])
    assert result['status'] == 'pending'
    assert result['requested'] == 'removal'
    assert by_key(world['context'], 'profile.occupation') is not None, \
        'the memory was removed without the owner agreeing'


def test_the_ui_payload_marks_it_as_a_removal(world):
    target = by_key(world['context'], 'profile.occupation')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    entry = batch['entries'][0]
    assert entry.get('removal') is True, 'the card cannot say what is being asked for'
    assert entry['evidence'] == REASON
    assert entry['replaces']['content'] == '我希望从事 AI Infrastructure 工作'
    assert batch['actor_name'] == 'codex'


def test_approving_removes_it_and_keeps_the_history(world):
    target = by_key(world['context'], 'profile.occupation')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    result = world['store'].review(batch['id'], batch['current_revision'], True)
    assert result.get('removed') == [target['id']]
    assert by_key(world['context'], 'profile.occupation') is None
    assert world['store'].pending() == [], 'the batch must leave the queue'
    # The event survives, so the deletion is traceable.
    with world['store'].db() as db:
        kinds = [r[0] for r in db.execute(
            "SELECT kind FROM events WHERE item_id=?", (target['id'],))]
    assert 'deleted' in kinds


def test_approving_actually_deletes_rather_than_rewriting(world):
    """The distinction the whole feature rests on.

    If a removal were handled as an ordinary write, the memory would still be in
    the library - carrying the placeholder text - and every 'is it gone?' check
    that only looks at the current listing would still pass. So this asserts on
    the stored rows too: the content must be cleared, not replaced.
    """
    target = by_key(world['context'], 'profile.occupation')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    world['store'].review(batch['id'], batch['current_revision'], True)

    assert by_key(world['context'], 'profile.occupation') is None
    with world['store'].db() as db:
        rows = [dict(r) for r in db.execute(
            'SELECT version,status,content,value FROM memory WHERE id=?', (target['id'],))]
    assert rows, 'the row should remain as a tombstone, not vanish'
    assert all(r['status'] == 'deleted' for r in rows), rows
    assert all(r['content'] is None and r['value'] is None for r in rows), \
        'a removal must clear the text, not overwrite it with a placeholder'
    assert by_key(world['context'], 'profile.occupation') is None


def test_a_removal_does_not_touch_a_neighbour(world):
    target = by_key(world['context'], 'profile.occupation')
    neighbour = next(e for e in world['context'].list_entries(limit=50)['items']
                     if e['title'] == '笔记')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    world['store'].review(batch['id'], batch['current_revision'], True)

    after = next(e for e in world['context'].list_entries(limit=50)['items']
                 if e['title'] == '笔记')
    assert (after['content'], after['version']) == (neighbour['content'],
                                                   neighbour['version']), \
        'removing one memory changed another'


def test_rejecting_leaves_it_exactly_as_it_was(world):
    target = by_key(world['context'], 'profile.occupation')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    world['store'].review(batch['id'], batch['current_revision'], False)
    after = by_key(world['context'], 'profile.occupation')
    assert after['content'] == '我希望从事 AI Infrastructure 工作'
    assert after['version'] == target['version']
    assert world['store'].pending() == []


def test_a_stale_removal_request_cannot_delete_a_newer_memory(world):
    """The owner edits while the request is queued; approving must be refused."""
    target = by_key(world['context'], 'profile.occupation')
    ask_removal(world, target['id'], target['version'])
    batch = world['store'].pending()[0]
    world['context'].update(target['id'], content='我希望做编译器', expected_version=target['version'])
    with pytest.raises(ValueError):
        world['store'].review(batch['id'], batch['current_revision'], True)
    assert by_key(world['context'], 'profile.occupation')['content'] == '我希望做编译器'


def test_a_read_only_connection_cannot_even_ask(world):
    read_only = world['store'].connect_user('claude-code', can_write=False,
                                            categories=sorted(PROFILE_KEYS))
    target = by_key(world['context'], 'profile.occupation')
    from pac.service import Service
    with pytest.raises(Denied):
        Service(world['root']).call(
            read_only['token'], 'context_request_removal',
            {'identifier': target['id'], 'reason': REASON,
             'expected_version': target['version'], 'idempotency_key': 'ro'})
    assert world['store'].pending() == []


def test_a_revoked_connection_cannot_ask(world):
    target = by_key(world['context'], 'profile.occupation')
    world['store'].revoke(world['credential']['id'])
    with pytest.raises(Denied):
        ask_removal(world, target['id'], target['version'])
    assert world['store'].pending() == []


def test_a_request_needs_a_reason(world):
    target = by_key(world['context'], 'profile.occupation')
    for reason in ('', '   '):
        with pytest.raises(ValueError, match='为什么'):
            ask_removal(world, target['id'], target['version'], key='bad', reason=reason)
    assert world['store'].pending() == []


def test_a_request_against_an_unknown_entry_is_refused(world):
    with pytest.raises(ValueError, match='条目不存在'):
        ask_removal(world, 'not-a-real-id', 1)
    assert world['store'].pending() == []


def test_an_already_deleted_memory_cannot_be_requested_again(world):
    target = by_key(world['context'], 'profile.occupation')
    world['context'].delete(target['id'])
    with pytest.raises(ValueError, match='已经被删除'):
        ask_removal(world, target['id'], target['version'])


def test_repeating_a_request_is_a_retry_not_a_second_request(world):
    target = by_key(world['context'], 'profile.occupation')
    first = ask_removal(world, target['id'], target['version'], key='same')
    second = ask_removal(world, target['id'], target['version'], key='same')
    assert first == second
    assert len(world['store'].pending()) == 1


def test_the_unknown_parameter_guard_still_applies(world):
    from pac.service import Service
    target = by_key(world['context'], 'profile.occupation')
    with pytest.raises(ValueError, match='不支持这些参数'):
        Service(world['root']).call(
            world['credential']['token'], 'context_request_removal',
            {'identifier': target['id'], 'reason': REASON, 'expected_version': 1,
             'idempotency_key': 'x', 'permanent': True})
