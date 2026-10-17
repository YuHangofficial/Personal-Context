"""Approval-time version gate for removal requests (Phase 1.5).

The owner's approval of a removal re-checks, inside the review transaction,
that the memory still exists, is not already deleted, and that its latest
version still matches what the AI read. A mismatch rolls the batch back to
pending; nothing is deleted. A concurrent update before approval is therefore
never silently erased.
"""
from __future__ import annotations

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def pending_batch(store):
    return store.pending()[0]


def test_approving_a_removal_with_a_stale_version_is_refused(store):
    token = store.connect_user('codex', can_write=True,
                               categories=sorted(PROFILE_KEYS))['token']
    item = owner_save(store, {'fact_key': 'profile.interests', 'content': '旧兴趣',
                              'evidence': 'e'}, 'rg-1')
    # The AI read version 1; the fact moves to version 2 before approval.
    owner_save(store, {'fact_key': 'profile.interests', 'content': '新兴趣',
                       'evidence': 'e', 'supersedes': item['id'],
                       'expected_version': item['version']}, 'rg-2')
    store.request_removal(token, item['id'], '理由', item['version'], 'rg-3')
    batch = pending_batch(store)
    with pytest.raises(ValueError, match='已经变化'):
        store.review(batch['id'], batch['current_revision'], True)
    # The batch stays pending and nothing was deleted.
    assert store.pending()[0]['id'] == batch['id']
    current = next(entry for entry in store.profile(None)['items']
                   if entry['fact_key'] == 'profile.interests')
    assert current['content'] == '新兴趣'


def test_approving_a_removal_whose_version_still_matches_deletes(store):
    token = store.connect_user('codex', can_write=True,
                               categories=sorted(PROFILE_KEYS))['token']
    item = owner_save(store, {'fact_key': 'profile.interests', 'content': '旧兴趣',
                              'evidence': 'e'}, 'rg-7')
    store.request_removal(token, item['id'], '理由', item['version'], 'rg-8')
    batch = pending_batch(store)
    result = store.review(batch['id'], batch['current_revision'], True)
    assert result['status'] == 'saved'
    assert not any(entry['id'] == item['id'] and entry['status'] == 'active'
                   for entry in store.profile(None)['items'])


def test_a_removal_of_an_already_deleted_memory_is_refused(store):
    token = store.connect_user('codex', can_write=True,
                               categories=sorted(PROFILE_KEYS))['token']
    item = owner_save(store, {'fact_key': 'profile.interests', 'content': '旧兴趣',
                              'evidence': 'e'}, 'rg-9')
    store.request_removal(token, item['id'], '理由', item['version'], 'rg-10')
    batch_id = pending_batch(store)['id']
    # The owner deletes it directly while the request waits: the pending
    # removal request is cancelled along with it, so nothing can be approved
    # against a deleted row.
    store.delete(item['id'])
    assert all(batch['id'] != batch_id for batch in store.pending())
    with pytest.raises(ValueError, match='待确认记录不存在'):
        store.review(batch_id, 1, True)


def test_an_update_racing_a_removal_approval_never_loses_the_update(store):
    """The update lands first, the stale approval is refused, the update survives."""
    token = store.connect_user('codex', can_write=True,
                               categories=sorted(PROFILE_KEYS))['token']
    item = owner_save(store, {'fact_key': 'profile.occupation', 'content': '学生',
                              'evidence': 'e'}, 'rg-11')
    store.request_removal(token, item['id'], '理由', item['version'], 'rg-12')
    # Between the request and the approval, the fact is corrected.
    owner_save(store, {'fact_key': 'profile.occupation', 'content': '助教',
                       'evidence': 'e', 'supersedes': item['id'],
                       'expected_version': item['version']}, 'rg-13')
    batch = pending_batch(store)
    with pytest.raises(ValueError, match='已经变化'):
        store.review(batch['id'], batch['current_revision'], True)
    current = next(entry for entry in store.profile(None)['items']
                   if entry['fact_key'] == 'profile.occupation')
    assert current['content'] == '助教'
