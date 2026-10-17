"""T11: the current view can be rebuilt from the event store and matches.

The projection served by `profile()` must be a deterministic function of the
database rows. This test drives a series of creates, supersessions, pending
proposals, approvals and deletions, then recomputes the expected view
independently straight from SQL and compares it with what the service serves.
Synthetic throwaway data only.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from pac.profile import Store
from pac.store import PROFILE_KEYS


def rebuild_active_items(root):
    """Independent recomputation of the owner's non-history profile view."""
    now = datetime.now(timezone.utc)
    with sqlite3.connect(root / 'memory.sqlite3') as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM memory WHERE scope='profile' AND status='active'").fetchall()
        active_by_key = {row['fact_key']: row['id'] for row in rows if row['fact_key']}
        disputed = set()
        for row in db.execute("SELECT payload FROM batches WHERE scope='profile' AND status='pending'"):
            for proposal in json.loads(row['payload']):
                # A proposal may name its target by id or, for a fact key it
                # wants to replace, only by key - the service resolves the
                # latter to the active row, so the rebuild must too.
                identifier = proposal.get('supersedes') or proposal.get('id')
                if not identifier and proposal.get('fact_key'):
                    identifier = active_by_key.get(proposal['fact_key'])
                if identifier:
                    disputed.add(identifier)
        expected = []
        for row in rows:
            meta_row = db.execute('SELECT metadata FROM profile_meta WHERE id=? AND version=?',
                                  (row['id'], row['version'])).fetchone()
            meta = json.loads(meta_row[0]) if meta_row else {}
            expired = bool(meta.get('expires_at')
                           and datetime.fromisoformat(meta['expires_at']) <= now)
            state = ('disputed' if row['id'] in disputed
                     else 'needs_reconfirmation' if expired
                     else 'observation' if not row['fact_key']
                     else 'current')
            expected.append({
                'id': row['id'], 'version': row['version'],
                'content': row['content'], 'fact_key': row['fact_key'],
                'current_state': state,
                'valid_from': meta.get('valid_from'),
                'related': sorted((link['id'], link['version'])
                                  for link in meta.get('related', [])),
            })
    return expected


def served_active_items(store):
    return [{'id': item['id'], 'version': item['version'],
             'content': item['content'], 'fact_key': item['fact_key'],
             'current_state': item['current_state'],
             'valid_from': item.get('valid_from'),
             'related': sorted((link['id'], link['version'])
                               for link in item.get('related', []))}
            for item in store.profile(None)['items']]


def key(items):
    return sorted((item['id'], item['version']) for item in items)


def compare(store):
    rebuilt, served = rebuild_active_items(store.root), served_active_items(store)
    assert key(rebuilt) == key(served), f'different item sets: {rebuilt} vs {served}'
    for expected, actual in zip(
            sorted(rebuilt, key=lambda i: (i['id'], i['version'])),
            sorted(served, key=lambda i: (i['id'], i['version']))):
        assert expected == actual, f'projection mismatch: {expected} vs {actual}'


def owner_save(store, entry, key):
    result = store.save(None, 'profile', [entry], key)
    assert result['status'] == 'saved', result
    return result['items'][0]


def test_the_served_view_matches_an_independent_rebuild(tmp_path):
    store = Store(tmp_path / 'data')
    agent = store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
    token = agent['token']

    # Creates, some with metadata.
    background = owner_save(store, {'fact_key': 'profile.background', 'content': '本科生',
                                    'evidence': 'e', 'valid_from': '2025-09-01T00:00:00+08:00'}, 'p-1')
    owner_save(store, {'fact_key': 'profile.goals', 'content': '读研', 'evidence': 'e',
                       'related': [{'id': background['id'], 'version': background['version']}]}, 'p-2')
    occupation = owner_save(store, {'fact_key': 'profile.occupation', 'content': '学生',
                                    'evidence': 'e'}, 'p-3')

    # A supersession: the new value becomes current, the old one is history.
    owner_save(store, {'fact_key': 'profile.background', 'content': '研究生',
                       'evidence': 'e', 'supersedes': background['id'],
                       'expected_version': background['version']}, 'p-4')

    # A pending AI proposal marks its target disputed without changing it.
    result = store.save(token, 'profile', [{'fact_key': 'profile.occupation',
                                            'content': '助教', 'evidence': '对话'}], 'p-5')
    assert result['status'] == 'pending'
    compare(store)

    # Approval applies the proposal and clears the dispute.
    batch = store.pending()[0]
    approved = store.review(batch['id'], batch['current_revision'], True)
    assert approved['status'] == 'saved'
    compare(store)

    # A deletion removes the entry from the active view entirely.
    store.delete(occupation['id'])
    compare(store)

    # A rejected proposal must not disturb the view either.
    rejected = store.save(token, 'profile', [{'fact_key': 'profile.skills',
                                              'content': 'Rust', 'evidence': '对话'}], 'p-6')
    batch = store.pending()[0]
    assert store.review(batch['id'], batch['current_revision'], False)['status'] == 'rejected'
    compare(store)
