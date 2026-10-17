# Phase 2 软件架构与桌面封装

基于真实仓库代码（`pac/web.py`、`pac/service.py`、`pac/connections.py`、
`pac/transfer.py`、`main.py`、`pac/static/*`）比较桌面路线并给出推荐。

## 1. 现状（可复用资产盘点）

| 资产 | 事实 |
|---|---|
| Owner REST | `/api/*` 全套：登录（admin-login.key + 一次性 launch ticket + CSRF Cookie 会话）、state/profile/context/overview/decisions/audit、`/api/action/*`（40+ 动作） |
| Agent 面 | `POST /agent/{method}`（Bearer）+ MCP stdio 14 工具；`pac/errors.py` 结构化错误码 |
| 安全中间件 | Host/Origin/CSRF/CSP/体积上限/回环绑定——桌面版全部原样生效 |
| 客户端配置 | `connections.plan/apply/restore`：预览→备份→原子写入→回滚（写 `.claude.json`/`.codex/config.toml`） |
| 备份/迁移 | `transfer.backup/restore/migrate_sources`：SHA-256 清单、恢复强制重授权 |
| 前端 | 原生 JS 单页应用（无框架无构建），三静态文件；已含总览/上下文库/审核/连接/来源/设置/决策 |
| 启动 | `main.py manage`：绑定回环端口→写 login key→launch ticket 自动登录→拉起 uvicorn+同步 worker |
| 数据目录 | `pac/runtime.py`：`PAC_DATA_DIR` 覆盖 + FORBIDDEN_DATA_DIRS 防误开 |

硬性约束：**SQLite 唯一写者是 Core 进程**；桌面壳绝不
直接打开数据库（WAL 与锁序安全）；锁序 memory→bus 不变；审计通道不变。

## 2. 路线比较

### 方案 A：Tauri + React/TypeScript + 现有 Python Core
- 复用率：Core 100% 复用；前端 0%（需重写为 React）。
- 打包：Rust 壳 + WebView2（Win11 内置）+ PyInstaller sidecar + Inno Setup。
- 前端 DX：优（TS/组件化）；但需引入 Node 工具链与长期双前端维护。
- IPC：可选命令桥（每个 owner 操作要写桥=复制一层 API，代价过高、已被否决）
  或仍走回环 REST（则 React 前端无优势）。
- 风险：为未验证的 UI 需求引入最大复杂度；现有 3100 行前端与全部 E2E 测试
  的价值折损。
- 体积/复杂度：高（Rust+Node+Py 三链）；开源维护难度高。
- 结论：仅在决定重写前端时才值得，本轮不推荐。

### 方案 B：轻量 WebView 桌面容器 + PyInstaller Python Sidecar + 现有前端 ★推荐
- 复用率：**Core、REST、中间件、前端三件套、E2E 测试全部复用**（最高）。
- 桌面容器：**WebView2 宿主**（Windows 自带；宿主可以是最小的原生壳——
  用 C#/.NET WinForms/WPF 或 Rust+webview2-com 的轻壳；不需要 Node）。
  UI 渲染现有 `pac/static/*`，通信=现有回环 REST 全套，安全边界与 Phase 1
  完全一致（Host/Origin/CSRF/CSP 原样生效）。
- 打包：PyInstaller onedir 把 `main.py`+`pac/`+静态文件+`.venv` 依赖打成
  sidecar（含 uvicorn/Starlette/SQLite）；壳+sidecar 由 Inno Setup 装成
  桌面应用。无 Python/Node 环境要求（onedir 自带解释器）。
- 启动体验：壳拉起 sidecar（隐藏窗口）→ 回环随机端口探测 → launch ticket
  自动登录 → WebView 直接进入总览。用户永远不见终端/localhost。
- 升级/卸载：Inno Setup；卸载默认保留数据（勾选才删）；升级不清数据。
- 体积：约 100–150 MB（onedir），可接受；维护面=一个薄壳（无业务逻辑）。
- 跨平台：壳逻辑抽象（后续可换 macOS WKWebView 宿主），Core 与前端天然
  跨平台；本阶段只承诺 Windows。
- 风险：WebView2 在旧 Win10 需引导装 runtime（Tauri 同）；PyInstaller 下
  WindowsVault（凭据管理器）需打包冒烟验证（列入 P2-D 测试清单）。

### 方案 C（补充）：Electron 壳 + Sidecar
仅当未来需要深度 OS 集成且愿意接受 ~200MB 体积与更高维护面时考虑；本轮
不推荐（WebView2 已是系统组件，Electron 多带一个 Chromium）。

**最终推荐：方案 B**。理由：与“不得推倒重来”一致——它让 Phase 1 已证明的
每一条安全边界、每一个测试原样继续有效；前端可用最小改动演进（先以现有
三文件承载新 IA，再逐步组件化），桌面壳无业务逻辑、可随时替换。

## 3. 生产接口 ↔ UI 映射（P2-A 直接使用）

| UI 面板 | 生产接口（现状） | 状态 |
|---|---|---|
| 总览 | `GET /api/overview`、`/api/profile`、`/api/state` | 已实现 |
| 待审核卡片 | `GET /api/state`（pending）、`POST /api/action/review` | 已实现 |
| AI 写入-采集卡片 | `tools/collection_prompt.py`（CLI→P2-A 改为 `GET /api/action/collection-prompt` 或前端内嵌）+ `POST /api/action/import-memory-report`（现有 import 路径） | 提示词已实现；UI 待开发 |
| AI 读取-连接管理 | `connect-preview/connect-apply`、`revoke` | 已实现 |
| AI 读取-类别/条目权限 | `entry-deny`、`entry-allow`、`client_policy`（无 owner 更新接口，P2-A 需新增 `client-policy-update` 并走 `config_audit`） | 部分 |
| AI 读取-授权预览 | `access-preview` | 已实现，UI 待开发 |
| AI 读取-审计 | `GET /api/audit` | 已实现 |
| 人生档案 | `GET /api/context*`（history/tag/kind/sort）、`related` 字段 | 已实现，视图待开发 |
| 复盘 | 复用 `context-list`/`bus.bundle` + 决策包（`decision-*`）或新增复盘记录（P2-B 决策点） | 待开发 |
| 连接中心 | `source-configure/diagnose/schedule/grant/authorize`、`/api/state` sources | 已实现 |
| 设置 | `backup/restore/migration-*`、`block/unblock`、`category-*`、`import-*`、`export-build` | 已实现 |
| Red Pill | 基于 `client_policy`/`entry_deny`/`bus.grants` 快照+写回（新动作，全程 `config_audit`） | 仅设计 |

**默认拒绝依赖**：授权中心 UI 以 Default Deny 为目标模型；在
`policy-migration-plan.md` 获准实施前，UI 必须把“无策略行=旧版全量兼容”
显式提示，不得新增依赖旧回退的代码路径。

## 4. 运行时进程生命周期（方案 B）

1. **启动**：壳检查单实例（命名互斥）→ 探测空闲回环端口 → 拉起 sidecar
   （stdout 握手：端口+launch ticket）→ WebView 加载 `https`… 不，加载
   `http://127.0.0.1:<port>/#launch=<ticket>`（机制现成）→ 隐藏 sidecar 窗口。
2. **IPC/认证**：UI↔Core 即现有 REST（Cookie 会话+CSRF）；壳↔sidecar 仅
   进程管理（stdin/stdout 控制协议），壳不碰数据、不碰业务 API。
3. **数据目录初始化**：首次启动向导选位置 → 写入 shell 配置 → sidecar 以
   `--data-dir` 启动；FORBIDDEN 目录校验沿用。
4. **意外退出恢复**：壳监控 sidecar 心跳；崩溃→记日志→自动重启→WebView
   重连（重放 ticket 或重新登录）；连续失败→提示看日志与“安全模式”。
5. **关闭**：壳发停止信号→sidecar 停止同步 worker 并退出→壳退出；数据由
   SQLite WAL 保证一致。
6. **升级**：Inno Setup 覆盖程序文件；数据目录不动；首次启动跑迁移器
   （幂等）。
7. **卸载**：默认保留 `%LOCALAPPDATA%\PersonalAIContext`；“同时删除我的
   数据”需二次输入确认；卸载提示备份。
8. **备份恢复**：设置页现有备份/恢复流程（含校验）；恢复只进新目录。

## 5. 安全与数据面

- 回环绑定、Host/Origin 校验、CSP、CSRF、launch ticket 全部沿用——桌面版
  不引入新的信任边界。
- 壳无业务权限；即使壳被替换，Core 的权限判定不变。
- 凭据继续走 Windows 凭据管理器（P2-D 打包冒烟项）。
- 已知边界不变：不防御同一 Windows 用户权限的恶意进程。
