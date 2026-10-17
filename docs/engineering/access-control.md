# 访问控制 —— Principal × Resource × Action

默认拒绝；权限在数据出口（服务端读取路径）生效，前端隐藏不构成安全边界。

## 1. 主体（Principal）

| 主体 | 认证 | 来源 |
|---|---|---|
| `owner` | Cookie 会话（8h）+ CSRF + Host/Origin 校验 | 管理页 |
| 已连接 AI | Bearer 凭据 → SHA-256 摘要查 `clients`（`revoked=0`） | Agent REST / MCP |
| 未知 | 拒；按凭据摘要前缀记审计 | — |

客户端**自报**的 `agent_id`/`source_id` 不参与判定；`pac/service.py` 的参数
白名单精确匹配，多余参数整单拒绝。

## 2. 资源与动作

动作：`read`（画像读取/来源读取）、`propose`（写入建议）、`review`（批准/驳回，
仅 owner）、`export`（仅 owner）、`admin`（配置，仅 owner）。

画像资源三层策略（读取时逐条判定，`profile._visible`）：

| 层级 | 数据 | 判定 |
|---|---|---|
| 类别级 | `client_policy(client, can_write, categories)` | fact_key ∈ categories；无 fact_key 的笔记须全类别 |
| 条目级 | `entry_deny(client, item_id)` | **禁止覆盖类别允许**（T15），只对该客户端该条目 |
| 来源级 | `bus.grants` + 集合状态 | 每条 `references` 的来源/集合须授权且有效 |

owner 本地笔记永不交给 AI（`_owner_note`）。被撤销连接在 `Service` 认证处
即被拒，不会得到 `invalidated` 之类的回应。

写入控制：`can_write=false` 直接拒绝；即便 `can_write=true`，AI 提交的任何
新记忆都进待审队列（默认拒绝原则，无自动接受开关）。AI 不能审批自己的提案
（`review` 只经 owner 会话）。

## 3. 权限预览（access.preview 核心实现）

`Store.preview(client_id)` 复用真实读取的同一视图构建函数（`_profile_view`），
返回该客户端当前实际可见内容；不写 `last_read_at`、不进访问日志。已撤销/
不存在连接拒绝。前端可在后续版本用它做“以某 AI 身份查看”。

## 4. 审计

- `access_log`：Agent 调用（操作、类别、结果、拒绝原因前缀）；上限 2000 行。
- `config_audit`：owner 配置/审核/删除/迁移等动作；只记操作与目标标识。
- 两表均不含正文、证据、凭据（T20 断言）。

## 5. 已知边界（如实声明）

- 权限按“类别/条目/来源”判定，不做语义级内容过滤；同义改写无法拦截
  （不记录规则仅文本匹配）。
- 本地 HTTP 只监听 127.0.0.1；服务不防御取得同一 Windows 用户权限的恶意进程。
- 已交付的副本（粘贴、导出、备份、截图）不受后续撤销影响。
