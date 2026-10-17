# Phase 1 交接文档 —— Reliable Personal Memory Core

面向未参与开发的新工程师：读完本文即可接手。
项目为 Windows-first 本地 Python/FastAPI/原生 JS/SQLite-WAL 应用；无远程依赖、
无模型调用、无公网监听。所有数据在本地；连接器只读。

## 1. 目录结构与代码入口

```
D:\pac\PersonalAIContextPreview-v6          ← 唯一活跃开发副本（分支 v6-mission）
├── main.py                CLI：manage（管理页+同步）/ mcp（stdio）/ doctor
├── Start.cmd / Install.cmd   Windows 入口；bootstrap.py 装依赖
├── pac/
│   ├── store.py           Memory Core：memory 版本链、batches 审核、幂等、事件、
│   │                      schema_version 迁移器、config_audit、entry_deny
│   ├── profile.py         Store 子类：画像语义、类别策略、来源继承、valid_from/
│   │                      related、时段重叠标记、权限预览、条目级禁止
│   ├── service.py         MCP 与 REST 共用的白名单契约（14 操作）
│   ├── mcp_server.py      14 个 MCP 工具（含 decision_claim_packet）
│   ├── errors.py          结构化错误码映射（仅 Agent 传输层）
│   ├── web.py             FastAPI：owner 会话/CSRF/Host/Origin/CSP；/api/*；/agent/*
│   ├── context.py         上下文库：分类/标签/搜索/导入/导出（复用 Store.save）
│   ├── protocol.py        记忆报告协议 v1：只校验格式，不读语义
│   ├── collection.py      Mode A/B 采集提示词生成器（只产文本）
│   ├── decision.py        V7 决策包（与长期画像分离；一次性领取；bus 写锁）
│   ├── bus/               外部资料总线：sources/collections/grants/FTS5/租约同步
│   ├── connections.py     写 AI 客户端配置（预览→备份→应用→还原）
│   ├── sources.py         owner 来源配置/文件导入/授权（含审计）
│   └── transfer.py        备份/恢复/旧版来源迁移（sha256 清单；锁序 memory→bus）
├── tools/                 import_memory_report.py / collection_prompt.py / mcp_call.py …
├── tests/                 29+ 测试文件；test_phase1_*.py 为本阶段新增
├── docs/engineering/      Phase 1 工程文档（本目录）
└── reports/               v1–v6 历史报告与截图（生成产物，本地勿重跑其写者）
```

## 2. Memory Core 关键模块

- **写入唯一入口** `Store.save(token, scope, entries, idempotency_key, ...)`：
  校验 → 幂等比对 → 冲突检测 → 事务内 `_apply`。AI 写入一律进 `batches`
  （pending），owner 批准后 `review()` 应用。绝不静默覆盖：更新=新版本行。
- **读取视图** `profile.profile()`/`Store.preview(client_id)`：同一 `_profile_view`
  构建；`_visible` 逐条判定（类别策略 → 条目级禁止 → 来源授权）。
- **时间语义**：`observed_at`（何时得知）/ `valid_from`（事实成立）/ `expires_at`
  （适用截止，到期=needs_reconfirmation）。时段重叠的替代提案显式标记。
- **关联引用** `related`：`[{id,version}]` 须为最新版本；提交与批准两次复核；
  替换不带时继承旧关联。来源引用 `references` 同理（bus 侧核对授权）。

## 3. SQLite 数据结构与迁移

- `memory.sqlite3`：结构见 `memory-schema.md`；由 `pac/store.py` 迁移器管理，
  当前 `LATEST_SCHEMA=3`（基线→补列→entry_deny）。**新增表/列必须写成迁移**
  （幂等、事务内、未知版本拒绝），不得再写临时 `ALTER`。
- `bus/bus.sqlite3`：来源总线，schema_version=4；对象以 sha256 存 `bus/objects/`。

## 4. 权限引擎

- 主体：owner（Cookie+CSRF）与 AI（Bearer → digest 查 clients）。自报身份无效。
- 三层判定（读取时）：`client_policy`（类别×写权限）→ `entry_deny`（条目级
  禁止覆盖类别允许）→ `bus.grants`（来源/集合 + 集合状态）。
- 预览：`Store.preview(client_id)` 复用真实视图，不计入 last_read_at/访问日志。
- 审计：`access_log`（Agent 调用）+ `config_audit`（owner 动作），只存元数据。

## 5. MCP / REST 接口

- MCP（stdio）：14 工具，`main.py mcp --key-file <凭据文件>`；连接时用
  `main.py` 的 manage 流程生成凭据与客户端配置。
- REST：`POST /agent/{method}` + Bearer；失败响应 `{"error","code"}`
  （码表见 `api-contracts.md`）。Owner 接口一律在 `/api/*`（Cookie+CSRF）。
- 完整契约：`docs/PROFILE_API.md` + `docs/engineering/api-contracts.md`。

## 6. Mode A/B 采集提示词

```powershell
.\.venv\Scripts\python.exe tools\collection_prompt.py --mode a --client codex --window-hours 24
.\.venv\Scripts\python.exe tools\collection_prompt.py --mode b
.\.venv\Scripts\python.exe tools\collection_prompt.py --sample-report
```

Mode A 给带定时任务的 AI；Mode B 粘贴到任意对话后把 JSON 导入管理页
「导入记忆报告」或 `tools\import_memory_report.py <report.json> --data-dir <目录>`。
导入与 MCP 提交走同一校验/去重/权限/审核管线。**真实模型是否遵循提示词未经验证。**

## 7. 审核队列使用

管理页「设置 → 待确认的更改」：卡片区分 建议新增/修改/删除，展示现在的说法、
建议改成/将被移除的内容、提出者、依据与理由；「对，记住这些」/「不对，别记」
即 owner 批准/驳回（`/api/action/review`）。「设置 → 最近的操作记录」显示
Agent 调用与配置变更审计（元数据）。三种审查记录（分析/选择/回顾）在决策页。

## 8. 开发与测试命令

```powershell
cd D:\pac\PersonalAIContextPreview-v6
.\.venv\Scripts\python.exe -m pytest -q                              # 全量（约 8 分钟）
.\.venv\Scripts\python.exe -m pytest tests/test_phase1_access.py -q  # 单套件
.\.venv\Scripts\python.exe main.py --data-dir <隔离目录> manage --port 8799 --test-mode
.\.venv\Scripts\python.exe main.py doctor
.\.venv\Scripts\python.exe scripts\check_static.py
```

**重要**：本地不得直接跑会写 `reports/` 产物的用例（6 个截图/性能用例）——
工作树中 16 个生成产物处于用户已修改状态，必须保留。全量回归在
`%TEMP%` 的隔离快照副本中执行：

```powershell
$snap = Join-Path $env:TEMP ('pac-snap-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $snap | Out-Null
Get-ChildItem -Force . | Where-Object { $_.Name -notin '.git','.venv','.pytest_cache','__pycache__' } | Copy-Item -Destination $snap -Recurse
Set-Location $snap; & 'D:\pac\PersonalAIContextPreview-v6\.venv\Scripts\python.exe' -m pytest -p no:cacheprovider -q
```

## 9. 备份与恢复

管理页「设置 → 备份与找回」：备份 ZIP（memory+bus+objects+清单，不含凭据；
恢复后 AI 全部重新授权、平台重新连接）。恢复只写入新目录。旧版来源迁移在
「连接资料」：按来源复制并在目标库重新授权；同 ID 客户端的旧授权跳过（审计可见）。

## 10. 已知限制（不冒充已解决）

- 真实外部模型行为（是否调用 MCP、是否遵循提示词/指令模板）**NOT RUN**，
  零模型预算；协议层传输有真实 stdio/HTTP 测试。
- 自动触发不存在（`automatic_trigger_verified=false`）；不记录规则是文本匹配。
- 服务不防御同一 Windows 用户权限的恶意进程；不识别语义改写。
- 已交付副本（粘贴/导出/备份/截图）不可召回；删除是逻辑删除+WAL checkpoint，
  非取证级擦除。
- 备份恢复后客户端需重新连接（设计如此）；MCP 错误串无结构化 code（REST 有）。

## 11. 下一阶段建议

- Phase 2 候选：真实模型行为实验（需用户批准预算）；条目级禁止与权限预览的
  Owner UI；MCP 错误串带 code；审计分页；语义级去重（模型辅助，需授权）。
- 不要：重写 Memory Core、引入前端框架、公网部署、自动 Push。
