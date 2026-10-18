"""Read-only pre-flight for the default-deny migration (schema version 4).

Lists the profile connections of one data directory that have no
`client_policy` row. Those are exactly the clients the migration (and every
later open) turns into explicit "deny everything" rows; they stay denied until
the owner restores them one by one with `scripts/repair_client_policy.py`.

This script never migrates, never snapshots and never writes: the database is
opened read-only, so it is safe to run on a data directory *before* deciding
whether to let the upgrade run. Run it with the application stopped, so the
answer is not taken from a database that is changing underneath it.

Usage (from the repository root, with the project venv):

    .venv/Scripts/python.exe scripts/audit_client_policy.py --data-dir DIR
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path


def audit(root):
    """Return `{schema, profile_clients, without_policy: [...]}` for one directory."""
    path = Path(root) / 'memory.sqlite3'
    if not path.is_file():
        raise FileNotFoundError(f'{path} 不存在：这个目录里没有记忆数据库')
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'clients' not in tables:
            return {'schema': None, 'profile_clients': 0, 'without_policy': []}
        schema = (db.execute('SELECT max(version) FROM schema_version').fetchone()[0]
                  if 'schema_version' in tables else None)
        columns = {r[1] for r in db.execute('PRAGMA table_info(clients)')}
        wanted = [c for c in ('id', 'name', 'project', 'revoked', 'created_at', 'last_read_at')
                  if c in columns]
        covered = ('AND id NOT IN (SELECT client FROM client_policy)'
                   if 'client_policy' in tables else '')
        every = db.execute('SELECT count(*) FROM clients WHERE profile=1').fetchone()[0]
        missing = db.execute(f'SELECT {",".join(wanted)} FROM clients WHERE profile=1 {covered} '
                             'ORDER BY created_at').fetchall()
        return {'schema': schema, 'profile_clients': every,
                'without_policy': [dict(row) for row in missing]}
    finally:
        db.close()


def main(argv=None):
    from pac.runtime import default_data_dir
    parser = argparse.ArgumentParser(description='只读检查：哪些画像连接没有显式权限策略')
    parser.add_argument('--data-dir', default=str(default_data_dir()),
                        help='数据目录（默认本构建的标准数据目录）')
    args = parser.parse_args(argv)
    try:
        report = audit(args.data_dir)
    except FileNotFoundError as exc:
        print(exc)
        return 2
    print(f'数据库 schema 版本：{report["schema"]}；画像连接共 {report["profile_clients"]} 个；'
          f'没有显式策略的 {len(report["without_policy"])} 个。')
    for row in report['without_policy']:
        state = '已撤销' if row.get('revoked') else '有效'
        print(f'  - {row["id"]}  {row["name"]}  {state}  创建于 {row.get("created_at")}  '
              f'上次读取 {row.get("last_read_at") or "从未"}')
    if report['without_policy']:
        print('升级后它们会被设为「拒绝读取、不可写」，不会自动恢复；需要所有者用 '
              'scripts/repair_client_policy.py 逐个重新授权。')
    else:
        print('没有需要重新授权的连接。')
    print('本检查是只读的：没有迁移、没有生成快照、没有改动任何数据。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
