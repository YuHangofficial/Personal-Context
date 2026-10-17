"""The memory report protocol: what an Agent sends, and what we do with it.

The guiding constraint is that this module understands *formats*, not language.
It never reads the content of a report to decide what it means - no keywords, no
similarity, no embeddings, no second model. An Agent has already done the
understanding; this layer checks that the report is well formed, that the Agent is
allowed to make it, that the target has not moved, and then hands it to the V5
review queue. Anything that needs judgement about meaning waits for the user.

Protocol shape, version 1::

    {
      "protocol": "personal-context/memory-report",
      "version": 1,
      "agent": {"name": "claude-code", "session": "optional-id"},
      "reports": [
        {"operation": "create" | "update" | "delete",
         "category": "profile.goals" | "notes" | "<custom>",
         "content": "...",              // not used by delete
         "evidence": "...",             // short: see EVIDENCE_MAX
         "reason": "...",               // why the Agent thinks this is worth keeping
         "confidence": "stated" | "observed",
         "observed_at": "ISO-8601 with timezone, optional",
         "tags": ["..."],               // optional
         "target": {"id": "...", "version": 3}}   // required for update/delete
      ]
    }
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .store import PROFILE_KEYS, SECRET

#: Bumped only for a breaking change. A report declaring a higher version is
#: refused rather than guessed at.
PROTOCOL_VERSION = 1
PROTOCOL_NAME = 'personal-context/memory-report'

#: One submission may carry this many reports. The mission asks for a ceiling so a
#: chatty Agent cannot accumulate noise; a task-end report is normally one or two.
MAX_REPORTS = 20
#: Content and evidence stay short on purpose. Evidence is a citation, not a
#: transcript - the full conversation is deliberately never stored.
CONTENT_MAX = 8000
EVIDENCE_MAX = 500
REASON_MAX = 300
SESSION_MAX = 128
TAG_MAX = 10
TAG_LEN = 30

OPERATIONS = ('create', 'update', 'delete')
CONFIDENCE = ('stated', 'observed')
_SLUG = re.compile(r'^[a-zA-Z0-9_.-]{1,64}$')


class ProtocolError(ValueError):
    """A report the caller must fix. The message says which field and why."""


def _require(condition, message):
    if not condition:
        raise ProtocolError(message)


def _text(value, field, maximum, *, required=True):
    if value is None:
        _require(not required, f'{field}：这个字段是必填的')
        return ''
    _require(isinstance(value, str), f'{field}：必须是文本')
    value = value.strip()
    if required:
        _require(bool(value), f'{field}：不能为空')
    _require(len(value) <= maximum,
             f'{field}：最多 {maximum} 字，收到 {len(value)} 字。请概括后再提交')
    return value


def _tags(value):
    if value in (None, ''):
        return []
    _require(isinstance(value, list), 'tags：必须是数组')
    _require(len(value) <= TAG_MAX, f'tags：最多 {TAG_MAX} 个')
    clean = []
    for tag in value:
        _require(isinstance(tag, str) and tag.strip(), 'tags：每一项都必须是非空文本')
        tag = tag.strip()
        _require(len(tag) <= TAG_LEN, f'tags：每个标签最多 {TAG_LEN} 字')
        if tag not in clean:
            clean.append(tag)
    return clean


def _observed_at(value):
    if value in (None, ''):
        return None
    _require(isinstance(value, str), 'observed_at：必须是文本')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ProtocolError('observed_at：需要 ISO-8601 时间，例如 2026-10-11T09:00:00+08:00') from None
    _require(parsed.tzinfo is not None, 'observed_at：必须带时区，否则无法判断先后')
    return value


def validate_report(document):
    """Check a whole submission. Returns a normalised copy.

    Raises ProtocolError with a message an Agent can act on - it names the field,
    the rule, and what to do instead.
    """
    _require(isinstance(document, dict), '整个提交必须是一个 JSON 对象')
    name = document.get('protocol', PROTOCOL_NAME)
    _require(name == PROTOCOL_NAME,
             f'protocol：需要 "{PROTOCOL_NAME}"，收到 {name!r}')
    version = document.get('version', PROTOCOL_VERSION)
    _require(isinstance(version, int) and not isinstance(version, bool),
             'version：必须是整数')
    _require(version <= PROTOCOL_VERSION,
             f'version：这份报告用的是第 {version} 版协议，本服务只支持到 '
             f'第 {PROTOCOL_VERSION} 版。请升级 Agent 指令模板')

    agent = document.get('agent') or {}
    _require(isinstance(agent, dict), 'agent：必须是对象')
    unknown_agent_keys = set(agent) - {'name', 'session', 'model'}
    _require(not unknown_agent_keys,
             f'agent：含未知字段 {sorted(unknown_agent_keys)}')
    agent_name = _text(agent.get('name'), 'agent.name', 64)
    _require(_SLUG.match(agent_name),
             'agent.name：只能包含字母、数字、下划线、点和连字符')
    session = _text(agent.get('session'), 'agent.session', SESSION_MAX, required=False)
    model = _text(agent.get('model'), 'agent.model', 64, required=False)

    reports = document.get('reports')
    _require(isinstance(reports, list), 'reports：必须是数组')
    _require(1 <= len(reports) <= MAX_REPORTS,
             f'reports：每次提交 1 至 {MAX_REPORTS} 条。当前 {len(reports)} 条')

    clean = [normalise_report(item, index) for index, item in enumerate(reports)]
    return {'protocol': PROTOCOL_NAME, 'version': version,
            'agent': {'name': agent_name, 'session': session, 'model': model},
            'reports': clean}


def normalise_report(item, index):
    """Check one report and put it in a predictable shape."""
    where = f'reports[{index}]'
    _require(isinstance(item, dict), f'{where}：必须是对象')
    allowed = {'operation', 'category', 'content', 'evidence', 'reason',
               'confidence', 'observed_at', 'tags', 'target'}
    unknown = set(item) - allowed
    _require(not unknown, f'{where}：含未知字段 {sorted(unknown)}')

    operation = _text(item.get('operation'), f'{where}.operation', 16)
    _require(operation in OPERATIONS,
             f'{where}.operation：只能是 {"/".join(OPERATIONS)}，收到 {operation!r}')

    category = _text(item.get('category'), f'{where}.category', 64)
    # A category is either a built-in key (profile.xxx) or the user's own name for
    # a local note, and those are written in the user's language. Requiring an
    # ASCII slug here would have made every custom category unusable.
    _require(not any(ord(c) < 32 or ord(c) == 127 for c in category),
             f'{where}.category：不能包含控制字符')

    evidence = _text(item.get('evidence'), f'{where}.evidence', EVIDENCE_MAX)
    _require(not SECRET.search(evidence),
             f'{where}.evidence：疑似包含凭据，请移除后重试')
    reason = _text(item.get('reason'), f'{where}.reason', REASON_MAX)

    confidence = item.get('confidence', 'stated')
    _require(confidence in CONFIDENCE,
             f'{where}.confidence：只能是 stated（用户明说）或 observed（你观察到的）')

    target = item.get('target')
    if operation in ('update', 'delete'):
        _require(isinstance(target, dict), f'{where}.target：{operation} 必须指定要改哪一条')
        _require(set(target) <= {'id', 'version'},
                 f'{where}.target：只接受 id 和 version')
        _require(isinstance(target.get('id'), str) and target['id'],
                 f'{where}.target.id：必填')
        _require(type(target.get('version')) is int and target['version'] >= 1,
                 f'{where}.target.version：必须是你读到时的正整数版本号')
        target = {'id': target['id'], 'version': target['version']}
    else:
        _require(target in (None, {}), f'{where}.target：只有 update 和 delete 需要它')
        target = None

    content = ''
    if operation != 'delete':
        content = _text(item.get('content'), f'{where}.content', CONTENT_MAX)
        _require(not SECRET.search(content),
                 f'{where}.content：疑似包含凭据，请移除后重试')

    return {'operation': operation, 'category': category, 'content': content,
            'evidence': evidence, 'reason': reason, 'confidence': confidence,
            'inferred': confidence == 'observed',
            'observed_at': _observed_at(item.get('observed_at')),
            'tags': _tags(item.get('tags')), 'target': target}


# --------------------------------------------------------------------------- #
# Translating a validated submission into the store's write shape
# --------------------------------------------------------------------------- #

def to_entries(reports, fact_key_for_category):
    """Turn validated reports into the entries `Store.save` expects.

    `fact_key_for_category` maps a category to the built-in fact key it stands
    for, or None for a category that is a local note. The caller supplies it so
    this module stays free of database access.
    """
    entries = []
    for report in reports:
        fact_key = fact_key_for_category(report['category'])
        entry = {'content': report['content'],
                 'evidence': report['evidence'] or report['reason']}
        if fact_key:
            entry['fact_key'] = fact_key
        if report['inferred']:
            entry['inferred'] = True
        if report['reason']:
            entry['evidence'] = f"{report['reason']} — {entry['evidence']}"[:EVIDENCE_MAX * 2]
        if report['observed_at']:
            entry['observed_at'] = report['observed_at']
        if report['operation'] == 'delete':
            entry['removal'] = True
            entry['id'] = report['target']['id']
            entry['supersedes'] = report['target']['id']
            entry['expected_version'] = report['target']['version']
            entry['content'] = '（Agent 请求删除这条记忆）'
        elif report['operation'] == 'update':
            entry['id'] = report['target']['id']
            entry['supersedes'] = report['target']['id']
            entry['expected_version'] = report['target']['version']
        # The write path carries a fact key, not a category. For a note the
        # category is the Agent's only grouping, so it travels with the batch and
        # is applied when the owner approves - recording it at submission time
        # would do nothing, because a submission is always pending.
        entry['category'] = report['category']
        if report['tags']:
            entry['tags'] = report['tags']
        entries.append(entry)
    return entries


def load_document(raw):
    """Accept either a parsed object or a JSON string, for the file import path."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f'JSON 格式有误（第 {exc.lineno} 行）：{exc.msg}') from None
    return validate_report(raw)


def sample_document():
    """A minimal valid submission, used by the docs and the tests."""
    return {
        'protocol': PROTOCOL_NAME, 'version': PROTOCOL_VERSION,
        'agent': {'name': 'claude-code', 'session': 'sess-1'},
        'reports': [{
            'operation': 'create', 'category': 'profile.goals',
            'content': '用户正在学习操作系统与 Rust。',
            'evidence': '用户在本轮对话中说明了当前的学习方向',
            'reason': '这是稳定的长期学习目标，不是一次性问题',
            'confidence': 'stated',
            'tags': ['学习'],
        }],
    }


#: Machine-readable form, written to docs/memory-report.schema.json.
JSON_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    '$id': 'https://personal-context.local/memory-report.schema.json',
    'title': 'Personal Context memory report',
    'type': 'object',
    'required': ['reports'],
    'additionalProperties': False,
    'properties': {
        'protocol': {'const': PROTOCOL_NAME},
        'version': {'type': 'integer', 'minimum': 1, 'maximum': PROTOCOL_VERSION},
        'agent': {
            'type': 'object', 'additionalProperties': False,
            'required': ['name'],
            'properties': {
                'name': {'type': 'string', 'maxLength': 64},
                'session': {'type': 'string', 'maxLength': SESSION_MAX},
                'model': {'type': 'string', 'maxLength': 64},
            },
        },
        'reports': {
            'type': 'array', 'minItems': 1, 'maxItems': MAX_REPORTS,
            'items': {
                'type': 'object', 'additionalProperties': False,
                'required': ['operation', 'category', 'evidence', 'reason'],
                'properties': {
                    'operation': {'enum': list(OPERATIONS)},
                    'category': {'type': 'string', 'maxLength': 64},
                    'content': {'type': 'string', 'maxLength': CONTENT_MAX},
                    'evidence': {'type': 'string', 'maxLength': EVIDENCE_MAX},
                    'reason': {'type': 'string', 'maxLength': REASON_MAX},
                    'confidence': {'enum': list(CONFIDENCE)},
                    'observed_at': {'type': 'string'},
                    'tags': {'type': 'array', 'maxItems': TAG_MAX,
                             'items': {'type': 'string', 'maxLength': TAG_LEN}},
                    'target': {
                        'type': 'object', 'additionalProperties': False,
                        'required': ['id', 'version'],
                        'properties': {
                            'id': {'type': 'string'},
                            'version': {'type': 'integer', 'minimum': 1},
                        },
                    },
                },
            },
        },
    },
}
