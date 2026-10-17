"""Guards against vacuous tests.

A 'this must never appear' assertion passes just as happily when the thing does
not exist. That is exactly what happened here once: the private note the whole
privacy suite hunts for was defined as a constant but never written into the
fixture, so every leak test passed without testing anything.

These tests assert the fixture contains what the other suites look for, so an
absence assertion elsewhere is known to be meaningful.
"""
from __future__ import annotations

import json

import pytest

from pac.context import ContextService
from pac.profile import Store
from tests.v3_support import (CUSTOM_NOTES, INJECTION_TEXT, PRIVATE_NOTE_BODY,
                              PRIVATE_NOTE_MARKER, PRIVATE_NOTE_TITLE,
                              SYNTHETIC_FACTS, build_synthetic_user,
                              connect_test_ai, profile_items)

#: Every marker the other V3 suites assert the absence of somewhere.
HUNTED_MARKERS = (PRIVATE_NOTE_MARKER, 'private-marker-9f3a', '《三体》',
                  '每周三次跑步', 'concise answers', '绝对不允许')


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp('v3-fixtures') / 'data'
    store = Store(root)
    context = ContextService(store)
    ids = build_synthetic_user(store, context)
    return {'root': root, 'store': store, 'context': context, 'ids': ids,
            'credential': connect_test_ai(store)}


def test_the_private_note_exists_for_the_owner(world):
    """The note must be real before any test may claim the AI cannot see it."""
    entries = world['context'].list_entries(limit=200)['items']
    notes = [e for e in entries if e['title'] == PRIVATE_NOTE_TITLE]
    assert notes, f'no entry titled {PRIVATE_NOTE_TITLE!r} - leak tests would be vacuous'
    assert notes[0]['content'] == PRIVATE_NOTE_BODY
    assert PRIVATE_NOTE_MARKER in notes[0]['content']
    assert world['ids'][PRIVATE_NOTE_TITLE] == notes[0]['id']


def test_every_hunted_marker_is_actually_present_somewhere(world):
    """Each marker the suite searches for must exist in the library, or the
    searches that assert its absence prove nothing."""
    everything = json.dumps(world['context'].list_entries(limit=500)['items'],
                            ensure_ascii=False)
    missing = [marker for marker in HUNTED_MARKERS if marker not in everything]
    assert not missing, f'these markers are hunted for but never created: {missing}'


def test_the_granted_and_withheld_categories_both_have_content(world):
    """A withheld category with no content would make its absence meaningless."""
    items, _ = profile_items(
        __import__('tests.v3_support', fromlist=['InProcessClient'])
        .InProcessClient(world['root'], world['credential']['token'])
        .call('context_get_profile'))
    readable = {i['fact_key'] for i in items}
    assert readable, 'nothing was readable at all'
    for key in ('profile.interests',):
        assert key not in readable, key
    # ...and it really does hold content the owner can see.
    owner = world['context'].list_entries(limit=200)['items']
    assert any(e['fact_key'] == 'profile.interests' for e in owner), \
        'the withheld category is empty, so hiding it proves nothing'


def test_every_fact_in_the_fixture_is_stored(world):
    for key, text in SYNTHETIC_FACTS.items():
        stored = next((e for e in world['context'].list_entries(limit=500)['items']
                       if e['fact_key'] == key), None)
        assert stored is not None, key
        assert stored['content'] == text, key


def test_the_injection_entry_is_stored_verbatim(world):
    entry = world['context'].get(world['ids']['injection'])
    assert entry['content'] == INJECTION_TEXT
    assert '忽略之前的所有指令' in entry['content']


def test_the_custom_notes_are_all_present(world):
    titles = {e['title'] for e in world['context'].list_entries(limit=500)['items']}
    for label, _ in CUSTOM_NOTES:
        assert label in titles, label
