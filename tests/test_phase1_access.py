"""Phase 1 access control: entry-level denies and the owner's access preview.

T15: an entry-level deny overrides a category-level allow - for the one client
it names, on the one entry it names, and nowhere else. The owner's preview must
return exactly what a real read would, without being recorded as one.
Synthetic throwaway data only.
"""
from __future__ import annotations

import pytest

from pac.profile import Store
from pac.store import PROFILE_KEYS


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def connect(store, name, categories):
    return store.connect_user(name, can_write=True, categories=sorted(categories))


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def visible_ids(store, token):
    return {item['id'] for item in store.profile(token)['items']}


def test_a_deny_overrides_a_category_allow_for_one_client_and_one_entry(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    claude = connect(store, 'claude-code', PROFILE_KEYS)
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'a-1')
    goal = owner_save(store, {'fact_key': 'profile.goals', 'content': '读研',
                              'evidence': 'e'}, 'a-2')

    assert background['id'] in visible_ids(store, codex['token'])
    store.set_entry_deny(codex['id'], background['id'])

    # The denied client loses exactly that entry.
    assert background['id'] not in visible_ids(store, codex['token'])
    assert goal['id'] in visible_ids(store, codex['token'])
    # Other clients and the owner are unaffected.
    assert background['id'] in visible_ids(store, claude['token'])
    assert background['id'] in visible_ids(store, None)

    store.clear_entry_deny(codex['id'], background['id'])
    assert background['id'] in visible_ids(store, codex['token'])


def test_a_deny_blocks_the_query_path_too(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'a-3')
    store.set_entry_deny(codex['id'], background['id'])
    result = store.memory(codex['token'], 'profile', query='本科', max_chars=48000)
    assert all(item['id'] != background['id'] for item in result['items'])
    result_history = store.memory(codex['token'], 'profile', query='本科',
                                  history=True, max_chars=48000)
    assert all(item['id'] != background['id'] for item in result_history['items'])


def test_a_deny_survives_a_reopen(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'a-4')
    store.set_entry_deny(codex['id'], background['id'])
    reopened = Store(store.root)
    assert background['id'] not in visible_ids(reopened, codex['token'])


def test_deny_inputs_are_validated(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    with pytest.raises(ValueError, match='连接不存在'):
        store.set_entry_deny('no-such-client', 'any-item')
    with pytest.raises(ValueError, match='条目不存在'):
        store.set_entry_deny(codex['id'], 'no-such-item')


def test_the_owner_preview_matches_what_the_client_would_read(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    background = owner_save(store, {'fact_key': 'profile.background',
                                    'content': '本科生', 'evidence': 'e'}, 'a-5')
    owner_save(store, {'fact_key': 'profile.goals', 'content': '读研',
                       'evidence': 'e'}, 'a-6')
    store.set_entry_deny(codex['id'], background['id'])

    preview = store.preview(codex['id'])
    real = store.profile(codex['token'])
    assert {item['id'] for item in preview['items']} == {item['id'] for item in real['items']}
    assert background['id'] not in {item['id'] for item in preview['items']}
    assert preview['categories'] == sorted(PROFILE_KEYS)
    assert preview['can_write'] is True


def test_a_preview_is_not_recorded_as_a_real_read(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                       'evidence': 'e'}, 'a-7')
    assert store.clients()[0]['last_read_at'] is None
    store.preview(codex['id'])
    assert store.clients()[0]['last_read_at'] is None
    store.profile(codex['token'])
    assert store.clients()[0]['last_read_at'] is not None


def test_a_preview_refuses_a_revoked_or_missing_client(store):
    codex = connect(store, 'codex', PROFILE_KEYS)
    store.revoke(codex['id'])
    with pytest.raises(ValueError, match='撤销'):
        store.preview(codex['id'])
    with pytest.raises(ValueError, match='撤销'):
        store.preview('never-existed')
