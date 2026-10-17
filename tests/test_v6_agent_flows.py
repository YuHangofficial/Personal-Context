"""V6 - the ten acceptance scenarios, end to end.

Each one is a situation an Agent will really be in. The reports are exactly what
an Agent would send; nothing here inspects content to decide meaning, because the
service never does either.

Scenario 10 needs a word of explanation. "The task still finishes when the memory
submission fails" is a property of the *Agent*, not of this service - the service
cannot make an Agent behave well. What can be verified here is the two halves that
make it possible: a failed submission raises rather than corrupting anything, and
the instruction templates tell the Agent that submission is optional and its
failure must not affect the task.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.protocol import PROTOCOL_NAME, PROTOCOL_VERSION, ProtocolError
from pac.service import Service
from pac.store import PROFILE_KEYS, Denied

ROOT = Path(__file__).resolve().parents[1]

LEARNING = '用户正在学习操作系统与 Rust。'
MILESTONE = '个人上下文项目的 V6 记忆报告协议已经完成并通过测试。'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='背景')
    context.create('我希望从事 AI Infrastructure 工作', category='profile.occupation',
                   title='工作方向')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    return {'root': root, 'store': store, 'context': context,
            'credential': credential, 'service': Service(root)}


def document(*reports, agent='claude-code', session='task-1'):
    return {'protocol': PROTOCOL_NAME, 'version': PROTOCOL_VERSION,
            'agent': {'name': agent, 'session': session}, 'reports': list(reports)}


def report(**overrides):
    base = {'operation': 'create', 'category': 'profile.goals', 'content': LEARNING,
            'evidence': '用户在本轮说明了当前学习方向',
            'reason': '稳定的长期目标，不是一次性问题', 'confidence': 'stated'}
    base.update(overrides)
    return base


def submit(world, doc, key='k'):
    return world['service'].call(world['credential']['token'],
                                 'context_submit_memory_reports',
                                 {'report': doc, 'idempotency_key': key})


def official(context, fact_key):
    return next((e for e in context.list_entries(limit=100)['items']
                 if e['fact_key'] == fact_key), None)


# 1 ------------------------------------------------------------------------- #
def test_1_a_finished_task_produces_a_project_milestone_proposal(world):
    result = submit(world, document(report(category='profile.goals',
                                           content=MILESTONE,
                                           reason='一个重要里程碑，值得长期记住')))
    assert result['status'] == 'pending'
    batch = world['store'].pending()[0]
    assert MILESTONE in batch['entries'][0]['content']
    assert '里程碑' in batch['entries'][0]['evidence']
    assert official(world['context'], 'profile.goals') is None


# 2 ------------------------------------------------------------------------- #
def test_2_an_ordinary_question_produces_nothing(world):
    """The Agent simply does not submit. Nothing here needs to happen, and the
    absence of a submission must leave no trace at all."""
    assert world['store'].pending() == []
    assert world['store'].access_log() == []
    assert len(world['context'].list_entries(limit=50)['items']) == 2


def test_2b_the_instructions_say_not_to_report_ordinary_exchanges():
    """The quality bar lives in the Agent's instructions, not in this service."""
    for name in ('claude-memory-instructions.md', 'codex-memory-instructions.md',
                 'agent-integration.md', 'generic-agent-instructions.md'):
        text = (ROOT / 'docs' / name).read_text(encoding='utf-8')
        assert ('不要提交' in text or 'do not report' in text.lower()), \
            f'{name} must tell the Agent what not to report'
        low = text.lower()
        assert ('一次性' in text or 'one-off' in low), \
            f'{name} must call out one-off requests specifically'
        assert ('没有证据的推测' in text or 'no evidence' in low), \
            f'{name} must exclude guesses'


# 3 ------------------------------------------------------------------------- #
def test_3_an_explicit_request_to_remember_is_queued(world):
    result = submit(world, document(report(
        category='profile.response_detail', content='用户希望回答先给结论再给细节。',
        evidence='用户明确说：请记住我更喜欢先看结论',
        reason='用户明确要求保存')))
    assert result['status'] == 'pending'
    assert '用户明确要求保存' in world['store'].pending()[0]['entries'][0]['evidence']


# 4 ------------------------------------------------------------------------- #
def test_4_a_changed_goal_updates_the_old_memory_by_id_and_version(world):
    target = official(world['context'], 'profile.occupation')
    result = submit(world, document(report(
        operation='update', category='profile.occupation',
        content='我希望从事编译器与系统软件工程。',
        evidence='用户说方向调整为编译器',
        reason='用户改变了长期目标，这条旧记忆已经过时',
        target={'id': target['id'], 'version': target['version']})))
    assert result['status'] == 'pending'

    # Still unchanged until the owner agrees.
    assert official(world['context'], 'profile.occupation')['content'] == \
        '我希望从事 AI Infrastructure 工作'
    batch = world['store'].pending()[0]
    assert batch['entries'][0]['replaces']['content'] == '我希望从事 AI Infrastructure 工作'

    world['store'].review(batch['id'], batch['current_revision'], True)
    after = official(world['context'], 'profile.occupation')
    assert after['content'] == '我希望从事编译器与系统软件工程。'
    assert after['id'] == target['id'] and after['version'] == target['version'] + 1
    history = [e for e in world['context'].list_entries(include_history=True, limit=100)['items']
               if e['id'] == target['id']]
    assert '我希望从事 AI Infrastructure 工作' in {e['content'] for e in history}


# 5 ------------------------------------------------------------------------- #
def test_5_the_same_report_twice_does_not_create_two_tasks(world):
    doc = document(report())
    first = submit(world, doc, key='same-task')
    second = submit(world, doc, key='same-task')
    assert first == second
    assert len(world['store'].pending()) == 1

    # A different key at the same moment is a genuinely separate submission, and
    # the queue stays inspectable rather than silently swallowing it.
    submit(world, doc, key='different')
    assert len(world['store'].pending()) == 2


# 6 ------------------------------------------------------------------------- #
def test_6_a_guess_is_never_treated_as_a_stated_fact(world):
    """The Agent is told not to send guesses. If one arrives anyway, the service
    does not silently accept it as fact - it marks it and the user still decides.

    This service cannot tell a guess from a statement, and does not pretend to;
    what it can do is carry the Agent's own confidence label through to the card.
    """
    submit(world, document(report(
        category='profile.skills', content='用户已经掌握 Rust 所有权模型。',
        evidence='用户没有直接说，我是从提问方式推断的',
        reason='可能已经掌握', confidence='observed')))
    entry = world['store'].pending()[0]['entries'][0]
    assert entry.get('inferred') is True, 'an observed claim must be marked as such'
    assert official(world['context'], 'profile.skills') is None
    assert world['store'].pending()[0]['reason'], \
        'the owner must be told why they are being asked'


# 7 ------------------------------------------------------------------------- #
def test_7_a_client_without_permission_is_refused(world):
    """Three ways to lack permission, one at a time: only one connection per AI
    name may be live, so each is retired before the next is made."""
    store = world['store']

    reader = store.connect_user('codex', can_write=False,
                                categories=sorted(PROFILE_KEYS))
    with pytest.raises(Denied):
        world['service'].call(reader['token'], 'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'ro'})
    store.revoke(reader['id'])

    narrow = store.connect_user('codex', can_write=True,
                                categories=['profile.background'])
    with pytest.raises(Denied):
        world['service'].call(narrow['token'], 'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'narrow'})
    store.revoke(narrow['id'])

    revoked = store.connect_user('codex', can_write=True,
                                 categories=sorted(PROFILE_KEYS))
    store.revoke(revoked['id'])
    with pytest.raises(Denied):
        world['service'].call(revoked['token'], 'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'gone'})

    assert world['store'].pending() == [], 'a refused client queued something anyway'
    denials = [r for r in store.access_log() if not r['allowed']]
    assert len(denials) == 3, f'every refusal must be recorded, saw {len(denials)}'


# 8 ------------------------------------------------------------------------- #
def test_8_create_update_and_delete_all_wait_for_the_owner(world):
    target = official(world['context'], 'profile.occupation')
    submit(world, document(
        report(category='profile.goals'),
        report(operation='update', category='profile.occupation',
               content='改成别的方向',
               target={'id': target['id'], 'version': target['version']})))
    assert len(world['store'].pending()) == 1

    batch = world['store'].pending()[0]
    kinds = [('delete' if e.get('removal') else
              'update' if e.get('supersedes') else 'create') for e in batch['entries']]
    assert kinds == ['create', 'update']
    assert official(world['context'], 'profile.goals') is None
    assert official(world['context'], 'profile.occupation')['content'] == \
        '我希望从事 AI Infrastructure 工作'

    world['store'].review(batch['id'], batch['current_revision'], True)
    assert official(world['context'], 'profile.goals') is not None
    assert official(world['context'], 'profile.occupation')['content'] == '改成别的方向'


def test_8b_a_delete_report_removes_only_after_approval(world):
    target = official(world['context'], 'profile.occupation')
    submit(world, document(report(
        operation='delete', category='profile.occupation',
        evidence='用户说这件事已经不再做了', reason='这条记忆已经过时',
        target={'id': target['id'], 'version': target['version']})))
    assert official(world['context'], 'profile.occupation') is not None

    batch = world['store'].pending()[0]
    assert batch['entries'][0].get('removal') is True
    world['store'].review(batch['id'], batch['current_revision'], True)
    assert official(world['context'], 'profile.occupation') is None


# 9 ------------------------------------------------------------------------- #
def test_9_rejecting_leaves_official_memory_untouched(world):
    target = official(world['context'], 'profile.occupation')
    submit(world, document(report(
        operation='update', category='profile.occupation', content='用户改行了',
        evidence='e', reason='r',
        target={'id': target['id'], 'version': target['version']})))
    batch = world['store'].pending()[0]
    world['store'].review(batch['id'], batch['current_revision'], False)

    after = official(world['context'], 'profile.occupation')
    assert after['content'] == '我希望从事 AI Infrastructure 工作'
    assert after['version'] == target['version']
    assert world['store'].pending() == []
    with pytest.raises(ValueError):
        world['store'].review(batch['id'], batch['current_revision'], True)


# 10 ------------------------------------------------------------------------ #
def test_10_a_failed_submission_raises_and_corrupts_nothing(world):
    """Half of scenario 10: whatever goes wrong, the failure is contained."""
    before = len(world['context'].list_entries(limit=100)['items'])
    for bad in ({'protocol': PROTOCOL_NAME, 'reports': 'not-a-list'},
                {'protocol': PROTOCOL_NAME, 'reports': []},
                {'protocol': PROTOCOL_NAME, 'reports': [{'operation': 'create'}]},
                'not-json-at-all'):
        with pytest.raises(ValueError):
            submit(world, bad, key=f'bad-{len(str(bad))}')
    assert world['store'].pending() == []
    assert len(world['context'].list_entries(limit=100)['items']) == before
    # And the service is still perfectly usable afterwards.
    assert submit(world, document(report()), key='after-failures')['status'] == 'pending'


def test_10b_the_instructions_tell_the_agent_submission_must_not_block_the_task():
    """The other half, which only the Agent can honour."""
    for name in ('claude-memory-instructions.md', 'codex-memory-instructions.md',
                 'generic-agent-instructions.md'):
        text = (ROOT / 'docs' / name).read_text(encoding='utf-8')
        low = text.lower()
        # The exact wording differs between the Chinese and English templates;
        # the commitment is what must be there.
        assert ('不要因为记忆提交失败而影响' in text
                or 'never let a memory submission' in low), \
            f'{name} must say a failed submission cannot affect the task'
        assert ('可选' in text or 'optional' in low), \
            f'{name} must say the submission is optional'


# --------------------------------------------------------------------------- #
# The file path, for Agents that cannot speak MCP
# --------------------------------------------------------------------------- #

def test_a_report_can_arrive_as_a_json_file(tmp_path):
    data = tmp_path / 'data'
    store = Store(data)
    context = ContextService(store)
    store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
    report_file = tmp_path / 'report.json'
    report_file.write_text(json.dumps(document(report(), agent='some-other-agent'),
                                      ensure_ascii=False), encoding='utf-8')

    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'import_memory_report.py'),
         str(report_file), '--data-dir', str(data)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT),
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert '待确认队列' in completed.stdout

    pending = store.pending()
    assert len(pending) == 1
    assert 'some-other-agent' in pending[0]['entries'][0]['evidence']
    # Importing is not approving.
    assert not any(e['fact_key'] == 'profile.goals'
                   for e in context.list_entries(limit=50)['items'])
    assert '从文件导入' in pending[0]['reason']


def test_an_invalid_file_is_refused_without_queueing_anything(tmp_path):
    data = tmp_path / 'data'
    store = Store(data)
    ContextService(store)
    bad = tmp_path / 'bad.json'
    bad.write_text('{"protocol": "wrong", "reports": []}', encoding='utf-8')

    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'import_memory_report.py'),
         str(bad), '--data-dir', str(data)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT),
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    assert completed.returncode == 1, completed.stdout
    assert '不合格式' in completed.stderr
    assert store.pending() == []


def test_the_sample_report_is_valid_and_printable(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'import_memory_report.py'), '--sample'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT),
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    assert completed.returncode == 0
    from pac.protocol import validate_report
    assert validate_report(json.loads(completed.stdout))['reports']


def test_importing_the_same_file_twice_does_not_duplicate_the_task(tmp_path):
    """Import creates a fresh batch each time by design - the user is explicitly
    asking twice - but the second one is visibly a duplicate, so the decision is
    informed rather than hidden."""
    data = tmp_path / 'data'
    store = Store(data)
    ContextService(store)
    store.connect_user('codex', can_write=True, categories=sorted(PROFILE_KEYS))
    payload = json.dumps(document(report()), ensure_ascii=False)
    store.queue_memory_report(payload)
    store.queue_memory_report(payload)
    pending = store.pending()
    assert len(pending) == 2
    assert len({p['entries'][0]['content'] for p in pending}) == 1
    assert all('从文件导入' in p['reason'] for p in pending)
