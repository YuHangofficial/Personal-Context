# Phase 1 架构 —— Reliable Personal Memory Core

本文描述当前实现（2026-10-16）的真实架构，只记录有对应代码的行为。

## 1. 组件与数据流

```
浏览器(Owner) ──HTTP──▶ pac/web.py
   Cookie 会话 + CSRF + Host/Origin 校验 + CSP + 体积上限
   │  owner 操作：Store / ContextService / DecisionService / Sources / transfer
外部 AI ──MCP stdio──▶ pac/mcp_server.py ──┐
外部 AI ──Bearer REST─▶ pac/web.py /agent/* ─┴─▶ pac/service.py（白名单契约，14 操作）
                                                    │ 失败 → pac/errors.py 结构化错误码
                                                    ▼
                                              pac/profile.Store
                         ┌──────────────────────────┼──────────────────────────┐
                         ▼                          ▼                          ▼
                  pac/store.py                 pac/bus/                    pac/context.py
                  memory.sqlite3                bus.sqlite3                 上下文库视图层
                  · memory 版本链               · sources/collections        （复用 Store.save，
                  · batches 审核队列            · grants 来源授权             不重实现写入）
                  · events / stats              · items/versions/objects
                  · schema_version 迁移器       · FTS5 search
                  · config_audit 配置审计       · 租约同步 worker（只读连接器）
                  · entry_deny 条目级禁止
```

辅助模块：`pac/connections.py`（客户端配置 预览→备份→应用→还原）、`pac/transfer.py`
（带 SHA-256 清单的 ZIP 备份/恢复/旧版来源迁移）、`pac/protocol.py`（记忆报告协议
v1，只校验格式不读语义）、`pac/collection.py`（Mode A/B 采集提示词生成器，只产文本）、
`pac/decision.py`（V7 决策包，与长期画像分离）、`pac/errors.py`（结构化错误码）。

## 2. 关键不变量（均有测试）

1. **所有写入走同一入口**：MCP、REST、UI、文件导入最终都调用 `Store.save`，
   共享同一套校验、幂等、冲突检测与审核队列。
2. **AI 写入默认待审**：Agent 提交的每条新记忆都进入 `batches`（pending），
   由用户批准后才写入 `memory`；无任何“可信写入自动接受”的开关被打开。
3. **已确认历史不被静默覆盖**：更新产生新版本行（旧行 `status='superseded'`），
   纠错/删除都必须给出 `target.id + expected_version`，版本不符即拒绝。
4. **权限在数据出口生效**：`profile._visible` 在读取时逐条判定（类别策略 +
   条目级禁止 + 来源授权），而不是只在前端隐藏。
5. **事务边界**：memory 库所有写入在 `BEGIN IMMEDIATE` 事务内；涉及 bus 的
   操作（决策领取、备份）遵循固定锁顺序 memory→bus，杜绝死锁与撤权交错。
6. **审计只记元数据**：`access_log`（Agent 调用）与 `config_audit`（owner
   配置/删除/审核动作）不保存正文、证据或凭据；凭据只存摘要前缀。

## 3. 时间语义

| 字段 | 含义 | 来源 |
|---|---|---|
| `observed_at` | 什么时候得知这条信息 | 写入时提供或默认写入时间 |
| `valid_from` | 事实本身从什么时候开始成立 | Phase 1 新增，ISO 带时区 |
| `expires_at` | 事实适用到什么时候（可空） | 既有字段；到期标记 `needs_reconfirmation` |
| `created_at` | 这条记录何时写入 | 系统 |

## 4. 幂等与冲突

- 幂等键：`batches(actor, idem)` 唯一 + 请求摘要比对。相同键相同内容返回
  首次结果；相同键不同内容 → `DUPLICATE_REQUEST`（HTTP 409）。
- 冲突：同 fact_key 值不同 → 待审替代；`expected_version` 不符 → 拒绝或
  待审；适用时段与当前认识重叠 → 显式标记“适用时间与当前认识重叠，需确认替代”。
- 关联引用 `related`：须指向目标记忆的**最新**版本，提交与批准时两次复核。

## 5. 与本阶段目标的对应

- 事件/事实分离：`memory` 版本行 = 事件化的历史；`profile()`/`context` 列表 =
  从事件重建的当前投影（T11 有独立重建比对测试）。
- 提案：`batches`（pending）就是 Memory Proposal 队列。
- 来源：`clients`（AI 身份）+ `bus.sources`（外部资料）+ `evidence` 文本。
- 权限：`client_policy`（类别 × 写权限）+ `bus.grants`（来源/集合）+ `entry_deny`
  （条目级禁止，覆盖类别允许）。
- 审计：`access_log` + `config_audit` + `events` + `stats`。

未实现且如实标注的：真实模型行为验证（NOT RUN，零预算）；自动触发（无）；
语义级冲突理解（规则级标记，不做语义推断）。
