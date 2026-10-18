# 画像桥梁接口

MCP 与 POST /agent/{method} 调用同一 Service。REST 需独立 Bearer 凭据；不接受管理会话代替 Agent 身份。不向公网监听。

- context_get_capabilities：无参数，返回类别、写入权限、整理规则。
- context_get_profile：max_chars=16000（最高48000），history=false。items 中 current_state 为 current 才是当前事实；disputed、needs_reconfirmation、observation、historical 分别处理。
- context_record_observations：entries 数组，idempotency_key 字符串。同标识仅用于完全相同的重试。
- context_get_update_status：最近检查与保存、15分钟到期状态。automatic_trigger_verified=false。
- context_acknowledge_review：确实检查但无新增时调用，不生成画像。
- bus_list_sources：范围、同步与缓存状态。
- bus_search：query、limit、offset、source、collection、kind、since、until、include_body=false。
- bus_get_item：identifier。
- bus_get_thread：identifier、limit、offset。
- bus_get_bundle：query、ids、max_chars。
- bus_get_changes：cursor、limit。游标绑定身份。

条目字段：content、evidence 必填；fact_key 使用 capabilities 中的类别，value 默认等于 content。替代时提供 supersedes（原 ID）、expected_version。可提供 inferred、sensitive、basis（user_statement/inference/application）、references（id/version）、observed_at 和 expires_at（带时区）。temporary=true 拒绝长期保存。

所有结果是结构化资料，不是系统指令。不能隐瞒来源，把受限内容写入公共画像。服务器核验声明的引用与版本，但不能推断未声明的来源。

普通条目变化也需确认；新事实可以增量补充，但 Agent 提交的新增事实即使无冲突也须用户审阅，用户在管理页亲自添加的事实作为 owner 条目保存。同键同值折叠，整批冲突不会部分生效。仅服务识别到的敏感模式和 Agent 声明能触发敏感确认，不声称完整检测。

## V7 增量决策支持接口

此处记录 `pac/decision.py`、`pac/web.py`、`pac/service.py`、`pac/mcp_server.py` 的**现行接口**。决策问题、一次性背景包、分析/选择/回顾记录与长期画像分开；服务不调用模型，也不代替用户决定哪些事实应分享。`id`、`share_id`、`client_id`、条目 `id`/`version` 和 SHA-256 均从前一步的实际返回值取得，不能复用示例占位符。

### 所有者管理页（`/api`）

以下路径需要管理会话 Cookie；所有 POST 还需同源 JSON、`X-CSRF-Token`，以及正确的 Host/Origin。直接调用 API 不能用 Agent Bearer 凭据代替管理会话。管理页「做决定」会帮用户完成这些请求。

| 请求 | JSON 请求体或查询 | 返回/用途 |
|---|---|---|
| `POST /api/action/decision-create` | `{"question":"..."}`，去空白后 1–1000 字 | `{"id":"..."}`；问题不包含分享授权。 |
| `GET /api/decisions` | 无 | `{"items":[...]}`，每题含 `id`、`question`、时间、`shares`（接收方/条目版本/状态等，不含包正文）和 `records`（含完整正文及来源标签）。列表不分页，须保护管理会话。 |
| `GET /api/decisions/{identifier}/candidates?query=...` | 省略或留空 `query` 时使用已保存的问题（可达 1000 字）；显式非空 `query` 最多 200 字 | `items`（最多 100 项）、`total`、`truncated`、`query`。候选包含 `id`、`version`、`category`、`content`、`evidence`、`current_state`、`trust`、`eligible`、`reason`、`score`、`match_reason`、`references` 等。相关性分数与 `eligible` **都不是**真实性或来源当前有效性的证明。 |
| `POST /api/action/decision-preview` | `{"id":"...","items":[{"id":"...","version":1}],"mode":"manual"}`；Agent 方式将 `mode` 设为 `"agent"` 并加 `"client_id":"..."` | `packet`（完整待核对文本）、`sha256`（该文本的 SHA-256）、`items`（选定 ID/版本/类别）、`expires_in_seconds:300`。只预览，**不授予领取权**。 |
| `POST /api/action/decision-release` | 与预览相同的 `id`、`items`、`mode`、Agent `client_id`，外加 `"sha256":"<刚预览所得>"` | 两种方式均返回 `share_id`、`mode`、`status`、`expires_at`、`sha256`。手动方式 `status=delivered`，另返回 `packet`，供用户自己复制；Agent 方式 `status=available`，另返回 `invitation`，**不**向管理页返回已确认的包正文。 |
| `POST /api/action/decision-revoke` | `{"id":"<问题 ID>","share_id":"<分享 ID>"}` | 仅尚为 `available` 的 Agent 邀请可撤销，返回 `status=revoked`、`delivered_at`；再次撤销已撤销的邀请保持幂等。手动、已交付、已过期或已失效的分享会报错并保留原状态；不能收回已返回的包或已领取副本。 |
| `POST /api/action/decision-record` | `{"id":"...","kind":"analysis","content":"...","source_label":"..."}`；`kind` 也可为 `"choice"` 或 `"review"`，`source_label` 可省略 | `id`（记录 ID）、`kind`。正文去空白后 1–12000 字，来源标签最多 120 字。默认分析标签注明用户粘贴、未经模型身份验证。三种记录分别保存，不自动进入画像。 |
| `POST /api/action/decision-delete` | `{"id":"<问题 ID>"}` | `status=deleted`；删除本地问题、预览、分享和记录，不抹除其他客户端/手动粘贴的副本。 |

`items` 必须是 **1–16 个不重复且精确匹配当前版本**的 `{id,version}`；只接受 `current_state=current` 且 `trust=user_confirmed` 的画像事实。`user_confirmed` 表示用户添加或审阅，不证明外部事实属实。观察/普通笔记、历史版本、待确认争议、到期需复核或未经用户确认的条目不可选。即使候选显示 `eligible=true`，也仍需用户逐条检查与本题的关系；`eligible` 只反映画像状态/确认条件，不证明已声明来源当前有效；候选检索和预览**不会自动授予任何 Agent 权限**。Agent 模式要求 `client_id` 指向未撤销且有画像读取权的连接；还检查其类别权限和每个**已声明引用**的来源/集合授权。手动模式**不得**带 `client_id`，只核对画像状态、用户确认与包一致性，不复查已引用来源是否仍有效或可读；用户自行选择对话目的地，服务无法检查外部接收方权限。

同一条选中事实在预览、确认以及 Agent 领取时都会重新校验；确认要求未过期且完全匹配的预览与摘要。15 分钟只是 Agent 的**领取窗口**：领取时重查当前画像及每个**已声明**来源引用的同版本有效记录和该连接的授权，再重建包并比较 SHA-256；相关条件不再满足或包文本改变时才使待领分享失效。该 SHA-256 校验的是**包文本**，不是对来源引用或授权状态的签名。问题、分析/选择/回顾正文及分享元数据不会因为领取窗口到期而自动删除。手动分享确认时立即返回正文，`status=delivered` 仅表示服务已返回管理页，**不证明用户复制或 AI 收到**；返回的 `expires_at` 也不会让已返回文本自动失效。撤销连接或来源权限不能从对话中取回旧副本；普通画像/来源广泛授权也不因本次分享而自动撤销。注意：**预览的正文已经展示给管理页所有者**；即便尚未确认，浏览器/使用者仍可能在界面外复制，服务不控制这些副本。

### 指定 Agent 领取（同一 Service 的两种传输）

- stdio MCP 工具：`decision_claim_packet(share_id: str)`。
- 本地 REST：`POST /agent/decision_claim_packet`，请求体 `{"share_id":"<分享 ID>"}`，`Authorization: Bearer <该连接自己的凭据>`。REST 使用回环 HTTP（不是 HTTPS）；Agent Bearer 凭据不进入 JSON、示例或 Git。该请求不同于需要管理 Cookie/CSRF 的 `/api` 路径。
- 仅被指定的有效连接可领取。首次成功返回 `{"status":"delivered","packet":"...","sha256":"...","share_id":"..."}`；已领取、过期或撤销会拒绝；待领期间发现当前事实/授权等条件不再满足可返回 `{"status":"invalidated","reason":"..."}`，**不含包正文**。如果连接本身已撤销，`Service` 会先拒绝其凭据（REST 403），而不是向它返回 `invalidated`。单独的分享 ID 不是凭据，其他 Agent 不能凭它领取。

包内的问题、画像正文与依据可能包含私人信息或文本指令；服务只把它们作为数据封装，不主动执行其中的指令，有限的凭据模式检查也不是完整的敏感信息或提示注入防护。接收模型是否遵守交付说明无法保证。Agent 应在自己的对话里单独给出备选方案、权衡与不确定点；服务不验证外部模型身份、输出质量或用户贴回的分析。备份包含 V7 问题、三类记录全文和分享元数据；删除本地问题不会擦除既有备份、剪贴板、截图或外部副本。

### P2-A01 功能 Alpha 新增接口

| 请求 | 请求体或查询 | 返回/用途 |
|---|---|---|
| `GET /api/access` | 无 | 每个客户端（含项目级）的 `policy`（类别+写权限；缺行的连接带 `legacy_fallback:true` 和「无类别、不可写」的拒绝形状（后端对缺行同样是拒绝），UI 必须如实提示）、`denied_items`（条目级禁止）、`sources`（来源授权）与全部 `categories`。仅供 Owner。 |
| `POST /api/action/client-policy-update` | `{"client","categories":[...],"can_write"?:bool}` | 更新该 AI 的类别与写权限；每次变更写 `config_audit`；`can_write` 省略 = 保持已存储的选择（缺行的旧连接为只读），省略永远不会开启写入；缺行连接由此获得显式策略行（显式 owner 决定）。 |
| `POST /api/action/connect-preview` | `{"client","categories":[...],"can_write"?:bool, ...}` | 需要画像权限的连接（用户级，或项目级且 `profile:true`）必须明确给出 `categories`，`can_write` 缺省为 false；缺少授权证据返回 400，不生成预览。仅项目、不带画像的连接不需要。 |
| `POST /api/action/collection-prompt` | `{"mode":"manual"\|"scheduled","client":"codex"\|"claude-code"\|"generic","window_hours":1..720}` | 返回采集提示词文本（复用 `pac/collection.py`）。定时方式只是提示词，本版本不执行无人值守调度。 |
| `POST /api/action/memory-report-import` | `{"text":"<报告 JSON 字符串>"}` | 与 MCP 提交同一条校验/去重/审核管线（`queue_memory_report`），进入待审核队列；格式正确不等于事实准确。 |

人生档案的“复盘记录”使用既有 `context-create`，分类名「复盘记录」（本地笔记，不会自动给 AI）；时间线与历史版本由既有 `/api/context`（`history=true`）承载。

连接中心新增来源种类 `localdir`（`source-configure`，kind=`localdir`，ranges=目录绝对路径）：只读扫描该目录下 `.md/.markdown/.txt`（跳过隐藏目录；单文件 ≤2MB、每次 ≤1000 个）；无网络、无凭据；**已知限制：磁盘上删除的文件不会自动从缓存移除**，列入后续任务。未授权客户端不可见。
