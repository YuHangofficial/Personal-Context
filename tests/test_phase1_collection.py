"""P3 Mode A/B collection prompts: honest text generators, not execution.

The generator must include the quality rules, the dedup guidance, the exact
protocol shape, and the manual fallback - and must never claim the receiving
AI will follow any of it.
"""
from __future__ import annotations

import json

from pac.collection import manual_prompt, scheduled_prompt
from pac.protocol import PROTOCOL_NAME, load_document, sample_document


def test_scheduled_prompt_carries_the_quality_rules():
    text = scheduled_prompt()
    for required in ('不凭空创造资料', '不是对话原文', 'confidence',
                     '没有值得记的内容就什么都不提交'):
        assert required in text, required


def test_scheduled_prompt_carries_dedup_and_repeat_guidance():
    text = scheduled_prompt(window_hours=24, dedup_window_hours=24)
    assert '只提交一次' in text
    assert '不要再次提交' in text
    assert '24 小时' in text
    custom = scheduled_prompt(window_hours=12, dedup_window_hours=48)
    assert '12 小时' in custom
    assert '48 小时' in custom


def test_scheduled_prompt_has_the_manual_fallback():
    text = scheduled_prompt()
    assert '不要假装提交成功' in text
    assert '导入记忆报告' in text
    assert '格式正确不等于事实准确' in text
    assert '定时任务能力不是所有 AI 都具备' in text


def test_manual_prompt_carries_format_and_import_path():
    text = manual_prompt()
    assert PROTOCOL_NAME in text
    assert '导入记忆报告' in text
    assert 'tools/import_memory_report.py' in text
    assert '不会自动写入画像' in text


def test_the_embedded_sample_is_exactly_the_importable_protocol():
    for text in (scheduled_prompt(), manual_prompt()):
        # The embedded JSON block must be a document the import path accepts.
        block = text.split('```json\n')[1].split('\n```')[0]
        document = load_document(block)
        assert document['protocol'] == PROTOCOL_NAME
        assert document['reports'][0]['operation'] == 'create'
    # And the sample helper itself stays importable, so the docs never drift.
    assert load_document(json.dumps(sample_document(), ensure_ascii=False))['reports']
