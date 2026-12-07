# Personal Context

**让你使用的不同 AI，都能在你的允许下了解你，不必每次从头介绍自己。**

Personal Context 是一个本地优先的个人上下文管理工具：你在自己电脑上维护一份
关于自己的长期资料（背景、偏好、目标、习惯……），再决定哪个 AI 可以读到哪
一部分。写入需要你逐条确认，读取由本机权限引擎执行，资料默认不离开这台电脑。

- **阶段**：Functional Alpha（0.2.0a1 发布候选，尚未公开分发）
- **平台**：Windows-first；本地 Python + FastAPI + 原生 JS + SQLite（WAL）
- **不依赖任何模型服务**：本工具不调用、也不要求配置任何模型 API Key

## 核心理念

1. **数据主权**：上下文默认只保存在本机；是否交给 AI、交给哪个 AI、交哪些
   内容，每一步都由你显式决定。
2. **写入要确认**：AI 提出的新认识、修改或删除，全部进入审核队列，未经你
   批准不会生效。
3. **读取有边界**：按 AI、按类别、按单条记忆三级控制，由后端强制执行；
   本地笔记永远不会被 AI 读到。
4. **来源可追溯**：每条记忆带来源、依据与版本历史；外部资料与应用连接
   都是只读的。
5. **诚实**：界面明确区分「已保存」「待确认」「读取成功」与「回答质量
   改善」，不把中间状态伪装成成功。

详见 [产品愿景](docs/product/PRODUCT_VISION.md) 与
[安全与数据边界](docs/SECURITY.md)。

## 当前功能（Functional Alpha）

正式界面为 The Living Archive 设计系统（[设计规范](docs/design/THE_LIVING_ARCHIVE.md)），
左侧竖向导航只有六个模块：

| 模块 | 功能 |
| --- | --- |
| 总览 | 上下文统计、最近更改、存储状态；「帮我做个决定」入口 |
| AI 写入 | 生成采集提示词；粘贴或选择 AI 记忆报告文件导入审核队列；逐条批准/驳回 |
| AI 读取 | 按 AI / 类别 / 单条记忆的真实权限管理，后端权限预览，连接撤销 |
| 人生档案 | 列表与时间线视图、搜索筛选、历史版本、修改删除、复盘记录 |
| 连接中心 | 连接 Claude Code / Codex；只读连接 GitHub、QQ 邮箱、飞书；导入 Markdown / 文本 / JSON 文件资料 |
| 设置 | 待确认的更改、拦截规则、分类管理、操作记录、数据管理（导出 / 备份 / 找回 / 旧版迁移）、Red Pill 说明 |

其中「做决定」（V7）是总览内的完整流程：为一个问题挑选只与它相关的资料，
逐条核对后生成一次性分享包——手动复制，或创建由指定 AI 用自身凭据领取
一次（15 分钟内有效）的授权。

### 明确尚未完成 / 明确不提供

- 没有「一键连接所有 AI」：每个 AI 单独连接、单独授权、单独验证。
- 没有统一的 AI 对话界面：你仍在自己的 AI 客户端里对话，本工具只提供
  读写通道与验证用语。
- 没有 Notion / 云端笔记等第三方双向同步；文件资料只是导入与只读连接。
- 没有 Windows 独立安装包（MSI/EXE）：目前通过 Python + Install.cmd 安装，
  Start.cmd 启动。桌面壳方案见
  [Phase 2 架构](docs/architecture/PHASE2_ARCHITECTURE.md)（计划中）。
- Red Pill（最大范围开放模式）仅保留设计说明，没有实现真实开关。
- 定时采集只生成提示词，本版本不会替你执行无人值守调度。
- 「默认拒绝」已实施（PAC-G01）：没有明确授权就没有读取与写入权限；旧版本里
  从未设置过权限的 AI 连接升级后保持拒绝，需要你逐个重新授权。细节与回退办法见
  [策略迁移计划](docs/engineering/policy-migration-plan.md)。

## 安装要求

- Windows 10/11，Python 3.11+（在 PATH 中）
- 无需管理员权限；无需模型 API Key

## 安装与启动

1. 双击 `Install.cmd`：创建独立虚拟环境并安装锁定版本的依赖
   （`requirements-lock.txt`）。
2. 双击 `Start.cmd`：启动本地服务并自动打开管理页（回环地址
   `http://127.0.0.1:8798`，不监听公网）。保持该窗口运行，页面与来源
   同步才会继续。
3. 按页面引导添加一条自我介绍，再连接一个 AI（Claude Code 或 Codex）。
   连接会先展示将要写入的配置内容，确认后才会改动你的 AI 客户端设置。

## AI 连接的实际支持情况

- 可签发的首类连接名：**Codex**、**Claude Code**、**Nous**，唯一定义在
  `pac/clients.py`。
- 可写入客户端配置的客户端：**Claude Code**（`~/.claude.json` 的 MCP 配置）与
  **Codex**（CODEX_HOME 或 `~/.codex` 的 `config.toml`）。**Nous** 是一次性决策包
  的领取客户端，只读取独立密钥文件，不写入任何客户端配置。
- 项目内的同名连接可能优先，实际读取必须按页面步骤验证。
- 读取与写入通过 MCP（`personal-context` 服务）或本地 REST 通道；接口见
  [PROFILE_API.md](docs/PROFILE_API.md) 与 [Agent 接入说明](docs/agent-integration.md)。
- 外部资料连接器（GitHub / QQ 邮箱 / 飞书）全部只读：不发送邮件、不修改
  仓库与账号内容。
- 真实客户端的真人交流验收尚未完成；「读取成功」只表示通道工作，
  不保证回答质量已经改善。

## 数据存在哪里

- 默认数据目录：`%LOCALAPPDATA%\PersonalAIContextPreview-V6`
  （可用环境变量 `PAC_DATA_DIR` 覆盖到独立目录）。
- 内容是本地 SQLite（WAL）与来源文件；AI 客户端配置写入其标准配置文件，
  每次修改前自动备份（`config-backups/`）。
- 外部应用的登录凭据保存在 Windows 凭据管理器，不进数据库、不进备份。
- 备份 ZIP 包含画像、来源、权限与原始资料，**不含** Agent 密钥、平台凭据
  或登录哈希；恢复只写入新目录。
- 启动入口会拒绝打开已发布预览版等其他构建的数据目录。

## 授权与隐私边界

- 授权最小化：类别授权 + 单条禁止 + 来源授权，三者都满足才可读。
- AI 写入永远需要你批准；删除同样走审核。
- 一次性决策分享不扩大任何既有授权，撤销只能阻止尚未发生的领取；
  已粘贴或已被领取的副本无法收回。
- 本工具只能保护自己的接口权限，无法防御取得同一 Windows 用户权限的
  恶意程序。
- 完整边界见 [SECURITY.md](docs/SECURITY.md) 与
  [access-control](docs/engineering/access-control.md)。

## 开发者

### 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q          # 全部回归（隔离临时数据）
.\.venv\Scripts\python.exe scripts\check_static.py   # 前端静态一致性检查
.\.venv\Scripts\python.exe scripts\verify_ui_screens.py --out %TEMP%\pac-ui-screens
```

- 测试通过 `conftest.py` 把所有环境变量（HOME/USERPROFILE/CODEX_HOME/
  LOCALAPPDATA/PAC_DATA_DIR）重定向到临时目录，绝不接触真实数据与真实
  AI 客户端配置。
- 截图、性能产物默认写入系统临时目录；需要保留时用
  `PAC_SHOTS_DIR` / `PAC_ARTIFACT_DIR` 或 `--out` 显式指定。
- 原先 4 个「默认拒绝迁移」xfail 占位测试已随 PAC-G01 转为真实通过的测试，
  不允许删除或放宽断言；`tests/test_g01_*.py` 覆盖默认拒绝、来源生命周期与
  最小前端适配。

### 目录说明

```
pac/          产品实现（存储、权限、协议、决策、连接器、总线、Web、前端）
tests/        自动化测试（单元 / 集成 / 真实浏览器 E2E）
tools/        测试与维护用 CLI（真实客户端驱动、MCP 调用、报告导入等）
scripts/      打包（package.py）、静态检查、官方 UI 验证
templates/    发给 AI 的规则与个人档案模板
docs/         接口契约、安全规范、工程规范、设计系统与产品文档
```

### 打包发布

`scripts/package.py` 按白名单打包为 ZIP 并生成带 SHA-256 的 MANIFEST，
拒绝疑似凭据与私有路径。**发布前必须先解决许可证问题**（见
LICENSE-PENDING.md）：本项目尚未选择开源许可证，当前仅限未公开的
发布候选，不得公开上传或再分发。

## 许可

许可证待定（LICENSE-PENDING.md）。在选定许可证并完成隐私审查前，
本仓库仅限授权范围内的评估使用。
