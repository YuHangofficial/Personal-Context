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

连接名（`clients.name`）的可签发集合由 `pac/clients.py` 的 `CONNECTION_NAMES`
唯一定义：`codex`、`claude-code`、`nous`。连接名只是展示与审计标签，认证仍然
只看凭据摘要；`nous` 是领取一次性决策包的客户端，不写入任何客户端配置。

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

## 2.1 默认拒绝与授权证据（PAC-G01）

不变量：**没有明确授权，就没有读取与写入权限。**

1. 缺失 `client_policy` ⇒ 拒绝（`_policy` 回退为「无类别、不可写」）。
2. 没有明确列出读取类别 ⇒ 不授予任何类别，绝不等同于「全部」。
3. 没有明确要求写入 ⇒ 只读。
4. 创建连接的入口在没有授权证据时都不会隐式放行；MCP / Agent REST 不暴露任何
   创建或修改连接的工具（`pac/service.py` 白名单），只有 owner 会话可以。
5. 已有显式授权不被放宽或收窄，已有显式拒绝不被恢复；所有策略变更写 `config_audit`。

隐式授权入口的处理结果：

| 入口 | 谁能调用 | 之前 | 现在 |
|---|---|---|---|
| `profile.Store._policy` 缺行回退 | 所有读写路径（MCP/REST/进程内共用） | 全部类别 + 可写 | 无类别 + 不可写 |
| `store.backfill_default_deny_policy`（迁移 4，且每次打开存储调用） | 打开存储时自动 | 不存在 | 缺策略的画像连接补显式拒绝行 + 审计 `policy:backfilled-deny`；幂等；不触碰已有行 |
| `profile.Store.connect_user` | owner 的 `connect-apply`、开发脚本 | `can_write=True, categories=None` ⇒ 全部类别 | 类别必须明确列出，`can_write` 缺省为 False，非法输入抛 `ValueError` 且不创建任何东西（`explicit_policy`） |
| `store.Store.connect(profile=True)`（旧版低层入口） | 生产代码无调用（`connect-apply` 仅以 `profile=False` 调用；测试固定了这一点） | 写入全部类别 + 可写 | 写入显式全拒绝行并审计；只携带旧的「可触及画像」标记，不带授权 |
| `connect-preview`（管理页接口） | owner 会话 + CSRF | `can_write` 缺省 True，`categories` 可缺省 | 需要画像权限时 `categories` 必填，`can_write` 缺省 False；缺证据直接 400，不生成预览 |
| `client-policy-update`（管理页接口） | owner 会话 + CSRF | `can_write` 缺省 True | 缺省保持已存储的选择；没有策略行的旧连接缺省为只读 |
| `access_overview` 的 `legacy_fallback` | 管理页 | 展示为全部可读 | 展示为拒绝（与后端一致） |
| 连接表单（前端） | 浏览器 | 10 个类别全部预选 | 一个都不选；写入默认不勾选 |
| `scripts/repair_client_policy.py` | owner 命令行 | — | 唯一的恢复路径：必须点名一个客户端 ID，逐个恢复，审计 `policy:repaired`；没有批量模式 |
| `tools/real_client.py`、`scripts/verify_ui_screens.py` | 开发验证工具，只写隔离数据目录 | 已显式授权 | 不变；结构性测试要求其 `connect_user` 调用显式写出授权 |

`tests/test_g01_default_deny.py` 中的结构性守卫会在出现新的 `clients` / `client_policy` 写入点、
或任何生产代码以不带授权证据的方式创建连接时失败，迫使人工复核。

来源授权（`bus.grants`）是独立于画像策略的另一层显式授权：一个没有画像类别的连接，
只要所有者另外授予了某个来源集合，仍可读取该集合——这是所有者的显式决定，不是回退。

### 外部来源（localdir）的缓存生命周期

| 事件 | AI 可读缓存的结果 | 在哪里生效 |
|---|---|---|
| 文件被删除 / 改名 / 移出授权目录 | 下一次有效同步（完整清单）把条目标为 `deleted`，移出搜索索引，changes 流有 `deleted` 事件；派生自它的画像记忆对 AI 隐藏，所有者档案保留 | `bus.commit_page`（与新记录同一事务）、`profile._visible` / `_apply` |
| 撤销某个 AI 对来源的授权 | 立即不可读（不等同步）；确认过的派生记忆同时对该 AI 隐藏 | `bus.grants`（`acl`）、`profile._visible` |
| 来源不可访问（根目录不存在 / 变成链接 / 目录读不了） | `blocked`，错误码 `localdir_*`；不产生任何删除；暂停提供，所有者重新检查后才恢复 | `LocalDir` → `AccessDenied` |
| 普通同步失败（其它异常） | `pending`，错误码 `sync_error_*`；不产生任何删除；暂停提供，自动重试，成功后自动恢复 | `worker.step` → `bus.fail(suspend=True)` |
| 文件存在但读不出内容 | 条目保留但正文为空并标 `unreadable`，不提供旧内容 | `LocalDir.page` |
| 文件超过 1000 个 | 状态 `partial`；只提供已验证清单内的文件 | `LocalDir._scan` |
| 符号链接 / 目录联接 / 路径越界 | 从不跟随；真实路径必须在根目录之内；已缓存的文件被换成链接则撤下 | `LocalDir._is_link` / `_inside` |

用户在个人档案里自己创建的记录、已由所有者确认且不引用来源的长期记忆，不受来源删除或撤权影响；
待审队列里引用已撤下文件的提议无法被批准；已发放的决策包在认领时重新核对来源，失效即作废。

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
