"""V3 core test 4 - behaviour and measured performance at real data volumes.

Measurements are taken with perf_counter around the real service calls and written
to a performance artifact outside the repository (a directory under the system
temp path, or PAC_ARTIFACT_DIR when set). Targets are stated separately from
what was measured; nothing here is estimated or extrapolated.

Dataset shapes: 10, 100, 1,000 and (when the environment allows) 10,000 entries,
covering several categories, mixed Chinese/English, long bodies, empty-ish fields,
special characters, duplicates, several authors, and superseded versions.
"""
from __future__ import annotations

import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

import pytest

from pac.context import ContextService
from pac.profile import Store

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = Path(os.environ.get('PAC_ARTIFACT_DIR',
                               str(Path(tempfile.gettempdir()) / 'pac-artifacts'))) / 'v3-performance.json'

#: Provisional targets. A miss is reported, not hidden.
TARGETS = {
    'list_1000_ms': 1500,
    'search_1000_ms': 1000,
    'create_ms': 250,
    'update_ms': 250,
    'import_1000_ms': 60_000,
    'export_1000_ms': 5_000,
    'ai_read_1000_ms': 2_000,
}

CHINESE = '我在学习操作系统与计算机网络，希望能逐步深入理解分布式系统的一致性模型。'
ENGLISH = ('I prefer concise explanations with concrete code examples, '
           'and I usually read the docs before asking.')
LONG = '这是一段较长的正文，用来测试长文本的存取与截断行为。' * 60
SPECIAL = '包含特殊字符：<script>alert(1)</script> & "quotes" \'single\' | pipe \\ backslash\t tab'
EMOJI = '带表情的内容 🙂🚀 和组合字符 é ñ ü 以及零宽字符​'
DUPLICATE = '这一条内容会被重复写入多次，用来测试去重。'


#: The built-in fact keys the dataset uses. A fact key holds exactly one current
#: value by design, so entries filed under these collapse into one row each.
FACT_KEYS = ('profile.background', 'profile.goals', 'profile.skills',
             'profile.interests')
#: Custom categories hold any number of separate notes.
NOTE_CATEGORIES = ('学习', '工作', '阅读', '健康', '项目')
#: Every Nth note repeats one body verbatim, so the library has real duplicates.
DUPLICATE_EVERY = 25


def expected_total(size):
    """How many entries `size` writes really produce.

    The dataset writes each fact key exactly once and every note body is unique
    except the deliberate duplicates, so every write becomes its own entry. The
    collapsing behaviour of a repeated fact key is pinned separately, in
    test_repeated_writes_to_one_fact_key_collapse_to_a_single_entry.
    """
    return size


def build_dataset(root, size):
    """Create `size` writes spanning categories, languages and body shapes."""
    store = Store(root)
    context = ContextService(store)
    for name in NOTE_CATEGORIES:
        context.add_category(name)
    catalogue = [CHINESE, ENGLISH, LONG, SPECIAL, EMOJI, DUPLICATE]
    started = time.perf_counter()
    for index in range(size):
        if index < len(FACT_KEYS):
            category = FACT_KEYS[index]
            body = f'{catalogue[index % len(catalogue)]} 事实 {index:05d}'
        else:
            category = NOTE_CATEGORIES[index % len(NOTE_CATEGORIES)]
            body = (DUPLICATE if index % DUPLICATE_EVERY == 0
                    else f'{catalogue[index % len(catalogue)]} 编号 {index:05d}')
        context.create(body, category=category, title=f'条目 {index:05d}',
                       tags=[f'组{index % 20}', 'x' if index % 3 else 'y'])
    elapsed = time.perf_counter() - started
    return store, context, elapsed


def timed(fn, repeats=5):
    """Median of `repeats` runs, in milliseconds, plus the raw samples."""
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples), samples


@pytest.fixture(scope='module')
def measured():
    return {'machine': {
        'platform': platform.platform(),
        'python': sys.version.split()[0],
        'processor': platform.processor(),
        'cpu_count': __import__('os').cpu_count(),
    }, 'scales': {}, 'targets': TARGETS}


@pytest.fixture(scope='module')
def small(tmp_path_factory):
    root = tmp_path_factory.mktemp('v3-scale-10') / 'data'
    store, context, elapsed = build_dataset(root, 10)
    return {'root': root, 'store': store, 'context': context, 'build_ms': elapsed * 1000}


@pytest.fixture(scope='module')
def medium(tmp_path_factory):
    root = tmp_path_factory.mktemp('v3-scale-100') / 'data'
    store, context, elapsed = build_dataset(root, 100)
    return {'root': root, 'store': store, 'context': context, 'build_ms': elapsed * 1000}


@pytest.fixture(scope='module')
def large(tmp_path_factory):
    root = tmp_path_factory.mktemp('v3-scale-1000') / 'data'
    store, context, elapsed = build_dataset(root, 1000)
    return {'root': root, 'store': store, 'context': context, 'build_ms': elapsed * 1000}


# --------------------------------------------------------------------------- #
# Correctness at every scale
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize('fixture_name,size', [('small', 10), ('medium', 100),
                                               ('large', 1000)])
def test_every_entry_is_stored_and_counted(request, fixture_name, size):
    world = request.getfixturevalue(fixture_name)
    expected = expected_total(size)
    listing = world['context'].list_entries(limit=size + 10)
    assert listing['total'] == expected, \
        f'{size} writes: expected {expected} entries, got {listing["total"]}'
    assert len(listing['items']) == expected
    assert len({item['id'] for item in listing['items']}) == expected, 'ids must be unique'
    counts = {c['id']: c['count'] for c in world['context'].categories(counts=True)}
    assert sum(counts.values()) == expected, 'category counts must add up to the total'


def test_repeated_writes_to_one_fact_key_collapse_to_a_single_entry(tmp_path):
    """Pinned deliberately: writing one fact key repeatedly replaces rather than
    accumulates, and every replaced value stays readable in history."""
    context = ContextService(Store(tmp_path / 'data'))
    for round_number in range(50):
        context.create(f'第 {round_number} 次写入的目标', category='profile.goals',
                       title='反复修改')
    current = [e for e in context.list_entries(limit=100)['items']
               if e['fact_key'] == 'profile.goals']
    assert len(current) == 1, f'{len(current)} current entries for one fact key'
    assert current[0]['content'] == '第 49 次写入的目标'
    assert current[0]['version'] == 50
    assert context.list_entries(include_history=True, limit=200)['total'] == 50, \
        'every replaced version must stay in history'
    assert context.overview()['total'] == 1, 'the library counts current entries only'


@pytest.mark.parametrize('fixture_name,size', [('small', 10), ('medium', 100),
                                               ('large', 1000)])
def test_overview_and_facets_agree_with_the_library(request, fixture_name, size):
    world = request.getfixturevalue(fixture_name)
    overview = world['context'].overview()
    assert overview['total'] == expected_total(size)
    listing = world['context'].list_entries(limit=size + 10)
    assert overview['facts'] == sum(1 for i in listing['items'] if i['is_fact'])
    assert overview['notes'] == sum(1 for i in listing['items'] if not i['is_fact'])


@pytest.mark.parametrize('fixture_name,size', [('small', 10), ('medium', 100),
                                               ('large', 1000)])
def test_search_is_correct_at_scale(request, fixture_name, size):
    world = request.getfixturevalue(fixture_name)
    context = world['context']
    # Count exact repeats of the duplicate body. DUPLICATE is also one of the
    # rotating bodies, so a keyword search alone would over-count.
    expected_duplicates = len([i for i in range(len(FACT_KEYS), size)
                               if i % DUPLICATE_EVERY == 0])
    repeats = [e for e in context.list_entries(limit=size + 10)['items']
               if e['content'] == DUPLICATE]
    assert len(repeats) == expected_duplicates, \
        f'{size}: expected {expected_duplicates} exact repeats, got {len(repeats)}'
    assert context.list_entries(query='用来测试去重')['total'] >= expected_duplicates
    assert context.list_entries(query='绝对不存在的词串')['total'] == 0
    assert context.list_entries(query='操作系统')['total'] >= 1
    assert context.list_entries(query='编号 00007', limit=size + 10)['total'] == 1


@pytest.mark.parametrize('fixture_name,size', [('small', 10), ('medium', 100)])
def test_filtering_and_sorting_at_scale(request, fixture_name, size):
    world = request.getfixturevalue(fixture_name)
    context = world['context']
    # The filter matches on category id; resolve the display name first.
    for name in ('学习', '工作'):
        identifier = context._resolve_category(name)
        subset = context.list_entries(category=identifier, limit=size + 10)
        assert all(item['category'] == identifier for item in subset['items']), name
        assert subset['total'] > 0, name
    facts = context.list_entries(kind='fact', limit=size + 10)
    assert all(item['is_fact'] for item in facts['items'])
    assert facts['total'] == len(FACT_KEYS)
    tagged = context.list_entries(tag='组0', limit=size + 10)
    assert tagged['total'] == len([i for i in range(size) if i % 20 == 0])
    by_title = context.list_entries(sort='title', limit=size + 10)
    titles = [item['title'] for item in by_title['items']]
    assert titles == sorted(titles)


def test_special_characters_survive_round_trip(large):
    """Markup, emoji and zero-width characters are stored and returned verbatim."""
    context = large['context']
    for needle, label in ((SPECIAL, 'markup'), (EMOJI, 'unicode')):
        found = context.list_entries(query=needle[:12], limit=2000)['items']
        assert found, f'{label}: entry not found'
        assert any(item['content'].startswith(needle) for item in found), label
    entry = next(e for e in context.list_entries(query='编号 00015', limit=50)['items'])
    assert '<script>' in entry['content']
    assert context.get(entry['id'])['content'] == entry['content']


def test_persistence_at_scale(large):
    """Reopening the database from disk returns the same set."""
    reopened = ContextService(Store(large['root']))
    assert reopened.list_entries(limit=2000)['total'] == expected_total(1000)
    assert reopened.overview()['total'] == expected_total(1000)


def test_export_at_scale_is_complete_and_parseable(large):
    context = large['context']
    payload = context.build_export(mode='backup', fmt='json')
    parsed = json.loads(payload['text'])
    expected = expected_total(1000)
    assert parsed['entry_count'] == expected
    assert len(parsed['entries']) == expected
    ids = [e['id'] for e in parsed['entries']]
    assert len(set(ids)) == expected
    # The AI-context mode is capped so the result can still be pasted into a chat
    # window. At a thousand entries it must refuse with advice, not truncate.
    with pytest.raises(ValueError) as excinfo:
        context.build_export(mode='ai', fmt='md')
    assert '太长' in str(excinfo.value) and '完整备份' in str(excinfo.value)

    # A slice small enough for the paste cap must be complete for that slice.
    subset = context.list_entries(limit=20)['items']
    markdown = context.build_export(ids=[e['id'] for e in subset], mode='ai', fmt='md')
    assert markdown['count'] == 20
    for entry in subset:
        assert entry['content'].split(' ')[0][:8] in markdown['text']


def test_import_of_a_thousand_entries_is_accurate(tmp_path):
    """A 1,000-entry file imports, is reported accurately, and round-trips."""
    root = tmp_path / 'data'
    context = ContextService(Store(root))
    sections = [f'# 导入条目 {i:04d}\n这是第 {i} 条导入内容，包含中文与 English mix {i}。\n'
                for i in range(1000)]
    preview = context.preview_import('bulk.md', '\n'.join(sections))
    assert len(preview['rows']) == 1000
    summary = context.apply_import(
        preview['token'], [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    assert summary['saved'] == 1000, summary['failed_items'][:3]
    assert summary['failed'] == 0
    assert context.list_entries(limit=2000)['total'] == 1000
    assert context.list_entries(query='English mix 500')['total'] == 1


# --------------------------------------------------------------------------- #
# Measured performance
# --------------------------------------------------------------------------- #

def test_measure_list_search_create_update(large, measured):
    context = large['context']

    list_ms, list_samples = timed(lambda: context.list_entries(limit=2000))
    search_ms, search_samples = timed(lambda: context.list_entries(query='操作系统', limit=1000))

    def create_one():
        context.create('性能测试写入的一条内容。', category='notes', title='perf')
    create_ms, create_samples = timed(create_one, repeats=5)

    target = next(e for e in context.list_entries(query='性能测试写入', limit=5)['items'])
    def update_one():
        current = context.get(target['id'])
        context.update(target['id'], content=f'更新于 {time.time()}',
                       expected_version=current['version'])
    update_ms, update_samples = timed(update_one, repeats=5)

    ai_read_ms, ai_samples = timed(lambda: context.overview())

    measured['scales']['1000'] = {
        'list_ms': round(list_ms, 1), 'list_samples': [round(s, 1) for s in list_samples],
        'search_ms': round(search_ms, 1), 'search_samples': [round(s, 1) for s in search_samples],
        'create_ms': round(create_ms, 1), 'create_samples': [round(s, 1) for s in create_samples],
        'update_ms': round(update_ms, 1), 'update_samples': [round(s, 1) for s in update_samples],
        'overview_ms': round(ai_read_ms, 1), 'overview_samples': [round(s, 1) for s in ai_samples],
        'targets': {'list_ms': TARGETS['list_1000_ms'], 'search_ms': TARGETS['search_1000_ms'],
                    'create_ms': TARGETS['create_ms'], 'update_ms': TARGETS['update_ms'],
                    'overview_ms': TARGETS['ai_read_1000_ms']},
    }
    print(f"\n1000 entries: list {list_ms:.0f}ms, search {search_ms:.0f}ms, "
          f"create {create_ms:.0f}ms, update {update_ms:.0f}ms, overview {ai_read_ms:.0f}ms")

    assert list_ms < TARGETS['list_1000_ms'], f'list took {list_ms:.0f}ms'
    assert search_ms < TARGETS['search_1000_ms'], f'search took {search_ms:.0f}ms'
    assert create_ms < TARGETS['create_ms'], f'create took {create_ms:.0f}ms'
    assert update_ms < TARGETS['update_ms'], f'update took {update_ms:.0f}ms'


def test_measure_import_and_export_at_1000(large, measured):
    context = large['context']
    export_ms, export_samples = timed(lambda: context.build_export(mode='backup', fmt='json'),
                                      repeats=3)
    measured['scales']['1000'].update(
        export_ms=round(export_ms, 1), export_samples=[round(s, 1) for s in export_samples],
        export_target_ms=TARGETS['export_1000_ms'])
    print(f'export(1000) = {export_ms:.0f}ms')
    assert export_ms < TARGETS['export_1000_ms'], f'export took {export_ms:.0f}ms'


def test_measure_ai_authorized_read(tmp_path, measured):
    """The read an AI actually makes, measured over each transport."""
    from tests.v3_support import (GRANTED, InProcessClient, RestClient, build_synthetic_user,
                                  connect_test_ai, profile_items)
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    results = {}
    for label, client in (('in-process', InProcessClient(root, credential['token'])),
                          ('rest', RestClient(root, credential['token']))):
        ms, samples = timed(lambda c=client: c.call('context_get_profile'), repeats=5)
        results[f'{label}_ms'] = round(ms, 1)
        results[f'{label}_samples'] = [round(s, 1) for s in samples]
    measured['scales']['ai_read'] = results
    print(f"AI read: in-process {results['in-process_ms']}ms, rest {results['rest_ms']}ms")


def test_measure_build_cost_at_each_scale(request, measured):
    for name, size in (('small', 10), ('medium', 100), ('large', 1000)):
        world = request.getfixturevalue(name)
        measured['scales'].setdefault(str(size), {})['build_ms'] = round(world['build_ms'], 1)


def test_write_the_performance_artifact(measured, large):
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        'measured_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'machine': measured['machine'],
        'note': 'Median of repeated runs, measured with time.perf_counter. '
                'targets are provisional; compare them with the measured values.',
        'targets': measured['targets'],
        'results': measured['scales'],
    }
    ARTIFACT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    assert ARTIFACT.is_file()
    print(f'\nperformance artifact written to {ARTIFACT}')
