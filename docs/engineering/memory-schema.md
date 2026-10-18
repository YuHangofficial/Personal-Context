# 记忆数据模型 —— memory.sqlite3

版本化迁移器管理该文件（`pac/store.py`）。当前最高版本 `LATEST_SCHEMA=3`；
更高版本拒绝打开，迁移在单个事务内逐条执行，失败整体回滚，重复打开幂等。

## 1. 表结构（迁移 3 之后）

```
projects(id, name, created_at, archived_at, revision)          -- 项目范围
locators(project, path, remote)  UNIQUE(project,path)          -- 目录关联
clients(id, name, project, profile, digest, revoked, created_at,
        last_read_at, last_saved_at)                           -- AI 身份；digest=凭据摘要
scopes(id, revision)                                            -- 范围乐观锁（profile 一行）
memory(id, version, type, scope, fact_key, value, content, source,
       evidence, status, created_at, supersedes, deleted_at, reviewed_at)
       PRIMARY KEY(id,version)
       UNIQUE INDEX active_fact(scope,fact_key) WHERE status='active' AND fact_key IS NOT NULL
batches(id, actor, scope, idem, request_digest, payload, status, reason,
        created_at, review_revision, result)  UNIQUE(actor,idem)  -- 审核队列 + 幂等
events(seq, scope, item_id, version, kind, at)                 -- 事件时间线
stats(seq, kind, at, detail)                                   -- 匿名统计
schema_version(version)                                        -- 已应用迁移历史，每版本一行
config_audit(seq, at, actor, operation, target, detail)        -- owner 配置审计（元数据）
entry_deny(client, item_id)  PRIMARY KEY(client,item_id)       -- 条目级读取禁止
profile_meta(id, version, metadata)                            -- 画像元数据（JSON）
recording_rules(id, category, keyword)                         -- 不记录规则
review_state(client, last_checked_at, last_status, last_attempt_at)
client_policy(client, can_write, categories)                   -- 类别 × 写权限；缺行 = 拒绝（schema 4 起每个画像连接都有显式行）
access_log(id, at, client, operation, requested, allowed, detail)  -- Agent 调用审计
```

## 2. 版本链语义

- `memory` 中同 `id` 多版本构成历史链：`supersedes` 记录前驱（`id:version-1`），
  旧行 `status='superseded'`；`deleted_at` 标记逻辑删除；正文/依据/值置空。
- 新版本 = 追加行，绝不改写旧行。`active_fact` 唯一索引保证同一事实键只有
  一个当前值。
- `reviewed_at` 非空表示经用户批准写入；`source='owner'` 视为用户确认。

## 3. 元数据（profile_meta，JSON）

```json
{
  "references": [{"id","version","source","collection"}],  // 外部来源引用（bus items）
  "related":    [{"id","version"}],                         // 关联画像记忆（须最新版本）
  "basis": "user_statement | inference | application",
  "observed_at": "ISO-8601+tz",   // 何时得知
  "valid_from":  "ISO-8601+tz",   // 事实何时成立（可空）
  "expires_at":  "ISO-8601+tz"    // 适用截止（可空）
}
```

来源引用在写入时按 ID+版本核对，批准时再次核对并检查该 AI 的来源授权；
关联引用同样两次核对（须为目标记忆最新版本），替换时不带新引用则继承旧引用。

## 4. 当前状态（current_state）推导

| 条件 | 状态 |
|---|---|
| 旧版本行 | `historical` |
| 存在覆盖本条的待审提案 | `disputed` |
| `expires_at` 已过 | `needs_reconfirmation` |
| 无 fact_key（观察/笔记） | `observation` |
| 其余 | `current` |

`trust`：`user_confirmed`（owner 写入或经批准）或 `agent_recorded_data`。

## 5. 删除与数据控制

- 删除是逻辑删除 + WAL checkpoint（`PRAGMA wal_checkpoint(TRUNCATE)`），
  不是取证级物理擦除；注释与文档均如实说明。
- 备份/剪贴板/截图/已交付副本中的旧文本不会因本地删除自动消失
  （`docs/engineering/migration-and-recovery.md`）。
- AI 只能“请求删除”（进同一审核队列），不能直接删。

## 6. 迁移器规则

- 未知更高版本 → `ValueError('Unsupported memory database schema')`，数据不动。
- 每次打开重放 `schema_version` 中缺失的迁移；每条迁移自身幂等（列/表守卫）。
- 当前最新版本为 4：迁移 4 回填显式拒绝策略行；升级前自动留快照（见
  `migration-and-recovery.md`）。
- 测试：`tests/test_phase1_migrations.py`（T36/T37/T39/T40 相关场景）。
