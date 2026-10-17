"""V5 core task 1 - nothing an AI proposes is written without the user's consent.

The rule under test: every agent-originated write lands in the review queue, while
the owner's own edits in the web UI keep working exactly as before. The two paths
must not be collapsed into one.

The specific hole this closes: an addition to a category that had NO current value
used to be applied immediately, because nothing about it looked like a conflict.
"""
from __future__ import annotations

import json

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.store import PROFILE_KEYS, Denied

NEW_FACT = '用户现在开始学习 Rust'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
    credential = store.connect_user('codex', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    return {'root': root, 'store': store, 'context': context, 'credential': credential}


def ask(world, entries, key='k1'):
    from pac.service import Service
    return Service(world['root']).call(world['credential']['token'],
                                       'context_record_observations',
                                       {'entries': entries, 'idempotency_key': key})


def official(context, fact_key):
    return next((e for e in context.list_entries(limit=200)['items']
                 if e['fact_key'] == fact_key), None)


# --------------------------------------------------------------------------- #
# 3.3 The empty-category case, which is the whole point
# --------------------------------------------------------------------------- #

def test_an_addition_to_an_empty_category_waits_for_approval(world):
    """The category has no current value, so nothing conflicts - and it still waits."""
    assert official(world['context'], 'profile.skills') is None, 'precondition'

    result = ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT,
                          'evidence': '用户在对话中提到刚开始看 Rust 的书'}])
    assert result['status'] == 'pending', \
        'an AI wrote into an empty category without asking'
    assert result['reason'], 'the user must be told why they are being asked'
    assert official(world['context'], 'profile.skills') is None, \
        'the proposal reached the official context before approval'


def test_the_user_sees_the_proposal_with_source_and_evidence(world):
    ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT,
                 'evidence': '用户在对话中提到刚开始看 Rust 的书'}])
    batch = world['store'].pending()[0]
    entry = batch['entries'][0]
    assert entry['content'] == NEW_FACT
    assert entry['evidence'] == '用户在对话中提到刚开始看 Rust 的书'
    assert batch['actor_name'] == 'codex'
    assert batch['entries'][0]['replaces'] is None


def test_approving_writes_it_and_rejecting_does_not(world):
    for key, accept, expected in (('yes', True, NEW_FACT),):
        ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT,
                     'evidence': 'e'}], key=key)
        batch = world['store'].pending()[0]
        world['store'].review(batch['id'], batch['current_revision'], accept)
        assert official(world['context'], 'profile.skills')['content'] == expected

    # A fresh category, rejected.
    ask(world, [{'fact_key': 'profile.interests', 'content': '用户喜欢下棋',
                 'evidence': 'e'}], key='no')
    batch = world['store'].pending()[0]
    world['store'].review(batch['id'], batch['current_revision'], False)
    assert official(world['context'], 'profile.interests') is None


def test_reconnecting_the_client_does_not_bypass_approval(world):
    """A brand-new credential for the same AI is still just an AI."""
    world['store'].revoke(world['credential']['id'])
    fresh = world['store'].connect_user('codex', can_write=True,
                                        categories=sorted(PROFILE_KEYS))
    from pac.service import Service
    result = Service(world['root']).call(
        fresh['token'], 'context_record_observations',
        {'entries': [{'fact_key': 'profile.skills', 'content': NEW_FACT, 'evidence': 'e'}],
         'idempotency_key': 'reconnected'})
    assert result['status'] == 'pending'
    assert official(world['context'], 'profile.skills') is None


# --------------------------------------------------------------------------- #
# Every kind of AI write, not just the easy one
# --------------------------------------------------------------------------- #

def test_an_ai_addition_always_waits(world):
    result = ask(world, [{'fact_key': 'profile.goals', 'content': '用户想学分布式系统',
                          'evidence': 'e'}])
    assert result['status'] == 'pending'
    assert official(world['context'], 'profile.goals') is None


def test_an_ai_modification_always_waits(world):
    current = official(world['context'], 'profile.background')
    result = ask(world, [{'fact_key': 'profile.background',
                          'content': '用户是研究生',
                          'evidence': 'e',
                          'supersedes': current['id'],
                          'expected_version': current['version']}])
    assert result['status'] == 'pending'
    assert official(world['context'], 'profile.background')['content'] == '我是一名计算机专业本科生'


def test_an_ai_observation_with_no_fact_key_waits(world):
    result = ask(world, [{'content': '用户似乎更喜欢早上工作', 'evidence': 'e'}])
    assert result['status'] == 'pending'
    assert all('早上工作' not in e['content']
               for e in world['context'].list_entries(limit=200)['items'])


def test_a_correct_but_redundant_proposal_still_waits(world):
    """Even a proposal that restates the current value exactly is not applied
    silently - the store deduplicates it, so approving is a no-op, but the user
    still decides."""
    current = official(world['context'], 'profile.background')
    result = ask(world, [{'fact_key': 'profile.background',
                          'content': current['content'], 'evidence': 'e'}])
    assert result['status'] == 'pending'


# --------------------------------------------------------------------------- #
# The owner's own path must be untouched
# --------------------------------------------------------------------------- #

def test_the_owner_creating_and_editing_never_enters_the_queue(world):
    created = world['context'].create('我住在杭州', category='notes', title='居住地')
    assert created['status'] == 'saved'
    assert world['store'].pending() == []

    entry = created['entry']
    updated = world['context'].update(entry['id'], content='我住在上海',
                                      expected_version=entry['version'])
    assert updated['status'] == 'saved'
    assert world['context'].get(entry['id'])['content'] == '我住在上海'
    assert world['store'].pending() == []


def test_the_owner_can_replace_a_fact_directly(world):
    """No queue, no confirmation - it is the user's own memory."""
    result = world['context'].create('我希望从事编译器开发', category='profile.occupation',
                                     title='工作方向')
    assert result['status'] == 'saved'
    assert official(world['context'], 'profile.occupation')['content'] == '我希望从事编译器开发'
    assert world['store'].pending() == []


def test_import_confirmations_are_not_forced_through_review(world):
    """A file the user chose and confirmed is a user action, not an AI proposal."""
    preview = world['context'].preview_import('notes.md', '# 我的笔记\n一些内容。\n')
    summary = world['context'].apply_import(
        preview['token'], [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    assert summary['saved'] == 1
    assert world['store'].pending() == [], 'an owner import must not queue for review'


def test_a_read_only_connection_is_still_refused_outright(world):
    """Approval is for connections that may write at all."""
    read_only = world['store'].connect_user('claude-code', can_write=False,
                                            categories=sorted(PROFILE_KEYS))
    from pac.service import Service
    with pytest.raises(Denied):
        Service(world['root']).call(
            read_only['token'], 'context_record_observations',
            {'entries': [{'content': 'x', 'evidence': 'e'}], 'idempotency_key': 'ro'})
    assert world['store'].pending() == []


# --------------------------------------------------------------------------- #
# The queue must not grow without bound when an AI repeats itself
# --------------------------------------------------------------------------- #

def test_repeating_the_same_proposal_does_not_pile_up_batches(world):
    """Same idempotency key is a retry, not a second proposal."""
    first = ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT,
                         'evidence': 'e'}], key='same')
    second = ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT,
                          'evidence': 'e'}], key='same')
    assert first == second
    assert len(world['store'].pending()) == 1

    # A different key with identical content is a genuinely separate question and
    # does queue - but the queue stays inspectable rather than exploding.
    for index in range(3):
        ask(world, [{'fact_key': 'profile.skills', 'content': NEW_FACT, 'evidence': 'e'}],
            key=f'distinct-{index}')
    assert len(world['store'].pending()) == 4
