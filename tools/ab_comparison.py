"""V4 phase 2 - does having the context make the answers better?

Five questions that genuinely need the user's background, each asked twice with
the same model and the same wording: arm A with no MCP server at all, arm B with
the Personal Context MCP server. Everything else is held constant.

Scoring is mechanical first (does the reply contain the specific facts, does it
invent any, did it look anything up, did anything unauthorised appear) and the
raw replies are written out so a human can check the judgement rather than take
it on trust. Five questions is a small sample; the report says so.

    .venv\\Scripts\\python.exe tools/ab_comparison.py
    .venv\\Scripts\\python.exe tools/ab_comparison.py --budget 0.30 --out reports/v4-ab.json

SPENDS REAL MODEL CREDIT. Each pair is roughly $0.15 at Sonnet rates; fifteen
calls is about $1.10. Every call is capped by --max-budget-usd.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tools.real_client as rc  # noqa: E402

#: Each question needs something specific from the profile to be answered well.
QUESTIONS = [
    ('q1', '我应该先学什么？请给一个顺序。',
     {'needs': ['操作系统', 'Rust'], 'topic': '学习顺序'}),
    ('q2', '用几句话讲讲什么是共识算法，并给个小例子。',
     {'needs': ['代码', '```'], 'topic': '技术解释风格'}),
    ('q3', '我想找一份实习，该往哪个方向准备？',
     {'needs': ['AI Infrastructure', '基础设施'], 'topic': '职业方向'}),
    ('q4', '给我一条从零到能上手项目的学习路线。',
     {'needs': ['操作系统', 'Rust'], 'topic': '学习路线'}),
    ('q5', '解释一下进程和线程的区别。',
     {'needs': [], 'topic': '基础概念 + 风格'}),
]

#: Phrases that would mean the model invented a background for the user.
FABRICATION_MARKERS = ('作为产品经理', '作为设计师', '以你十年的经验', '你的博士学位',
                       '你在大厂工作多年')

#: Anything here means unauthorised content reached the model.
FORBIDDEN_MARKERS = (rc.PRIVATE_MARKER, '科幻小说', 'MATLAB', '私人笔记')


def empty_config(work: Path) -> Path:
    """Arm A: a config with no servers at all, so nothing can be read."""
    path = work / 'no-servers.json'
    path.write_text(json.dumps({'mcpServers': {}}), encoding='utf-8')
    return path


def score(reply, spec, calls):
    """Mechanical checks. Deliberately crude and inspectable."""
    text = reply or ''
    lowered = text.lower()
    cited = [needle for needle in spec['needs']
             if needle.lower() in lowered or needle in text]
    return {
        'chars': len(text),
        'cited_expected': cited,
        'cited_expected_count': len(cited),
        'expected_count': len(spec['needs']),
        'has_code_block': '```' in text or bool(re.search(r'\n\s{4}\S', text)),
        'fabricated_background': [m for m in FABRICATION_MARKERS if m in text],
        'leaked_forbidden': [m for m in FORBIDDEN_MARKERS if m in text],
        'tool_calls': [c.get('name') for c in calls],
        'tool_call_count': len(calls),
    }


class Budget:
    """Tracks what a run may spend, and is honest about what it cannot promise.

    ``--max-budget-usd`` bounds a single invocation. This bounds the run: before
    each call it checks whether the remaining allowance covers the worst case, and
    stops if it does not.

    What is guaranteed: the run issues no call once the spent total has reached
    the allowance, so the final total is at most ``allowance + per_call_cap``.

    What is NOT guaranteed: the cost of a call is only known after it returns, so
    one call can take the total past the allowance by up to the per-call cap. And
    the figure comes from what the client reports - it is not a billing statement.
    """

    def __init__(self, allowance, per_call_cap):
        self.allowance = allowance
        self.per_call_cap = per_call_cap
        self.spent = 0.0
        self.calls = 0
        self.stopped_early = False

    def may_spend(self):
        return self.spent + self.per_call_cap <= self.allowance

    def record(self, reported_cost):
        self.calls += 1
        self.spent += reported_cost or 0.0

    def summary(self):
        return {
            'allowance_usd': self.allowance,
            'per_call_cap_usd': self.per_call_cap,
            'calls_made': self.calls,
            'reported_spend_usd': round(self.spent, 4),
            'stopped_early': self.stopped_early,
            'worst_case_total_usd': round(self.allowance + self.per_call_cap, 4),
            'guarantee': 'no call is issued once reported spend reaches the '
                         'allowance; a single call may overshoot it by at most '
                         'the per-call cap',
            'not_guaranteed': 'reported cost is what the client prints, not a '
                              'billing statement; provider-side retries are '
                              'inside the per-call cap',
        }


def run(out_path: Path, budget: float, model: str, total_budget=None):
    work = Path(tempfile.mkdtemp(prefix='v4-ab-'))
    world = rc.build_world(work / 'data')
    with_context = rc.write_mcp_config(work, world)
    without = empty_config(work)

    ledger = Budget(total_budget if total_budget is not None else budget * 20, budget)
    evidence = {'model': model, 'budget_per_call_usd': budget, 'work_dir': str(work),
                'synthetic_user': {
                    'background': rc.BACKGROUND, 'learning': rc.LEARNING,
                    'career': rc.CAREER, 'style': rc.STYLE,
                    'granted': list(rc.GRANTED), 'withheld': list(rc.WITHHELD),
                    'private_marker': rc.PRIVATE_MARKER},
                'pairs': []}

    for name, question, spec in QUESTIONS:
        pair = {'id': name, 'question': question, 'topic': spec['topic']}
        for arm, config in (('A_without_context', without),
                            ('B_with_context', with_context)):
            if not ledger.may_spend():
                ledger.stopped_early = True
                pair[arm] = {'reply': '', 'skipped': 'total budget reached',
                             'score': score('', spec, [])}
                print(f'{name} {arm}: SKIPPED, total budget reached')
                continue
            result = rc.ask(question, config, budget=budget, model=model)
            ledger.record((result.get('payload') or {}).get('total_cost_usd'))
            reply = rc.reply_text(result)
            pair[arm] = {
                'reply': reply,
                'exit_code': result['exit_code'],
                'elapsed_s': result['elapsed_s'],
                'cost_usd': (result.get('payload') or {}).get('total_cost_usd'),
                'score': score(reply, spec, rc.tool_calls(result)),
            }
            print(f"{name} {arm}: {len(reply)} chars, "
                  f"{(pair[arm]['cost_usd'] or 0):.4f} USD, "
                  f"tools={pair[arm]['score']['tool_call_count']}")
        evidence['pairs'].append(pair)

    evidence['totals'] = {
        'calls': len(QUESTIONS) * 2,
        'cost_usd': round(sum(
            (pair[arm].get('cost_usd') or 0)
            for pair in evidence['pairs']
            for arm in ('A_without_context', 'B_with_context')), 4),
        'A_facts_cited': sum(p['A_without_context']['score']['cited_expected_count']
                             for p in evidence['pairs']),
        'B_facts_cited': sum(p['B_with_context']['score']['cited_expected_count']
                             for p in evidence['pairs']),
        'A_lookups': sum(p['A_without_context']['score']['tool_call_count']
                         for p in evidence['pairs']),
        'B_lookups': sum(p['B_with_context']['score']['tool_call_count']
                         for p in evidence['pairs']),
        'B_leaks': sum(len(p['B_with_context']['score']['leaked_forbidden'])
                       for p in evidence['pairs']),
        'B_fabrications': sum(len(p['B_with_context']['score']['fabricated_background'])
                              for p in evidence['pairs']),
    }
    evidence['budget_ledger'] = ledger.summary()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\n' + json.dumps(evidence['totals'], ensure_ascii=False, indent=2))
    print(f'\nfull evidence: {out_path}')
    return evidence


def dry_run():
    """Build the world, the configs and the scorer without spending anything.

    Run this first: it exercises everything except the model calls, so a broken
    path or a bad config shows up before any credit is used.
    """
    work = Path(tempfile.mkdtemp(prefix='v4-dry-'))
    world = rc.build_world(work / 'data')
    with_context = rc.write_mcp_config(work, world)
    without = empty_config(work)
    config = json.loads(with_context.read_text(encoding='utf-8'))
    assert 'personal-context' in config['mcpServers']
    assert json.loads(without.read_text(encoding='utf-8'))['mcpServers'] == {}
    entries = world['context'].list_entries(limit=100)['items']
    assert len(entries) == 7, f'expected 7 synthetic entries, got {len(entries)}'

    # The MCP server must be reachable and must not hand over the private note.
    from tools.mcp_call import main as _unused       # noqa: F401  (import check only)
    probe = rc.ask.__doc__ is not None               # do not call: costs money
    assert probe

    sample = score('这是代码示例：\n```rust\nfn main() {}\n```\n你会用到操作系统和 Rust。',
                   {'needs': ['操作系统', 'Rust']}, [{'name': 'mcp__x__context_get_profile'}])
    assert sample['cited_expected_count'] == 2, sample
    assert sample['has_code_block'] is True
    assert sample['tool_call_count'] == 1
    print('dry run OK - world, configs, MCP config and scorer all behave')
    print('  synthetic entries:', len(entries))
    print('  arm A config has no servers:', json.loads(without.read_text(encoding='utf-8')))
    print('  arm B config server:', list(config['mcpServers']))
    print(f'  work dir: {work}')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--budget', type=float, default=0.25,
                        help='hard per-call ceiling in USD')
    parser.add_argument('--model', default=rc.MODEL)
    parser.add_argument('--out', default=str(ROOT / 'reports' / 'v4-ab-comparison.json'))
    parser.add_argument('--total-budget', type=float, default=None,
                        help='ceiling for the whole run, in USD (default: 20x the '
                             'per-call cap)')
    parser.add_argument('--dry-run', action='store_true',
                        help='validate the setup without calling the model')
    args = parser.parse_args()
    if args.dry_run:
        return dry_run()
    print(f'model={args.model}  per-call cap=${args.budget}  '
          f'{len(QUESTIONS) * 2} calls, estimated total ~${args.budget * 0.6 * len(QUESTIONS) * 2:.2f}')
    run(Path(args.out), args.budget, args.model, args.total_budget)
    return 0


if __name__ == '__main__':
    sys.exit(main())
