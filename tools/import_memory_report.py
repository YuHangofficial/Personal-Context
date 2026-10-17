"""Queue a memory report that arrived as a JSON file, for Agents without MCP.

An Agent that cannot speak MCP can still hand its report over as a file. The
report is validated exactly as an MCP submission is, and it waits in the same
review queue - importing it never writes official memory.

    # Start the app once so the data directory exists and you have a credential,
    # then set PAC_DATA_DIR, or pass --data-dir.
    .venv\\Scripts\\python.exe tools/import_memory_report.py report.json --data-dir DIR

Also available from the management page as 「导入记忆报告」, which is the easier
route if the page is already open.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pac.profile import Store  # noqa: E402
from pac.protocol import ProtocolError, sample_document  # noqa: E402
from pac.runtime import default_data_dir  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description='Queue a memory report from a JSON file')
    parser.add_argument('path', nargs='?', help='the report file; omit with --sample')
    parser.add_argument('--data-dir', default=str(default_data_dir()))
    parser.add_argument('--label', default='导入的记忆报告',
                        help='shown on the review card so you know where it came from')
    parser.add_argument('--sample', action='store_true',
                        help='write an example report to stdout and exit')
    args = parser.parse_args()

    if args.sample:
        print(json.dumps(sample_document(), ensure_ascii=False, indent=2))
        return 0
    if not args.path:
        parser.error('give a report file, or --sample to see the format')

    path = Path(args.path)
    if not path.is_file():
        print(f'找不到文件：{path}', file=sys.stderr)
        return 2

    store = Store(Path(args.data_dir))
    try:
        result = store.queue_memory_report(path.read_text(encoding='utf-8'), args.label)
    except ProtocolError as exc:
        print(f'这份报告不合格式，没有导入：{exc}', file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f'这份报告无法导入：{exc}', file=sys.stderr)
        return 1

    print(f"已加入待确认队列：{result['accepted']} 条，来自 {result['agent']}")
    print('请打开管理页的「设置 → 待确认的更改」逐条决定。')
    print(f"（批次 {result['batch_id']}）")
    return 0


if __name__ == '__main__':
    sys.exit(main())
