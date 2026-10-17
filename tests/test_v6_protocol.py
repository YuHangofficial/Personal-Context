"""V6 - the memory report protocol: format checking, not language understanding.

This layer decides whether a report is *well formed* and *permitted*. It never
reads the content to decide what it means. The tests below pin both halves: that
bad reports are refused with a message the Agent can act on, and that good ones
reach the review queue without ever writing official memory.
"""
from __future__ import annotations

import json

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.protocol import (CONTENT_MAX, EVIDENCE_MAX, MAX_REPORTS, PROTOCOL_NAME,
                          PROTOCOL_VERSION, JSON_SCHEMA, ProtocolError,
                          load_document, sample_document, validate_report)
from pac.service import Service
from pac.store import PROFILE_KEYS, Denied

GOOD = '用户正在学习操作系统与 Rust。'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='背景')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=sorted(PROFILE_KEYS))
    return {'root': root, 'store': store, 'context': context, 'credential': credential,
            'service': Service(root)}


def document(*reports, agent='claude-code', session='s1', version=PROTOCOL_VERSION):
    return {'protocol': PROTOCOL_NAME, 'version': version,
            'agent': {'name': agent, 'session': session},
            'reports': list(reports)}


def report(**overrides):
    base = {'operation': 'create', 'category': 'profile.goals', 'content': GOOD,
            'evidence': '用户在对话里说明了学习方向',
            'reason': '这是长期目标，不是一次性问题', 'confidence': 'stated'}
    base.update(overrides)
    return base


def submit(world, doc, key='r1'):
    return world['service'].call(world['credential']['token'],
                                 'context_submit_memory_reports',
                                 {'report': doc, 'idempotency_key': key})


# --------------------------------------------------------------------------- #
# The schema itself
# --------------------------------------------------------------------------- #

def test_the_published_schema_matches_the_validator():
    """The JSON Schema shipped in the docs must describe the same thing the code
    enforces, or an Agent author following it will still be refused."""
    assert JSON_SCHEMA['properties']['reports']['maxItems'] == MAX_REPORTS
    item = JSON_SCHEMA['properties']['reports']['items']
    assert item['properties']['evidence']['maxLength'] == EVIDENCE_MAX
    assert item['properties']['content']['maxLength'] == CONTENT_MAX
    assert set(item['properties']['operation']['enum']) == {'create', 'update', 'delete'}
    assert item['required'] == ['operation', 'category', 'evidence', 'reason']


def test_the_sample_document_is_valid():
    assert validate_report(sample_document())['reports'][0]['operation'] == 'create'


def test_a_minimal_document_is_accepted():
    clean = validate_report(document(report()))
    assert clean['protocol'] == PROTOCOL_NAME and clean['version'] == PROTOCOL_VERSION
    assert clean['agent']['name'] == 'claude-code'
    assert clean['reports'][0]['inferred'] is False


def test_confidence_observed_is_marked_inferred():
    clean = validate_report(document(report(confidence='observed')))
    assert clean['reports'][0]['inferred'] is True


def test_a_missing_version_is_treated_as_one_but_a_future_one_is_refused():
    without = {'protocol': PROTOCOL_NAME, 'agent': {'name': 'x'}, 'reports': [report()]}
    assert validate_report(without)['version'] == PROTOCOL_VERSION
    with pytest.raises(ProtocolError, match='只支持到'):
        validate_report(document(report(), version=PROTOCOL_VERSION + 1))


@pytest.mark.parametrize('mutate,expected', [
    (lambda d: d.update(protocol='something-else'), 'protocol'),
    (lambda d: d.update(reports=[]), 'reports'),
    (lambda d: d.update(reports=[report()] * (MAX_REPORTS + 1)), 'reports'),
    (lambda d: d.pop('agent'), 'agent'),
    (lambda d: d.update(agent={'name': 'has space'}), 'agent.name'),
    (lambda d: d.update(agent={'name': 'ok', 'extra': 1}), 'agent'),
])
def test_malformed_documents_are_refused_with_the_field_named(mutate, expected):
    doc = document(report())
    mutate(doc)
    with pytest.raises(ProtocolError) as excinfo:
        validate_report(doc)
    assert expected in str(excinfo.value), str(excinfo.value)


@pytest.mark.parametrize('overrides,expected', [
    ({'operation': 'destroy'}, 'operation'),
    ({'operation': None}, 'operation'),
    ({'category': ''}, 'category'),
    # A category may be the user's own words, including spaces - it is a label,
    # not an identifier. Control characters are still refused.
    ({'category': 'bad\x00name'}, 'category'),
    ({'content': ''}, 'content'),
    ({'content': '字' * (CONTENT_MAX + 1)}, 'content'),
    ({'evidence': ''}, 'evidence'),
    ({'evidence': 'x' * (EVIDENCE_MAX + 1)}, 'evidence'),
    ({'reason': ''}, 'reason'),
    ({'confidence': 'maybe'}, 'confidence'),
    ({'observed_at': 'yesterday'}, 'observed_at'),
    ({'observed_at': '2026-01-01T00:00:00'}, '时区'),
    ({'tags': 'not-a-list'}, 'tags'),
    ({'tags': ['x'] * 20}, 'tags'),
    ({'unknown_field': 1}, '未知字段'),
    ({'target': {'id': 'x', 'version': 1}}, 'target'),
])
def test_a_bad_report_names_the_field_and_the_rule(overrides, expected):
    with pytest.raises(ProtocolError) as excinfo:
        validate_report(document(report(**overrides)))
    assert expected in str(excinfo.value), str(excinfo.value)


def test_evidence_is_a_citation_not_a_transcript():
    """The cap is the mechanism that stops a whole conversation being stored."""
    long_evidence = '用户说：' + ('然后我们又聊了别的事情。' * 100)
    with pytest.raises(ProtocolError) as excinfo:
        validate_report(document(report(evidence=long_evidence)))
    assert '概括' in str(excinfo.value)
    assert str(EVIDENCE_MAX) in str(excinfo.value)


def test_credential_shaped_text_is_refused_in_content_and_evidence():
    for field in ('content', 'evidence'):
        with pytest.raises(ProtocolError, match='凭据'):
            validate_report(document(report(**{field: 'token: ghp_abcdefghijklmnopqrstuvwx'})))


def test_update_and_delete_must_say_which_memory():
    for operation in ('update', 'delete'):
        body = {'operation': operation, 'category': 'profile.goals',
                'evidence': 'e', 'reason': 'r'}
        if operation == 'update':
            body['content'] = 'new'
        with pytest.raises(ProtocolError, match='target'):
            validate_report(document(body))


def test_a_delete_report_needs_no_content():
    clean = validate_report(document({'operation': 'delete', 'category': 'profile.goals',
                                      'evidence': 'e', 'reason': 'r',
                                      'target': {'id': 'x', 'version': 2}}))
    assert clean['reports'][0]['content'] == ''


def test_load_document_accepts_a_json_string():
    assert load_document(json.dumps(document(report())))['reports']
    with pytest.raises(ProtocolError, match='JSON 格式有误'):
        load_document('{not json')


# --------------------------------------------------------------------------- #
# Submission
# --------------------------------------------------------------------------- #

def test_a_valid_report_reaches_the_review_queue_and_writes_nothing(world):
    result = submit(world, document(report()))
    assert result['status'] == 'pending'
    assert result['agent'] == 'claude-code' and result['accepted'] == 1
    assert world['store'].pending(), 'the report must be queued'
    assert not any(e['fact_key'] == 'profile.goals'
                   for e in world['context'].list_entries(limit=50)['items']), \
        'a report must never write official memory on its own'


def test_the_source_agent_is_recorded_on_the_proposal(world):
    submit(world, document(report(), agent='codex', session='sess-42'))
    batch = world['store'].pending()[0]
    entry = batch['entries'][0]
    assert 'codex' in entry['evidence'] and 'sess-42' in entry['evidence'], entry['evidence']
    assert '长期目标' in entry['evidence'], 'the reason must travel with it'


def test_a_mixed_batch_is_one_review_card(world):
    target = next(e for e in world['context'].list_entries(limit=50)['items']
                  if e['fact_key'] == 'profile.background')
    result = submit(world, document(
        report(category='profile.goals'),
        report(operation='delete', category='profile.background', target={
            'id': target['id'], 'version': target['version']})))
    assert result['status'] == 'pending'
    assert len(world['store'].pending()) == 1, 'a batch is one decision'
    assert len(world['store'].pending()[0]['entries']) == 2


def test_repeating_a_submission_is_a_retry_not_a_second_task(world):
    first = submit(world, document(report()), key='same')
    second = submit(world, document(report()), key='same')
    assert first == second
    assert len(world['store'].pending()) == 1


def test_a_stale_target_is_refused_before_it_reaches_the_queue(world):
    target = next(e for e in world['context'].list_entries(limit=50)['items']
                  if e['fact_key'] == 'profile.background')
    world['context'].update(target['id'], content='改过了', expected_version=target['version'])
    with pytest.raises(ProtocolError, match='重新读取'):
        submit(world, document(report(operation='update', category='profile.background',
                                      content='Agent 想改成这个',
                                      target={'id': target['id'],
                                              'version': target['version']})))
    assert world['context'].get(target['id'])['content'] == '改过了'
    assert world['store'].pending() == [], \
        'a report built on a stale read must not reach the queue'


def test_a_target_that_does_not_exist_is_refused(world):
    with pytest.raises(ProtocolError, match='找不到这条记忆'):
        submit(world, document(report(operation='update', category='profile.goals',
                                      content='x',
                                      target={'id': 'no-such-id', 'version': 1})))


def test_a_report_into_an_ungranted_category_is_refused(world):
    narrow = world['store'].connect_user('codex', can_write=True,
                                         categories=['profile.background'])
    with pytest.raises(Denied):
        world['service'].call(narrow['token'], 'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'narrow'})
    assert world['store'].pending() == []


def test_a_read_only_agent_cannot_submit(world):
    reader = world['store'].connect_user('codex', can_write=False,
                                         categories=sorted(PROFILE_KEYS))
    with pytest.raises(Denied):
        world['service'].call(reader['token'], 'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'ro'})
    assert world['store'].pending() == []


def test_a_category_display_name_is_understood(world):
    """An Agent may send the label it saw in the UI rather than the key."""
    submit(world, document(report(category='长远想做什么')))
    assert world['store'].pending()[0]['entries'][0]['fact_key'] == 'profile.goals'


def test_a_custom_category_becomes_a_local_note(world):
    submit(world, document(report(category='阅读', content='用户在读《三体》。')))
    entry = world['store'].pending()[0]['entries'][0]
    assert 'fact_key' not in entry or not entry['fact_key']


def test_only_the_declared_arguments_are_accepted(world):
    with pytest.raises(ValueError, match='不支持这些参数'):
        world['service'].call(world['credential']['token'],
                              'context_submit_memory_reports',
                              {'report': document(report()), 'idempotency_key': 'x',
                               'trust_me': True})


def test_the_submission_is_audited(world):
    submit(world, document(report()))
    log = world['store'].access_log()
    assert log[0]['operation'] == 'context_submit_memory_reports'
    assert log[0]['allowed'] is True


def test_the_protocol_module_has_no_model_of_its_own():
    """A structural guard: no LLM, embedding or vector dependency may creep in."""
    # Check what the module *imports*, not prose that happens to mention the
    # thing it is avoiding - the docstring says "no embeddings" on purpose.
    import ast
    path = (__import__('pathlib').Path(__file__).resolve().parents[1]
            / 'pac' / 'protocol.py')
    tree = ast.parse(path.read_text(encoding='utf-8'))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or '').split('.')[0])
    forbidden = {'openai', 'anthropic', 'deepseek', 'transformers', 'requests',
                 'httpx', 'urllib', 'numpy', 'torch', 'faiss', 'chromadb',
                 'sentence_transformers', 'sklearn'}
    assert not (imported & forbidden), \
        f'protocol.py must not import {sorted(imported & forbidden)}'
