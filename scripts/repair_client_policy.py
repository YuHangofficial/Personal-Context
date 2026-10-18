"""Owner-operated repair for a client denied by the default-deny migration.

Migration 4 (schema version 4) gives every policy-less profile client an
explicit deny row - access is restored only here, by the owner, one client at
a time, with a real audit record. There is deliberately no "grant everyone
back" mode: guessing what an old connection used to be allowed is exactly
what the default-deny migration refuses to do.

Usage (from the repository root, with the project venv):

    .venv\\Scripts\\python.exe scripts\\repair_client_policy.py --grant-full <client-id> [--data-dir DIR]
    .venv\\Scripts\\python.exe scripts\\repair_client_policy.py --grant-categories <client-id> cat1 cat2 ... [--data-dir DIR]
    .venv\\Scripts\\python.exe scripts\\repair_client_policy.py --deny <client-id> [--data-dir DIR]

`--data-dir` defaults to the normal data directory for this build. Before
repairing anything, make a backup with the 设置 → 数据管理 → 备份 flow or
`transfer.backup`; the audit log records every repair by client id.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pac.profile import Store
from pac.store import PROFILE_KEYS, encode


def repair(root, client_id, can_write, categories):
    """Restore (or explicitly deny) one profile client's policy, with an audit row.

    The owner names one client id and the exact policy it should receive.
    Returns the repaired policy. Raises ValueError when the client does not
    exist or the requested policy is invalid - nothing is written then.
    """
    if type(can_write) is not bool:
        raise ValueError('写入权限必须为是或否')
    categories = sorted(set(categories or []))
    # An explicit deny row (no write, no categories) is a valid repair target;
    # any grant must name at least one real category.
    if set(categories) - PROFILE_KEYS or (can_write and not categories):
        raise ValueError('请选择允许了解的信息类别')
    store = Store(Path(root))
    with store.db() as db:
        row = db.execute('SELECT * FROM clients WHERE id=? AND profile=1',
                         (client_id,)).fetchone()
        if not row:
            raise ValueError('找不到这个画像连接（ID 不存在或没有画像权限）')
        previous = db.execute('SELECT can_write,categories FROM client_policy '
                              'WHERE client=?', (client_id,)).fetchone()
        db.execute('INSERT INTO client_policy VALUES(?,?,?) '
                   'ON CONFLICT(client) DO UPDATE SET can_write=excluded.can_write,'
                   'categories=excluded.categories',
                   (client_id, int(can_write), encode(categories)))
        store._config_audit(db, 'policy:repaired', client_id,
                            encode({'can_write': can_write,
                                    'categories': categories,
                                    'previous': dict(previous) if previous else None}))
    return {'status': 'repaired', 'client': client_id, 'can_write': can_write,
            'categories': categories}


def main(argv=None):
    from pac.runtime import default_data_dir
    parser = argparse.ArgumentParser(description='按客户端 ID 修复画像权限（默认拒绝迁移的恢复路径）')
    parser.add_argument('client', help='画像客户端 ID（AI 读取页或审计记录中可见）')
    parser.add_argument('--data-dir', default=str(default_data_dir()),
                        help='数据目录（默认本构建的标准数据目录）')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--grant-full', action='store_true',
                      help='恢复全部画像类别读取 + 写入')
    mode.add_argument('--grant-categories', nargs='+', metavar='CATEGORY',
                      help='只恢复列出的画像类别（读取；不加写入）')
    mode.add_argument('--deny', action='store_true', help='显式拒绝（写入明确拒绝行）')
    args = parser.parse_args(argv)

    if args.grant_full:
        can_write, categories = True, sorted(PROFILE_KEYS)
    elif args.grant_categories:
        can_write, categories = False, args.grant_categories
    else:
        can_write, categories = False, []
    result = repair(args.data_dir, args.client, can_write, categories)
    print(f'已修复客户端 {result["client"]}：'
          f'can_write={result["can_write"]} categories={result["categories"]}'
          f'（已写入审计记录 policy:repaired）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
