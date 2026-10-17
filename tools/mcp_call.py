"""Submit one MCP tool call from its own process, and print the JSON result.

An MCP stdio client needs its own event loop. Running it in-process alongside a
sync Playwright session fails with 'asyncio.run() cannot be called from a running
event loop', so the browser tests shell out to this. A separate process is also
what really happens when an AI client calls the server.

    python tools/mcp_call.py --data-dir DIR --token TOKEN --tool context_get_profile
    python tools/mcp_call.py --data-dir DIR --token TOKEN \
        --tool context_record_observations \
        --arguments '{"entries":[...],"idempotency_key":"k"}'
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.v3_support import McpClient  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--token', required=True)
    parser.add_argument('--tool', required=True)
    parser.add_argument('--arguments', default='{}')
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()

    key = Path(tempfile.mkdtemp(prefix='mcp-call-')) / 'cred.key'
    client = McpClient(Path(args.data_dir), args.token, key)
    try:
        result = client.call(args.tool, **json.loads(args.arguments))
    except Exception as exc:                       # report, do not pretend success
        print(json.dumps({'error': f'{type(exc).__name__}: {exc}'}, ensure_ascii=False))
        return 1

    text = '\n'.join(getattr(block, 'text', '') or ''
                     for block in (getattr(result, 'content', None) or []))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = {'raw': text}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
