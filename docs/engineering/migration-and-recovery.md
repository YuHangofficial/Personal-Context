# 迁移与恢复

## 1. 版本化迁移（memory.sqlite3）

`pac/store.py` 的迁移器：

- 基线建表语句逐条执行（`CREATE ... IF NOT EXISTS`，事务内）。
- `schema_version` 记录已应用迁移历史；无版本行的旧库按“已带基线”收养为
  版本 1 再升级。
- 迁移 2：`clients.last_read_at/last_saved_at`、`memory.reviewed_at` 补列
  （逐列守卫，中断后重跑收敛）。
- 迁移 3：`entry_deny` 条目级禁止表。
- 更高版本库拒绝打开、不做任何改动；迁移失败整体回滚（SQLite DDL 事务性）。
- 测试：`tests/test_phase1_migrations.py`。

## 2. 备份（transfer.backup）

- 输出 ZIP：`memory.sqlite3`、`bus/bus.sqlite3`、被 `versions` 引用的
  `bus/objects/<sha256>` 与 `manifest.json`（逐文件 SHA-256，format_version 2）。
- **不含凭据**：clients 摘要改写并撤销、平台 `credential_ref` 置空、集合封锁。
- 快照顺序：memory 写锁 → bus 写锁（与决策服务相同锁序）→ 快照 bus → 快照
  memory；同步 worker 无法在两个快照之间提交行，修复 P1-2 不一致窗口。
- 恢复只写入不存在的新目录；校验清单、路径白名单与摘要；恢复后强制重新授权，
  待领的 Agent 决策分享置为 `invalidated`。
- 备份中已存在的副本不会因本地删除自动消失；恢复动作记入目标库 `config_audit`。

## 3. 旧版来源迁移（transfer.migrate_sources）

- 只读预览旧库来源与计数；按来源复制 sources/collections/grants/items/events/
  jobs/diagnostics，对象文件按 SHA-256 校验后复制，重建 FTS5 索引。
- 平台来源复制后封锁待重新授权；凭据不复制。
- **P1-3 修复**：旧 grants 若引用目标库已存在的客户端 ID（同 ID 恢复场景），
  跳过并计数返回（`skipped_grants`），不静默继承；动作记入 `config_audit`。

## 4. 恢复演练与风险

- 已有测试：备份→恢复→数据/引用一致；恢复后待审与凭据状态正确；迁移授权
  隔离；备份在 bus 写锁被占用时无死锁且归档可恢复。
- 残余边界：备份快照用 SQLite backup API + WAL，跨库一致性由锁序保证，
  但磁盘故障、防病毒锁文件等外部因素不在软件控制内；对外部副本（剪贴板、
  截图、已交付包、旧 ZIP）无召回能力，文档如实声明。
