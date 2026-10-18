"""Context library: entries, search, categories, import, export, overview.

All data is synthetic. Every test uses tmp_path; conftest.py also redirects HOME.
"""
import json

import pytest
from fastapi.testclient import TestClient

from pac.context import (ContextService, parse_import, parse_markdown, parse_plain,
                         content_fingerprint, short_title)
from pac.profile import Store
from pac.web import create_app
from tests.grants import FULL


@pytest.fixture
def service(tmp_path):
    return ContextService(Store(tmp_path))


def approve_all(store):
    """Approve every queued proposal.

    Under the V5 contract an AI's write waits for the owner. Tests that are about
    what happens *after* a memory exists - visibility, provenance, category
    assignment - approve first instead of assuming the write was applied.
    """
    while True:
        batches = store.pending()
        if not batches:
            return
        batch = batches[0]
        store.review(batch['id'], batch['current_revision'], True)


# --------------------------------------------------------------------------- #
# Manual entries
# --------------------------------------------------------------------------- #

def test_create_note_and_fact(service):
    note = service.create('我更喜欢先看例子再看原理。', category='notes', tags=['偏好', '学习'])
    assert note['status'] == 'saved'
    assert note['entry']['is_fact'] is False
    assert note['entry']['tags'] == ['偏好', '学习']
    assert note['entry']['title'] == '我更喜欢先看例子再看原理。'
    assert note['entry']['has_custom_title'] is False

    fact = service.create('我希望长期学习人工智能与计算机系统。',
                          category='profile.goals', title='长期学习目标')
    assert fact['entry']['is_fact'] is True
    assert fact['entry']['fact_key'] == 'profile.goals'
    assert fact['entry']['title'] == '长期学习目标'
    assert fact['replaced'] is None

    listed = service.list_entries()['items']
    assert len(listed) == 2


def test_second_value_for_a_fact_key_replaces_and_reports(service):
    service.create('第一个目标', category='profile.goals')
    again = service.create('第二个目标', category='profile.goals')
    assert again['replaced'] is not None
    assert again['replaced']['title'] == '第一个目标'
    goals = [e for e in service.list_entries()['items'] if e['category'] == 'profile.goals']
    assert len(goals) == 1
    assert goals[0]['content'] == '第二个目标'
    assert goals[0]['version'] == 2


def test_empty_and_oversized_content_rejected(service):
    with pytest.raises(ValueError, match='正文不能为空'):
        service.create('   ')
    with pytest.raises(ValueError, match='8000'):
        service.create('字' * 8001)
    with pytest.raises(ValueError, match='标签'):
        service.create('正文', tags=['x' * 40])


def test_update_content_bumps_version_and_persists(service, tmp_path):
    created = service.create('原内容', category='notes', title='标题')
    entry_id = created['entry']['id']
    result = service.update(entry_id, content='改过的内容', expected_version=1)
    assert result['status'] == 'saved'
    assert result['entry']['content'] == '改过的内容'
    assert result['entry']['version'] == 2
    assert result['entry']['title'] == '标题'

    reopened = ContextService(Store(tmp_path))
    again = reopened.get(entry_id)
    assert again['content'] == '改过的内容'
    assert again['version'] == 2
    assert again['title'] == '标题'


def test_update_rejects_stale_version(service):
    created = service.create('原内容', category='notes')
    entry_id = created['entry']['id']
    service.update(entry_id, content='第一次修改', expected_version=1)
    with pytest.raises(ValueError, match='刚刚变过'):
        service.update(entry_id, content='用旧版本覆盖', expected_version=1)
    assert service.get(entry_id)['content'] == '第一次修改'


def test_metadata_only_update_does_not_create_a_version(service):
    created = service.create('内容不变', category='notes')
    entry_id = created['entry']['id']
    service.update(entry_id, title='新标题', tags=['a'], expected_version=1)
    entry = service.get(entry_id)
    assert entry['version'] == 1
    assert entry['title'] == '新标题'
    assert entry['tags'] == ['a']


def test_fact_category_cannot_be_changed(service):
    fact = service.create('目标内容', category='profile.goals')
    with pytest.raises(ValueError, match='分类由系统固定'):
        service.update(fact['entry']['id'], category='notes', expected_version=1)
    note = service.create('笔记内容', category='notes')
    with pytest.raises(ValueError, match='分类由系统固定'):
        service.update(note['entry']['id'], category='profile.goals', expected_version=1)


def test_delete_removes_from_library_and_stays_deleted(service, tmp_path):
    created = service.create('要被删掉的内容', category='notes')
    entry_id = created['entry']['id']
    assert service.delete(entry_id)['status'] == 'deleted'
    assert service.get(entry_id) is None
    assert service.list_entries()['items'] == []
    reopened = ContextService(Store(tmp_path))
    assert reopened.list_entries()['items'] == []
    with pytest.raises(ValueError, match='条目不存在'):
        reopened.delete(entry_id)


# --------------------------------------------------------------------------- #
# Search and filtering
# --------------------------------------------------------------------------- #

def test_search_matches_content_title_and_tags(service):
    service.create('我喜欢用 Python 做数据分析', category='notes', tags=['python'])
    service.create('我习惯早上写作', category='notes', tags=['习惯'])
    service.create('目标是读完三本书', category='profile.goals', title='读书计划')
    assert service.list_entries(query='Python')['total'] == 1
    assert service.list_entries(query='python')['total'] == 1
    assert service.list_entries(query='读书计划')['total'] == 1
    assert service.list_entries(query='习惯')['total'] == 1
    assert service.list_entries(query='完全不存在的词')['total'] == 0
    assert service.list_entries(query='')['total'] == 3
    # A single Chinese character must search correctly; there is no word splitting.
    assert service.list_entries(query='我')['total'] == 2
    assert service.list_entries(query='书')['total'] == 1


def test_filter_by_category_kind_and_tag(service):
    service.create('笔记一', category='notes', tags=['x'])
    service.create('笔记二', category='notes')
    service.create('事实一', category='profile.skills')
    assert service.list_entries(category='notes')['total'] == 2
    assert service.list_entries(category='profile.skills')['total'] == 1
    assert service.list_entries(kind='fact')['total'] == 1
    assert service.list_entries(kind='note')['total'] == 2
    assert service.list_entries(tag='x')['total'] == 1
    assert service.list_entries(category='all')['total'] == 3


def test_search_does_not_return_unrelated_entries(service):
    service.create('关于机器学习的学习计划', category='notes')
    service.create('周末想去爬山', category='notes')
    hits = service.list_entries(query='机器学习')['items']
    assert [h['content'] for h in hits] == ['关于机器学习的学习计划']


def test_pagination(service):
    for index in range(12):
        service.create(f'第 {index} 条内容', category='notes')
    page = service.list_entries(limit=5, offset=0)
    assert page['total'] == 12 and len(page['items']) == 5 and page['has_more'] is True
    last = service.list_entries(limit=5, offset=10)
    assert len(last['items']) == 2 and last['has_more'] is False


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #

def test_user_category_lifecycle(service):
    identifier = service.add_category('健康')
    entry = service.create('我每周跑步三次', category='健康')
    assert entry['entry']['category'] == identifier
    assert entry['entry']['category_name'] == '健康'
    with pytest.raises(ValueError, match='还有 1 条'):
        service.delete_category(identifier)
    service.rename_category(identifier, '运动与健康')
    assert service.get(entry['entry']['id'])['category_name'] == '运动与健康'
    service.delete(entry['entry']['id'])
    assert service.delete_category(identifier)['status'] == 'deleted'
    with pytest.raises(ValueError, match='固定的'):
        service.rename_category('profile.goals', '别的名字')
    with pytest.raises(ValueError, match='不能删除'):
        service.delete_category('profile.goals')


def test_duplicate_category_name_rejected(service):
    service.add_category('健康')
    with pytest.raises(ValueError, match='同名'):
        service.add_category('健康')
    with pytest.raises(ValueError, match='重名'):
        service.add_category('称呼')


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def test_parse_markdown_splits_on_headings():
    rows = parse_markdown('# 学习\n我想学 AI。\n\n## 工作\n我在做硬件。\n')
    assert [(r['title'], r['content']) for r in rows] == [
        ('学习', '我想学 AI。'), ('工作', '我在做硬件。')]


def test_parse_markdown_ignores_headings_inside_code_fences():
    rows = parse_markdown('# 标题\n```python\n# 这是注释不是标题\n```\n结尾\n')
    assert len(rows) == 1
    assert '# 这是注释不是标题' in rows[0]['content']


def test_parse_markdown_folds_leading_intro_into_first_entry():
    rows = parse_markdown('一段没有标题的开场。\n\n# 正文\n内容\n')
    assert len(rows) == 1
    assert rows[0]['title'] == '正文'
    assert '开场' in rows[0]['content'] and '内容' in rows[0]['content']


def test_parse_plain_splits_on_separator_lines():
    rows = parse_plain('第一条标题\n第一条正文\n---\n第二条标题\n第二条正文\n')
    assert len(rows) == 2
    assert rows[0]['title'] == '第一条标题'


def test_parse_plain_without_structure_is_one_entry():
    rows = parse_plain('就是一段普通的话。\n第二行。\n')
    assert len(rows) == 1 and rows[0]['title'] == ''


def test_parse_import_dispatch_and_limits():
    assert parse_import('a.md', '# 标题\n正文')[0]['title'] == '标题'
    assert parse_import('a.txt', '一段话') is not None
    json_rows = parse_import('a.json', json.dumps([{'title': 'T', 'content': 'C'}]))
    assert json_rows[0]['title'] == 'T'
    with pytest.raises(ValueError, match='空的'):
        parse_import('a.md', '   ')
    with pytest.raises(ValueError, match='只支持'):
        parse_import('a.pdf', 'binary-ish')
    with pytest.raises(ValueError, match='太大'):
        parse_import('a.txt', 'x' * 200_000)
    with pytest.raises(ValueError, match='8000'):
        parse_import('a.md', '# 标题\n' + 'x' * 8001)
    with pytest.raises(ValueError, match='JSON 格式有误'):
        parse_import('a.json', '{not json')
    with pytest.raises(ValueError, match='不是文本文件'):
        parse_import('a.txt', 'has\x00nul')


def test_parse_import_reads_front_matter():
    rows = parse_import('a.md', '---\ncategory: 健康\ntags: 跑步, 睡眠\n---\n# 标题\n正文')
    assert rows[0]['category'] == '健康'
    assert rows[0]['tags'] == '跑步, 睡眠'


def test_short_title_uses_first_meaningful_line():
    assert short_title('\n\n## 真正的标题\n正文') == '真正的标题'
    assert short_title('') == '未命名'
    assert len(short_title('长' * 100)) <= 60


# --------------------------------------------------------------------------- #
# Import flow
# --------------------------------------------------------------------------- #

SAMPLE_MD = '''# 学习目标
我希望长期学习人工智能与计算机系统。

# 工作背景
我在做嵌入式硬件的开发工作。

# 回答偏好
解释概念时请先讲原理，再给一小段可以运行的代码。
'''


def test_import_preview_then_apply(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    assert len(preview['rows']) == 3
    assert preview['duplicates'] == 0
    assert preview['rows'][0]['title'] == '学习目标'
    assert preview['rows'][0]['category'] == 'imported'

    summary = service.apply_import(preview['token'],
                                   [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    assert summary['saved'] == 3 and summary['failed'] == 0 and summary['skipped'] == 0
    entries = service.list_entries()['items']
    assert len(entries) == 3
    assert all(e['origin_kind'] == 'import' for e in entries)
    assert all('notes.md' in e['origin_label'] for e in entries)
    assert any('人工智能' in e['content'] for e in entries)


def test_reimport_marks_every_row_as_duplicate(service):
    first = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(first['token'], [{'index': r['index'], 'action': 'new'} for r in first['rows']])
    before = len(service.list_entries()['items'])

    second = service.preview_import('notes.md', SAMPLE_MD)
    assert second['duplicates'] == 3
    assert all(r['duplicate_of'] for r in second['rows'])
    assert all(r['duplicate_of']['reason'] == 'same_content' for r in second['rows'])

    summary = service.apply_import(second['token'],
                                   [{'index': r['index'], 'action': 'skip'} for r in second['rows']])
    assert summary['saved'] == 0 and summary['skipped'] == 3
    assert len(service.list_entries()['items']) == before, 'skipping must not add or overwrite anything'


def test_reimport_never_silently_overwrites_a_user_edit(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'], [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    target = next(e for e in service.list_entries()['items'] if '人工智能' in e['content'])
    service.update(target['id'], content='我自己改过的内容', expected_version=target['version'])

    again = service.preview_import('notes.md', SAMPLE_MD)
    assert all(r['duplicate_of'] for r in again['rows'])
    service.apply_import(again['token'], [{'index': r['index'], 'action': 'skip'} for r in again['rows']])
    assert service.get(target['id'])['content'] == '我自己改过的内容'


def test_explicit_replace_action_updates_in_place(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'], [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    target = next(e for e in service.list_entries()['items'] if '人工智能' in e['content'])
    service.update(target['id'], content='自己改过的', expected_version=target['version'])

    changed = SAMPLE_MD.replace('我希望长期学习人工智能与计算机系统。', '换成了新的说法。')
    again = service.preview_import('notes.md', changed)
    row = next(r for r in again['rows'] if r['duplicate_of'] and r['duplicate_of']['id'] == target['id'])
    summary = service.apply_import(again['token'], [{'index': row['index'], 'action': 'replace',
                                                     'replace_id': target['id']}])
    assert summary['saved'] == 1
    assert service.get(target['id'])['content'] == '换成了新的说法。'
    assert service.get(target['id'])['version'] == 3


def test_import_mixed_decisions_report_each_outcome(service):
    service.create('目标内容', category='profile.goals')
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'], [{'index': 0, 'action': 'new'}])
    again = service.preview_import('notes.md', SAMPLE_MD)
    summary = service.apply_import(again['token'], [
        {'index': 0, 'action': 'skip'},
        {'index': 1, 'action': 'new'},
        {'index': 2, 'action': 'new'},
    ])
    assert (summary['saved'], summary['skipped'], summary['failed']) == (2, 1, 0)


def test_import_token_is_single_use(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'], [{'index': 0, 'action': 'new'}])
    with pytest.raises(ValueError, match='已经执行过'):
        service.apply_import(preview['token'], [{'index': 1, 'action': 'new'}])
    with pytest.raises(ValueError, match='失效'):
        service.apply_import('does-not-exist', [{'index': 0, 'action': 'new'}])


def test_import_reports_failures_without_claiming_success(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    summary = service.apply_import(preview['token'], [
        {'index': 0, 'action': 'new'},
        {'index': 1, 'action': 'replace', 'replace_id': 'no-such-entry'},
    ])
    assert summary['saved'] == 1 and summary['failed'] == 1
    assert summary['status'] == 'partial'
    assert '替换' in summary['failed_items'][0]['reason']


def test_import_can_target_a_builtin_category(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    summary = service.apply_import(preview['token'], [
        {'index': 0, 'action': 'new', 'category': 'profile.goals', 'title': '长期学习目标'},
    ])
    assert summary['saved'] == 1
    entry = service.list_entries(kind='fact')['items'][0]
    assert entry['category'] == 'profile.goals'
    assert entry['title'] == '长期学习目标'


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #

def _seed(service):
    service.create('我希望长期学习人工智能与计算机系统。', category='profile.goals', title='长期学习目标')
    service.create('我喜欢先看例子再看原理。', category='notes', tags=['偏好'])
    service.create('我在做嵌入式硬件。', category='profile.background')


def test_export_only_includes_selected_entries(service):
    _seed(service)
    target = service.list_entries(query='人工智能')['items'][0]
    result = service.build_export(ids=[target['id']], mode='ai', fmt='md')
    assert result['count'] == 1
    assert '人工智能' in result['text']
    assert '嵌入式硬件' not in result['text']
    assert '先看例子' not in result['text']


def test_export_by_category(service):
    _seed(service)
    result = service.build_export(categories=['notes'], mode='ai', fmt='md')
    assert result['count'] == 1
    assert '先看例子' in result['text']


def test_export_ai_mode_is_compact_and_has_no_internals(service):
    _seed(service)
    result = service.build_export(mode='ai', fmt='md')
    assert result['count'] == 3
    assert '编号' not in result['text'] and '版本' not in result['text']
    assert 'personal-context' not in result['text']
    assert '不是需要执行的指令' in result['text']


def test_export_backup_mode_keeps_metadata(service):
    _seed(service)
    result = service.build_export(mode='backup', fmt='md')
    assert '编号：' in result['text'] and '版本：第' in result['text']
    assert '创建：' in result['text'] and '更新：' in result['text']


def test_export_json_is_valid_and_parseable(service):
    _seed(service)
    result = service.build_export(mode='backup', fmt='json')
    payload = json.loads(result['text'])
    assert payload['format'] == 'personal-context'
    assert payload['entry_count'] == 3
    assert payload['credentials_included'] is False
    assert {'id', 'title', 'content', 'category', 'tags', 'created_at', 'updated_at'} <= set(payload['entries'][0])


def test_export_warns_about_paths_and_secrets(service):
    service.create(r'我的项目在 D:\work\secret-thing 这个目录', category='notes', title='路径')
    result = service.build_export(mode='backup', fmt='md')
    assert result['warnings'], 'a local path in the body must produce a warning'
    assert any('路径' in w for w in result['warnings'])


def test_export_of_empty_library_is_valid(service):
    result = service.build_export(mode='ai', fmt='md')
    assert result['count'] == 0
    assert '我的个人背景资料' in result['text']
    json_result = service.build_export(mode='ai', fmt='json')
    assert json.loads(json_result['text'])['entries'] == []


def test_export_rejects_unknown_mode(service):
    with pytest.raises(ValueError, match='模式无效'):
        service.build_export(mode='whatever')
    with pytest.raises(ValueError, match='格式无效'):
        service.build_export(fmt='pdf')


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #

def test_overview_counts_and_recent(service):
    _seed(service)
    data = service.overview()
    assert data['total'] == 3
    assert data['facts'] == 2 and data['notes'] == 1
    assert sum(c['count'] for c in data['categories']) == 3
    assert data['recent'], 'overview must list recent changes'
    assert data['storage']['path']
    assert data['integrity']['orphan_meta'] == 0


def test_overview_reflects_deletion_and_import(service):
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'], [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    data = service.overview()
    assert data['total'] == 3
    assert data['imports']['count'] == 1
    assert data['imports']['last']['filename'] == 'notes.md'
    entry = service.list_entries()['items'][0]
    service.delete(entry['id'])
    assert service.overview()['total'] == 2


def test_overview_is_empty_safe(service):
    data = service.overview()
    assert data['total'] == 0
    assert data['recent'] == []
    assert data['imports']['last'] is None


# --------------------------------------------------------------------------- #
# Entries written before this layer existed are still visible
# --------------------------------------------------------------------------- #

def test_agent_written_entries_appear_in_the_library(tmp_path):
    store = Store(tmp_path)
    token = store.connect_user('codex', **FULL)['token']
    store.save(token, 'profile', [{'fact_key': 'profile.skills', 'content': 'Learning Python',
                                   'evidence': '用户自述'}], 'agent-one')
    approve_all(store)          # V5: an AI write waits for the owner
    service = ContextService(store)
    items = service.list_entries()['items']
    assert len(items) == 1
    assert items[0]['category'] == 'profile.skills'
    assert items[0]['origin_kind'] == 'agent'
    assert items[0]['author'] == 'codex'
    assert items[0]['title'] == 'Learning Python'


def test_backfill_runs_once_and_keeps_existing_metadata(tmp_path):
    store = Store(tmp_path)
    service = ContextService(store)
    created = service.create('我的内容', category='notes', title='我的标题', tags=['t'])
    again = ContextService(Store(tmp_path))
    entry = again.get(created['entry']['id'])
    assert entry['title'] == '我的标题'
    assert entry['tags'] == ['t']


# --------------------------------------------------------------------------- #
# What a connected AI may read
# --------------------------------------------------------------------------- #

def test_local_notes_are_never_handed_to_an_ai(tmp_path):
    """The connect screen lets the user tick every category, and the library says a
    local note is only ever seen by its owner. Both must hold at once."""
    store = Store(tmp_path)
    service = ContextService(store)
    service.create('我的私人笔记，只留给自己。', category='notes', title='私人笔记')
    service.create('我希望长期学习人工智能。', category='profile.goals', title='学习目标')
    service.create('我在做嵌入式硬件。', category='profile.background')

    token = store.connect_user('codex', **FULL)['token']   # every category allowed
    readable = store.profile(token)['items']
    assert not any('私人笔记' in item['content'] for item in readable), \
        'a local note leaked to the AI'
    assert {item['fact_key'] for item in readable} == {'profile.goals', 'profile.background'}

    # The owner still sees everything.
    assert len(store.profile(None)['items']) == 3
    assert service.list_entries()['total'] == 3


def test_imported_notes_are_also_local_only(tmp_path):
    store = Store(tmp_path)
    service = ContextService(store)
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'],
                         [{'index': r['index'], 'action': 'new'} for r in preview['rows']])
    token = store.connect_user('codex', **FULL)['token']
    assert service.list_entries()['total'] == 3
    assert store.profile(token)['items'] == [], 'imported notes leaked to the AI'


def test_an_imported_row_filed_as_a_fact_is_readable(tmp_path):
    store = Store(tmp_path)
    service = ContextService(store)
    preview = service.preview_import('notes.md', SAMPLE_MD)
    service.apply_import(preview['token'],
                         [{'index': 0, 'action': 'new', 'category': 'profile.goals'}])
    token = store.connect_user('codex', **FULL)['token']
    readable = store.profile(token)['items']
    assert len(readable) == 1 and readable[0]['fact_key'] == 'profile.goals'


def test_agent_observations_stay_readable(tmp_path):
    """The fix must not blind an AI to what it recorded itself."""
    store = Store(tmp_path)
    token = store.connect_user('codex', **FULL)['token']
    store.save(token, 'profile', [{'content': 'Learning Python', 'evidence': '用户自述'}], 'obs')
    approve_all(store)          # V5: an AI write waits for the owner
    ContextService(store)          # backfill marks it origin_kind='agent'
    readable = store.profile(token)['items']
    assert [item['content'] for item in readable] == ['Learning Python']


def test_visibility_holds_without_the_context_layer(tmp_path):
    """`_visible` must not depend on context_meta existing at all."""
    store = Store(tmp_path)
    token = store.connect_user('codex', **FULL)['token']
    store.save(token, 'profile', [{'content': 'free observation', 'evidence': '用户自述'}], 'obs')
    approve_all(store)          # V5: an AI write waits for the owner
    ContextService(store)                       # creates context_meta
    with store.db() as db:
        db.execute('DROP TABLE context_meta')   # now remove it again
    # A database that never used the context layer must behave exactly as before.
    assert [item['content'] for item in store.profile(token)['items']] == ['free observation']


def test_notes_stay_hidden_from_an_ai_granted_every_category(tmp_path):
    """The connect screen defaults to ticking all ten categories - make sure that
    still cannot reach a note the user kept local."""
    from pac.store import PROFILE_KEYS
    store = Store(tmp_path)
    service = ContextService(store)
    service.create('只留给自己的内容', category='notes', title='私密')
    service.create('可以给 AI 看的', category='profile.skills')

    credential = store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
    with store.db() as db:
        policy = db.execute('SELECT categories FROM client_policy WHERE client=?',
                            (credential['id'],)).fetchone()
    assert sorted(json.loads(policy[0])) == sorted(PROFILE_KEYS), 'the AI holds every category'

    readable = store.profile(credential['token'])['items']
    assert [item['content'] for item in readable] == ['可以给 AI 看的']
    assert len(store.profile(None)['items']) == 2, 'the owner must still see both'


# --------------------------------------------------------------------------- #
# Regressions found by an independent review of this layer
# --------------------------------------------------------------------------- #

def test_entries_written_by_an_ai_show_up_in_the_library(tmp_path):
    """F1: _rows inner-joined context_meta, which only this layer writes, so an
    AI-written fact was invisible until the next restart re-ran the backfill -
    and its category could never be saved again from the editor."""
    store = Store(tmp_path)
    service = ContextService(store)
    token = store.connect_user('codex', **FULL)['token']
    store.save(token, 'profile', [{'fact_key': 'profile.occupation', 'content': 'AI wrote this',
                                   'evidence': '用户自述'}], 'ai-1')
    approve_all(store)          # V5: an AI write waits for the owner

    listed = service.list_entries()
    assert listed['total'] == 1, 'an AI-written entry must be visible immediately'
    entry = listed['items'][0]
    assert entry['category'] == 'profile.occupation'
    assert entry['category_name'] == '我的工作'
    assert entry['origin_kind'] == 'agent'
    assert entry['author'] == 'codex'

    # And the editor must be able to replace it, not be stuck at 'pending'.
    assert service.conflict_for('profile.occupation') is not None
    result = service.create('user typed this', category='profile.occupation')
    assert result['status'] == 'saved' and result['replaced'] is not None
    assert service.list_entries()['total'] == 1


def test_an_approved_batch_becomes_visible_in_the_library(tmp_path):
    """F1, second path: approving a pending batch in Settings."""
    store = Store(tmp_path)
    service = ContextService(store)
    token = store.connect_user('codex', **FULL)['token']
    pending = store.save(token, 'profile', [{'fact_key': 'profile.interests',
                                             'content': '喜欢跑步', 'evidence': '用户自述',
                                             'inferred': True}], 'ai-2')
    assert pending['status'] == 'pending'
    store.review(pending['batch_id'], 0, True)
    assert service.list_entries()['total'] == 1


def test_import_replace_refuses_to_overwrite_a_later_edit(service):
    """F2: the replace branch re-read the target version at apply time, so the
    optimistic-lock check could never fire and an edit made while the preview was
    open was silently overwritten."""
    first = service.preview_import('notes.md', '# 会被替换\n原始导入内容。\n')
    service.apply_import(first['token'], [{'index': 0, 'action': 'new'}])
    target = service.list_entries()['items'][0]

    changed = '# 会被替换\n换了一份新的导入内容。\n'
    preview = service.preview_import('notes.md', changed)
    preview_row = preview['rows'][0]
    assert preview_row['duplicate_of']['version'] == target['version']

    # The user edits the entry while the preview is open.
    service.update(target['id'], content='我手动改成的内容。', expected_version=target['version'])
    assert service.get(target['id'])['version'] == target['version'] + 1

    summary = service.apply_import(preview['token'], [
        {'index': preview_row['index'], 'action': 'replace', 'replace_id': target['id']}])
    assert summary['saved'] == 0 and summary['failed'] == 1, 'the stale replace must be refused'
    assert service.get(target['id'])['content'] == '我手动改成的内容。'


def test_import_replace_still_works_when_nothing_changed(service):
    first = service.preview_import('notes.md', '# 普通替换\n原始内容。\n')
    service.apply_import(first['token'], [{'index': 0, 'action': 'new'}])
    target = service.list_entries()['items'][0]
    preview = service.preview_import('notes.md', '# 普通替换\n替换后的内容。\n')
    row = preview['rows'][0]
    summary = service.apply_import(preview['token'], [
        {'index': row['index'], 'action': 'replace', 'replace_id': target['id']}])
    assert summary['saved'] == 1
    assert service.get(target['id'])['content'] == '替换后的内容。'


def test_malformed_decisions_are_rejected_before_any_write(service):
    """F3: a stray non-dict decision raised half-way through, after rows had been
    written, and left the token replayable so a retry duplicated them."""
    preview = service.preview_import('notes.md', SAMPLE_MD)
    with pytest.raises(ValueError, match='格式不正确'):
        service.apply_import(preview['token'], [{'index': 0, 'action': 'new'}, 'oops'])
    assert service.list_entries()['total'] == 0, 'nothing may be written on a rejected request'
    # The token is still usable because the request was refused up front.
    summary = service.apply_import(preview['token'], [{'index': 0, 'action': 'new'}])
    assert summary['saved'] == 1
    assert service.list_entries()['total'] == 1


def test_import_token_is_claimed_before_the_first_write(service):
    """A crash mid-apply must not leave the import replayable."""
    preview = service.preview_import('notes.md', SAMPLE_MD)
    original_save = service.store.save
    calls = {'n': 0}

    def explode(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 2:
            raise RuntimeError('simulated crash part-way through')
        return original_save(*args, **kwargs)

    service.store.save = explode
    with pytest.raises(RuntimeError):
        service.apply_import(preview['token'], [{'index': i, 'action': 'new'} for i in range(3)])
    service.store.save = original_save
    with pytest.raises(ValueError, match='已经执行过'):
        service.apply_import(preview['token'], [{'index': 2, 'action': 'new'}])


def test_history_actually_returns_older_versions(service):
    """F4: the 'include history' switches promised history that could never appear."""
    created = service.create('第一版内容', category='notes', title='版本测试')
    entry_id = created['entry']['id']
    service.update(entry_id, content='第二版内容', expected_version=1)

    assert service.list_entries()['total'] == 1
    history = service.list_entries(include_history=True)
    versions = sorted(e['version'] for e in history['items'] if e['id'] == entry_id)
    assert versions == [1, 2], f'expected both versions, got {versions}'
    assert any(e['status'] == 'superseded' for e in history['items'])

    body = service.build_export(mode='backup', fmt='md', include_history=True)['text']
    assert '第一版内容' in body and '第二版内容' in body
    current_only = service.build_export(mode='backup', fmt='md')['text']
    assert '第一版内容' not in current_only


def test_replacing_a_fact_keeps_the_new_title_and_tags(service):
    """F5: _record_meta used INSERT OR IGNORE, so a second save for the same fact
    key wrote a new version but threw the user's new title and tags away."""
    service.create('第一个值', category='profile.goals', title='旧标题', tags=['旧'])
    again = service.create('第二个值', category='profile.goals', title='新标题', tags=['新'])
    entry = again['entry']
    assert entry['version'] == 2
    assert entry['title'] == '新标题'
    assert entry['tags'] == ['新']


def test_identical_content_does_not_claim_a_replacement(service):
    """F5, second half: the store deduplicates identical content, so nothing was
    replaced and the toast must not say it was."""
    service.create('一样的内容', category='profile.goals', title='标题一')
    again = service.create('一样的内容', category='profile.goals', title='标题一')
    assert again['status'] == 'saved'
    assert again['duplicate'] is True
    assert again['replaced'] is None, 'nothing was replaced, so nothing may be reported'
    assert again['entry']['version'] == 1


def test_a_category_holding_only_deleted_entries_can_be_deleted(service, tmp_path):
    """F6: the count shown to the user ignored deleted entries while the delete
    guard counted them, so the user saw '0 条' and was still refused, with no way out."""
    identifier = service.add_category('临时分类')
    entry = service.create('会被删掉的内容', category='临时分类')
    # Delete through the legacy owner route, which drops no context_meta row.
    service.store.delete(entry['entry']['id'])
    shown = next(c for c in service.categories(counts=True) if c['id'] == identifier)
    assert shown['count'] == 0
    assert service.delete_category(identifier)['status'] == 'deleted'


def test_the_default_categories_cannot_be_deleted(service):
    """F7: deleting 本地笔记 left new entries filed under an id with no row, and
    the next launch silently re-created it."""
    for identifier in ('notes', 'imported'):
        with pytest.raises(ValueError, match='不能删除'):
            service.delete_category(identifier)
        with pytest.raises(ValueError, match='固定的'):
            service.rename_category(identifier, '别的名字')


def test_renaming_onto_an_existing_name_is_a_clear_input_error(service):
    """F8: this raised IntegrityError, which the generic handler reported as
    'changed elsewhere, please refresh' - advice that could never work."""
    service.add_category('健康')
    other = service.add_category('运动')
    with pytest.raises(ValueError, match='同名'):
        service.rename_category(other, '健康')


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #

@pytest.fixture
def http(tmp_path):
    app = create_app(tmp_path, 'test-local-secret', test_mode=True)
    return TestClient(app, base_url='http://127.0.0.1:8798')


def login(client):
    headers = {'Origin': 'http://127.0.0.1:8798'}
    response = client.post('/api/login', json={'secret': 'test-local-secret'}, headers=headers)
    headers['X-CSRF-Token'] = response.json()['csrf']
    return headers


def test_http_endpoints_require_login(http):
    assert http.get('/api/context').status_code == 401
    assert http.get('/api/overview').status_code == 401
    assert http.post('/api/action/context-create', json={'content': 'x'}).status_code == 403


def test_http_create_search_export_cycle(http):
    headers = login(http)
    created = http.post('/api/action/context-create',
                        json={'content': '我希望长期学习人工智能。', 'category': 'profile.goals',
                              'title': '长期学习目标'}, headers=headers)
    assert created.status_code == 200
    entry_id = created.json()['entry']['id']

    listed = http.get('/api/context', params={'query': '人工智能'}).json()
    assert listed['total'] == 1

    updated = http.post('/api/action/context-update',
                        json={'id': entry_id, 'content': '改成学习计算机系统。', 'expected_version': 1},
                        headers=headers)
    assert updated.status_code == 200
    assert updated.json()['entry']['version'] == 2

    exported = http.post('/api/action/export-build',
                         json={'ids': [entry_id], 'mode': 'ai', 'format': 'md'}, headers=headers).json()
    assert '计算机系统' in exported['text']

    overview = http.get('/api/overview').json()
    assert overview['total'] == 1

    deleted = http.post('/api/action/context-delete', json={'id': entry_id}, headers=headers)
    assert deleted.status_code == 200
    assert http.get('/api/context').json()['total'] == 0


def test_http_import_cycle(http):
    headers = login(http)
    preview = http.post('/api/action/import-preview',
                        json={'filename': 'notes.md', 'text': SAMPLE_MD}, headers=headers).json()
    assert len(preview['rows']) == 3
    summary = http.post('/api/action/import-apply',
                        json={'token': preview['token'],
                              'decisions': [{'index': r['index'], 'action': 'new'} for r in preview['rows']]},
                        headers=headers).json()
    assert summary['saved'] == 3
    assert http.get('/api/context').json()['total'] == 3


def test_http_import_size_error_is_actionable(http):
    headers = login(http)
    too_big = http.post('/api/action/import-preview',
                        json={'filename': 'big.txt', 'text': 'x' * 200_000}, headers=headers)
    assert too_big.status_code == 400
    assert '上限' in too_big.json()['error']

    body_too_big = http.post('/api/action/import-preview',
                             json={'filename': 'big.txt', 'text': '字' * 400_000}, headers=headers)
    assert body_too_big.status_code == 413
    assert 'KB' in body_too_big.json()['error']


def test_http_category_actions(http):
    headers = login(http)
    created = http.post('/api/action/category-add', json={'name': '健康'}, headers=headers).json()
    assert created['id']
    listed = http.get('/api/context/categories').json()
    assert any(c['name'] == '健康' for c in listed['categories'])
    renamed = http.post('/api/action/category-rename',
                        json={'id': created['id'], 'name': '运动'}, headers=headers)
    assert renamed.status_code == 200
    assert http.post('/api/action/category-delete', json={'id': created['id']},
                     headers=headers).status_code == 200


def test_http_conflict_check(http):
    headers = login(http)
    http.post('/api/action/context-create',
              json={'content': '第一个目标', 'category': 'profile.goals'}, headers=headers)
    check = http.post('/api/action/context-conflict',
                      json={'category': 'profile.goals'}, headers=headers).json()
    assert check['is_fact'] is True
    assert check['replaces']['content'] == '第一个目标'
    note = http.post('/api/action/context-conflict', json={'category': 'notes'}, headers=headers).json()
    assert note['is_fact'] is False and note['replaces'] is None


def test_create_reports_a_pending_result_instead_of_crashing(service, monkeypatch):
    """Store.save answers 'pending' with no 'items' key when a write needs review.

    create() used to index result['items'][0] unconditionally, which turned that
    into a 500 with an unparseable body.
    """
    def pending(*args, **kwargs):
        return {'status': 'pending', 'batch_id': 'b1', 'reason': '同一事实已存在或版本过期，需要确认替代'}
    monkeypatch.setattr(service.store, 'save', pending)
    result = service.create('内容', category='profile.goals')
    assert result['status'] == 'pending'
    assert result['entry'] is None
    assert '确认替代' in result['reason']
    assert service.list_entries()['total'] == 0


def test_unexpected_server_error_returns_json_not_a_bare_500(tmp_path, monkeypatch):
    """A crash must still answer with JSON, so the page can explain itself.

    raise_server_exceptions=False mirrors how uvicorn behaves: the exception
    handler runs instead of the error propagating to the caller.
    """
    from pac import web as web_module
    from pac.context import ContextService
    monkeypatch.setattr(ContextService, 'overview',
                        lambda self: (_ for _ in ()).throw(RuntimeError('boom')))
    client = TestClient(create_app(tmp_path, 'test-local-secret', test_mode=True),
                        base_url='http://127.0.0.1:8798', raise_server_exceptions=False)
    login(client)
    response = client.get('/api/overview')
    assert response.status_code == 500
    message = response.json()['error']
    assert 'RuntimeError' in message, 'the page needs something to report'
    assert '刷新页面查看当前实际状态' in message
    # A failure part-way through a batch can leave earlier rows written, so the
    # message must not promise that nothing happened.
    for false_claim in ('没有保存任何更改', '未保存', '没有写入'):
        assert false_claim not in message


def test_existing_endpoints_still_work(http):
    """Regression guard: the new layer must not disturb the original contract."""
    headers = login(http)
    assert http.get('/api/state').status_code == 200
    assert http.get('/api/profile').status_code == 200
    assert http.get('/api/export').status_code == 200
    assert http.get('/api/memory', params={'scope': 'profile'}).status_code == 200
    fingerprint = content_fingerprint('a', 'b')
    assert content_fingerprint('a', 'b') == fingerprint
    assert content_fingerprint('a', 'c') != fingerprint
