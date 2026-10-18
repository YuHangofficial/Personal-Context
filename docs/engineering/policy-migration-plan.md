# `_policy` 默认拒绝迁移方案（已实施，2026-10-17 / PAC-G01）

> 状态：迁移 4 与 fail-closed 回退已随本构建落地（`pac/store.py::_migration_4_default_deny_policy`、
> `pac/profile.py::_policy`），恢复工具为 `scripts/repair_client_policy.py`；
> 四个 xfail 已转正（`tests/test_phase1_policy_migration.py`）。

## 1. 问题

`pac/profile.py::_policy` 在 `client_policy` 缺行时回退为
`can_write=True, categories=全量`（历史兼容）。已有加固让本构建新建的
连接**原子地**带策略行，缺行只可能来自：旧构建崩溃遗留、旧数据库升级、
从旧备份恢复。

## 2. 现状审计（2026-10-17，只读脚本 `scripts/audit_client_policy.py`）

审计范围仅 v6 开发数据目录（`%LOCALAPPDATA%\PersonalAIContextPreview-V6`）。
V1 已发布预览的真实数据目录**未读取**。

**结果：缺少 `client_policy` 的画像客户端 = 0 个。** 三类分类（①曾获全量
授权 / ②可从审计恢复意图 / ③无法确认）当前均为空，无需任何回填决策。
其他数据库（旧备份、恢复目录）在升级前必须先运行同一审计脚本。

## 3. 兼容迁移方案（默认拒绝，零自动授权）

| 步骤 | 内容 | 状态 |
|---|---|---|
| 0 | 对任何旧库，先用 `transfer.backup` 生成备份 | 操作步骤（设置 → 数据管理 → 备份，或 `transfer.backup`） |
| 1 | 迁移 4：为每个缺行画像客户端插入**显式拒绝行** `(can_write=0, categories=[])`，并写 `config_audit('policy:backfilled-deny', client)` | **已实施**（schema version 4；事务性、幂等、失败回滚） |
| 2 | `_policy` 缺行回退改为 `can_write=False, categories=[]`（缺行=拒绝，fail closed） | **已实施** |
| 3 | 提供显式恢复工具 `scripts/repair_client_policy.py --grant-full/--grant-categories <client-id>`，必须逐个指定客户端 ID，由所有者手动执行并记审计 | **已实施**（另含 `--deny` 显式拒绝模式） |

设计要点：
- 回填**绝不授予全量**；第三类客户端得到显式拒绝而非猜测授权。
- 步骤 1 与 2 在同一构建内先回填后切换，正常客户端永远不经过新回退。
- 任何被错误拒绝的客户端由所有者用步骤 3 的显式工具恢复（有审计痕迹）。
- 涉及无法确认的用户授权时（步骤 3 的使用），等待所有者逐一定夺。

### 3.1 备份与回退（升级前自动快照）

步骤 0 不再只是「提醒」：只要数据库带着较旧的 schema 版本被打开，`snapshot_before_upgrade`
就在升级前留下 `memory.sqlite3.pre-schema-4-<时间>.bak`（SQLite 在线备份，与 WAL 一致）。
快照失败则整个升级被拒绝，库不动。回退 = 退出应用，用快照替换 `memory.sqlite3`
（并删除旁边的 `-wal` / `-shm`）。升级本身是单个事务，失败自动回滚。

### 3.2 其它隐式授权入口

回填只解决「已经存在的缺行连接」。创建新连接的入口同样被收紧：`connect_user` 必须明确列出
读取类别且写入默认关闭；旧版 `connect(profile=True)` 只写入全拒绝行；管理页的 `connect-preview`
缺少类别直接拒绝，`client-policy-update` 缺省 `can_write` 不会开启写入；连接表单默认不勾选任何
类别。完整的入口清单与处理结果见 `access-control.md` §2.1。

### 3.3 仍需所有者另行批准的事项

本构建**没有**对任何真实用户数据库执行迁移。第一次用本构建打开一个真实数据目录时，迁移 4 会
自动运行（并先留下快照）——在此之前应由所有者决定是否、何时对真实数据执行：先退出应用，
按步骤 0 备份，再用只读预检看看会有哪些连接被设为拒绝：

    .venv/Scripts/python.exe scripts/audit_client_policy.py --data-dir <数据目录>

预检以只读方式打开数据库，不迁移、不留快照、不改动任何数据。

## 4. 回归测试（已转正）

`tests/test_phase1_policy_migration.py`（全部通过，无 xfail）：
- 迁移 4 为缺行客户端写入拒绝行并记审计；
- 回填绝不产生任何全量授权（零授权保证）；
- 切换后缺行回退 = 拒绝：读取为空、写入被拒；
- 显式恢复工具按 ID 恢复且可审计。
