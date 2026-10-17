"""Print a collection prompt for an AI that cannot reach the MCP server.

    # Mode A - for an AI with its own scheduler:
    .venv\\Scripts\\python.exe tools\\collection_prompt.py --mode a --client codex --window-hours 24
    # Mode B - paste into any ordinary AI chat, then import the JSON it returns:
    .venv\\Scripts\\python.exe tools\\collection_prompt.py --mode b
    # A sample report in the exact format Mode B should return:
    .venv\\Scripts\\python.exe tools\\collection_prompt.py --sample-report

The prompts are text only; this tool does not call any model and does not
verify whether the receiving AI follows them.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pac.collection import manual_prompt, scheduled_prompt  # noqa: E402
from pac.protocol import sample_document  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description='Print a memory-collection prompt')
    parser.add_argument('--mode', choices=('a', 'b'), default='b',
                        help='a: scheduled collection; b: manual paste (default)')
    parser.add_argument('--client', choices=('codex', 'claude-code', 'generic'),
                        default='generic')
    parser.add_argument('--window-hours', type=int, default=24,
                        help='Mode A: the window of interactions to review')
    parser.add_argument('--dedup-window-hours', type=int, default=None,
                        help='Mode A: how long before a repeated run is a duplicate')
    parser.add_argument('--sample-report', action='store_true',
                        help='print a sample memory report and exit')
    args = parser.parse_args()

    if args.sample_report:
        print(json.dumps(sample_document(), ensure_ascii=False, indent=2))
        return 0
    if not 1 <= args.window_hours <= 24 * 30:
        parser.error('--window-hours must be 1..720')
    if args.mode == 'a':
        print(scheduled_prompt(client=args.client, window_hours=args.window_hours,
                               dedup_window_hours=args.dedup_window_hours))
    else:
        print(manual_prompt(client=args.client))
    return 0


if __name__ == '__main__':
    sys.exit(main())
