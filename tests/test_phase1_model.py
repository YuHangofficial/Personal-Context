"""Phase 1 data-model additions: valid_from, related memories, overlap marking.

All synthetic throwaway data. Covers: the time distinction between when we
learned a fact and when the fact itself holds; memory-to-memory links with
latest-version checks that survive the review queue; and an explicit conflict
marker for overlapping applicability windows (rule-based, never auto-resolved).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS


def at(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def agent(store, name='codex'):
    return store.connect_user(name, can_write=True, categories=sorted(PROFILE_KEYS))


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def fact(store, token, fact_key):
    items = store.profile(token)['items']
    return next((item for item in items if item['fact_key'] == fact_key), None)


def approve_pending(store):
    batch = store.pending()[0]
    result = store.review(batch['id'], batch['current_revision'], True)
    assert result['status'] == 'saved', result
    return result


# --------------------------------------------------------------------------- #
# valid_from: when the fact holds, distinct from when we learned it
# --------------------------------------------------------------------------- #

def test_valid_from_is_validated_and_exposed(store):
    start = at(-365)
    token = agent(store)['token']
    owner_save(store, {'fact_key': 'profile.background', 'content': '本科二年级',
                       'evidence': '合成', 'valid_from': start}, 'vf-1')
    item = fact(store, token, 'profile.background')
    assert item['valid_from'] is not None
    assert datetime.fromisoformat(item['valid_from']) == datetime.fromisoformat(start)


def test_valid_from_without_timezone_is_rejected(store):
    with pytest.raises(ValueError, match='时区'):
        store.save(None, 'profile', [{'fact_key': 'profile.background', 'content': 'x',
                                      'evidence': 'e', 'valid_from': '2020-01-01T00:00:00'}], 'vf-2')


def test_valid_from_garbage_is_rejected(store):
    with pytest.raises(ValueError):
        store.save(None, 'profile', [{'fact_key': 'profile.background', 'content': 'x',
                                      'evidence': 'e', 'valid_from': '上个月'}], 'vf-3')


def test_valid_from_survives_the_review_queue(store):
    token = agent(store)['token']
    result = store.save(token, 'profile', [{'fact_key': 'profile.occupation',
                                            'content': '数据平台工程师', 'evidence': '对话',
                                            'valid_from': at(-30)}], 'vf-4')
    assert result['status'] == 'pending'
    approve_pending(store)
    item = fact(store, token, 'profile.occupation')
    assert item['content'] == '数据平台工程师'
    assert item['valid_from'] is not None


# --------------------------------------------------------------------------- #
# related: memory-to-memory links, latest-version checked at both ends
# --------------------------------------------------------------------------- #

def test_related_links_are_stored_and_exposed(store):
    token = agent(store)['token']
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'rel-1')
    goal = owner_save(store, {'fact_key': 'profile.goals', 'content': '读研',
                              'evidence': 'e'}, 'rel-2')
    owner_save(store, {'fact_key': 'profile.current_needs', 'content': '选导师',
                       'evidence': 'e', 'expires_at': at(30),
                       'related': [{'id': background['id'], 'version': background['version']},
                                   {'id': goal['id'], 'version': goal['version']}]}, 'rel-3')
    item = fact(store, token, 'profile.current_needs')
    linked = {(link['id'], link['version']) for link in item['related']}
    assert (background['id'], background['version']) in linked
    assert (goal['id'], goal['version']) in linked


def test_related_shape_is_validated(store):
    for bad in ([{'id': 'x'}], [{'id': 'x', 'version': 0}], ['not-a-dict'], 42):
        with pytest.raises(ValueError):
            store.save(None, 'profile', [{'fact_key': 'profile.skills', 'content': 'x',
                                          'evidence': 'e', 'related': bad}], 'rel-bad')


def test_related_to_a_missing_memory_is_rejected(store):
    with pytest.raises(ValueError, match='关联的记忆不存在'):
        store.save(None, 'profile', [{'fact_key': 'profile.skills', 'content': 'x',
                                      'evidence': 'e',
                                      'related': [{'id': 'no-such-id', 'version': 1}]}], 'rel-missing')


def test_related_to_a_stale_version_is_rejected(store):
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'rel-4')
    # Supersede it: the version the caller read no longer matches the latest.
    owner_save(store, {'fact_key': 'profile.background', 'content': '研究生',
                       'evidence': 'e',
                       'supersedes': background['id'],
                       'expected_version': background['version']}, 'rel-5')
    with pytest.raises(ValueError, match='版本已变化'):
        store.save(None, 'profile', [{'fact_key': 'profile.skills', 'content': 'x',
                                      'evidence': 'e',
                                      'related': [{'id': background['id'],
                                                   'version': background['version']}]}], 'rel-6')


def test_related_links_carry_over_across_supersession(store):
    token = agent(store)['token']
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'rel-7')
    goal = owner_save(store, {'fact_key': 'profile.goals', 'content': '读研',
                              'evidence': 'e',
                              'related': [{'id': background['id'],
                                           'version': background['version']}]}, 'rel-8')
    goal_v2 = owner_save(store, {'fact_key': 'profile.goals', 'content': '读博',
                                 'evidence': 'e', 'supersedes': goal['id'],
                                 'expected_version': goal['version']}, 'rel-9')
    item = fact(store, token, 'profile.goals')
    assert item['version'] == goal_v2['version']
    linked = {link['id'] for link in item['related']}
    assert background['id'] in linked


def test_related_is_rechecked_when_a_pending_batch_is_approved(store):
    token = agent(store)['token']
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'rel-10')
    result = store.save(token, 'profile', [{'fact_key': 'profile.goals', 'content': '读研',
                                            'evidence': '对话',
                                            'related': [{'id': background['id'],
                                                         'version': background['version']}]}], 'rel-11')
    assert result['status'] == 'pending'
    # The target moves on while the proposal waits in the queue.
    owner_save(store, {'fact_key': 'profile.background', 'content': '研究生',
                       'evidence': 'e', 'supersedes': background['id'],
                       'expected_version': background['version']}, 'rel-12')
    with pytest.raises(ValueError, match='关联的记忆已变化'):
        approve_pending(store)


# --------------------------------------------------------------------------- #
# Overlapping applicability windows: marked, never auto-resolved
# --------------------------------------------------------------------------- #

def test_overlapping_window_is_marked_for_review(store):
    token = agent(store)['token']
    owner_save(store, {'fact_key': 'profile.occupation', 'content': '学生',
                       'evidence': 'e', 'valid_from': at(-365)}, 'ov-1')
    result = store.save(token, 'profile', [{'fact_key': 'profile.occupation',
                                            'content': '教师', 'evidence': '对话',
                                            'valid_from': at(-30)}], 'ov-2')
    assert result['status'] == 'pending'
    assert '重叠' in result['reason']
    # The pending overlap shows up as a dispute on the current fact.
    assert fact(store, token, 'profile.occupation')['current_state'] == 'disputed'
    # The official memory is unchanged until the owner decides.
    owner_read = store.profile(None)['items']
    current = next(item for item in owner_read if item['fact_key'] == 'profile.occupation')
    assert current['content'] == '学生'


def test_window_outside_the_current_fact_gets_the_ordinary_conflict_reason(store):
    token = agent(store)['token']
    owner_save(store, {'fact_key': 'profile.occupation', 'content': '学生',
                       'evidence': 'e', 'valid_from': at(-365),
                       'expires_at': at(-30)}, 'ov-3')
    result = store.save(token, 'profile', [{'fact_key': 'profile.occupation',
                                            'content': '教师', 'evidence': '对话',
                                            'valid_from': at(-10)}], 'ov-4')
    assert result['status'] == 'pending'
    assert '重叠' not in result['reason']
    assert '已有认识发生变化' in result['reason']


def test_an_open_ended_current_window_overlaps_any_later_start(store):
    token = agent(store)['token']
    owner_save(store, {'fact_key': 'profile.occupation', 'content': '学生',
                       'evidence': 'e', 'valid_from': at(-365)}, 'ov-5')
    result = store.save(token, 'profile', [{'fact_key': 'profile.occupation',
                                            'content': '教师', 'evidence': '对话',
                                            'valid_from': at(365)}], 'ov-6')
    assert result['status'] == 'pending'
    assert '重叠' in result['reason']


# --------------------------------------------------------------------------- #
# Idempotency with the new fields
# --------------------------------------------------------------------------- #

def test_idempotent_retry_with_new_fields_returns_the_first_result(store):
    payload = {'fact_key': 'profile.background', 'content': '本科生',
               'evidence': 'e', 'valid_from': at(-365), 'related': []}
    first = store.save(None, 'profile', [payload], 'idem-new-fields')
    second = store.save(None, 'profile', [payload], 'idem-new-fields')
    assert first['status'] == second['status'] == 'saved'
    assert first['items'] == second['items']


def test_same_idempotency_key_with_different_valid_from_is_rejected(store):
    store.save(None, 'profile', [{'fact_key': 'profile.background', 'content': '本科生',
                                  'evidence': 'e', 'valid_from': at(-365)}], 'idem-conflict')
    with pytest.raises(ValueError, match='同一提交标识不能用于不同内容'):
        store.save(None, 'profile', [{'fact_key': 'profile.background', 'content': '本科生',
                                      'evidence': 'e', 'valid_from': at(-30)}], 'idem-conflict')
