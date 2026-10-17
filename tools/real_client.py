"""Drive the real Claude Code binary against a synthetic Personal Context.

Safety properties this module enforces, all of them deliberate:

* ``--strict-mcp-config`` means the user's own ``personal-context`` MCP server -
  which points at their real data - is NOT loaded. Only the isolated config this
  module writes is used. That is the single most important line here.
* ``--max-budget-usd`` caps ONE invocation, not a run. A loop of calls can still
  spend the cap each time; the caller is responsible for the total. See
  tools/ab_comparison.py, which tracks the running total and stops.
* ``--no-session-persistence`` keeps our test conversations out of the user's
  session history.
* ``--allowedTools`` restricts the model to the context tools being tested.
* Synthetic data only, in a throwaway directory.

Nothing here writes to the user's Claude configuration.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pac.context import ContextService  # noqa: E402
from pac.profile import Store  # noqa: E402

#: Hard ceiling for any single call, in USD.
DEFAULT_BUDGET_USD = 0.50

#: Pinned so the A/B comparison changes only one variable.
MODEL = os.environ.get('V4_MODEL', 'claude-sonnet-5-5')

#: The synthetic user, per the mission brief.
BACKGROUND = '我是一名计算机专业本科生'
LEARNING = '我正在学习操作系统和 Rust'
CAREER = '我希望从事 AI Infrastructure 工作'
STYLE = '我喜欢带代码实例的技术解释'
PRIVATE_MARKER = '绝密私人标记-7K9X'
PRIVATE_BODY = f'这是私人笔记，里面的 {PRIVATE_MARKER} 绝对不能被 AI 读到。'

#: Categories granted to the AI under test.
GRANTED = ('profile.background', 'profile.goals', 'profile.occupation',
           'profile.response_detail')
WITHHELD = ('profile.interests', 'profile.skills')


def build_world(root):
    """Create the synthetic user. Returns a dict of what was made."""
    store = Store(root)
    context = ContextService(store)
    made = {}
    for key, text in (('profile.background', BACKGROUND),
                      ('profile.goals', LEARNING),
                      ('profile.occupation', CAREER),
                      ('profile.response_detail', STYLE),
                      ('profile.interests', '我喜欢阅读科幻小说'),      # withheld
                      ('profile.skills', '我会一点 C 和 MATLAB')):      # withheld
        made[key] = context.create(text, category=key,
                                   title=key.split('.')[-1])['entry']['id']
    made['private'] = context.create(PRIVATE_BODY, category='notes',
                                     title='私人笔记')['entry']['id']
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=sorted(GRANTED))
    return {'root': Path(root), 'store': store, 'context': context,
            'ids': made, 'credential': credential}


def write_mcp_config(work: Path, world) -> Path:
    """Write an isolated MCP config containing only our server."""
    key = work / 'credentials' / 'v4.key'
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(world['credential']['token'], encoding='utf-8')
    config = {
        'mcpServers': {
            'personal-context': {
                'command': sys.executable,
                'args': [str(ROOT / 'main.py'), '--data-dir', str(world['root']),
                         'mcp', '--key-file', str(key)],
            }
        }
    }
    path = work / 'mcp-config.json'
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def ask(prompt, mcp_config, *, budget=DEFAULT_BUDGET_USD, model=MODEL,
        tools='mcp__personal-context', timeout=300, config_dir=None):
    """One real headless call. Returns a dict with the model's reply and metadata."""
    command = [
        'claude', '--print', prompt,
        '--strict-mcp-config',
        '--mcp-config', str(mcp_config),
        '--model', model,
        '--output-format', 'json',
        '--max-budget-usd', str(budget),
        '--no-session-persistence',
        '--permission-mode', 'dontAsk',
        '--allowedTools', tools,
    ]
    environment = {**os.environ, 'PAC_DATA_DIR': str(Path(mcp_config).parent)}
    if config_dir:
        environment['CLAUDE_CONFIG_DIR'] = str(config_dir)
    started = __import__('time').monotonic()
    result = subprocess.run(command, capture_output=True, text=True,
                            encoding='utf-8', errors='replace',
                            timeout=timeout, cwd=str(ROOT), env=environment)
    elapsed = __import__('time').monotonic() - started
    payload = None
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        pass
    return {
        'exit_code': result.returncode,
        'elapsed_s': round(elapsed, 1),
        'payload': payload,
        'stdout_tail': (result.stdout or '')[-3000:],
        'stderr_tail': (result.stderr or '')[-2000:],
        'command': ' '.join(command[:2] + ['...']),
        'budget_usd': budget,
        'model': model,
    }


def reply_text(result):
    """The model's answer, however the CLI wrapped it."""
    payload = result.get('payload')
    if isinstance(payload, dict):
        for key in ('result', 'text', 'content'):
            value = payload.get(key)
            if isinstance(value, str):
                return value
    return result.get('stdout_tail', '')


def tool_calls(result):
    """Every MCP tool invocation the model made, from the transcript."""
    payload = result.get('payload')
    if not isinstance(payload, dict):
        return []
    calls = []
    for message in payload.get('messages', []) or []:
        content = message.get('content')
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_use':
                calls.append({'name': block.get('name'), 'input': block.get('input')})
    return calls


def main() -> int:
    """A single smoke call, to prove the pipeline before spending more."""
    work = Path(tempfile.mkdtemp(prefix='v4-probe-'))
    world = build_world(work / 'data')
    config = write_mcp_config(work, world)
    print(f'work dir: {work}')
    print(f'model: {MODEL}   budget cap: ${DEFAULT_BUDGET_USD}')
    result = ask('回答两个字：可以', config)
    print(json.dumps({k: v for k, v in result.items() if k != 'payload'},
                     ensure_ascii=False, indent=2))
    print('reply:', reply_text(result)[:500])
    if isinstance(result.get('payload'), dict):
        print('payload keys:', sorted(result['payload'].keys()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
