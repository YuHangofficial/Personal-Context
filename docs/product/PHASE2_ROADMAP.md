# Phase 2 开发路线与验收门槛（P2-A … P2-F）

原则：每个阶段给出 功能范围 / 技术依赖 / 文件级任务 / 测试清单 / 完成条件
（DoD）/ 风险 / 回滚路径。**未经用户评审产品与视觉方案，不开始 P2-A。**

> 状态更新（Functional Alpha）：P2-A01 已交付——六大模块正式界面、
> AI 写入/读取闭环、`client-policy-update`、页面内采集提示词均已上线
> （接口见 PROFILE_API.md）。P2-A 其余验收门槛保留为后续阶段参照。

## P2-A：核心用户界面（六大模块基本框架 + 真实 AI 写入/读取闭环）

- 功能范围：基于现有 `pac/static/` 三件套落地新信息架构（总览叙事化、
  AI 写入三步流、AI 读取权限矩阵与视角预览、连接中心来源卡、设置分组、
  审核队列改版）；新增 `client-policy-update` owner 动作；采集提示词改为
  页面内生成（复用 `pac/collection.py`）。
- 技术依赖：Phase 1 Core（无新增后端语义）；`Store.preview`、`entry_deny`、
  `access-preview`、`config_audit`、`/api/audit` 全部已就绪。
- 文件级任务：
  - `pac/web.py`：`client-policy-update`（校验→`config_audit`）、
    `GET /api/action/collection-prompt`（或前端直接内嵌 `pac/collection.py`
    输出）。
  - `pac/profile.py`：`update_client_policy(client, can_write, categories)`
    （复用 `_policy` 校验，缺行时按默认拒绝方案处理——若迁移未批则拒绝
    修改并提示）。
  - `pac/static/index.html/app.js/style.css`：新面板与组件（权限矩阵、
    三步流、视角抽屉）；删除决策页以外的旧壳逐步替换。
  - `tests/test_phase2_ui.py`（新增，浏览器）：权限矩阵开关→后端生效；
    视角预览=真实读取；审核闭环；审计出现记录。
- 测试清单：NightOps 01 越权集（A2/T15 等）全过；新 UI 浏览器测试；
  `check_static.py`；隔离快照全量回归。
- DoD：所有 UI 数值来自真实 API；单条禁止/预览/审核在真实数据上可验证；
  权限变更进 `config_audit`；空/错/正常三态有测试。
- 风险：授权中心在默认拒绝迁移批准前必须显示旧回退提示（依赖决策 1）。
- 回滚：纯前端+两个可逆动作，回滚=revert 提交。

## P2-B：人生档案与复盘

- 功能范围：Markdown 渲染与编辑（只读为先）、时间线视图、双向链接
  （`related` 已有，补编辑 UI）、轻量图谱（SVG）、复盘流程（选主题与时间窗
  → 构建上下文 → 交给 AI → 复盘记录独立存储）。
- 技术依赖：`context.py`、`related` 元数据、决策包机制（复用）。
- 文件级任务：
  - 前端档案页（时间线/主题/详情/图谱/复盘向导）。
  - 复盘记录：决策点——复用 `decision_records`（kind=review）还是新增
    `reflection_records` 表（经迁移 5，附测试）。
  - 测试：复盘上下文只含用户选入范围（权限测试）；AI 分析绝不自动入画像
    （已有语义 + 新回归）。
- DoD：一条记录的完整时间脉络可读（版本链+关联）；复盘可独立保存、可删除。
- 风险：图谱交互复杂度——先做“轻量”静态图，不引入图数据库。
- 回滚：表迁移可逆性=迁移器事务 + 备份。

## P2-C：The Living Archive 视觉系统

- 功能范围：把 `docs/design/THE_LIVING_ARCHIVE.md` 的 token/组件/动效落到
  生产前端；深浅主题、键盘、减少动效、对比度达标。
- 技术依赖：无新依赖（CSS 变量 + 原生过渡）；原型即验收参照。
- 文件级任务：`style.css` token 化改造；组件类名统一（btn/card/badge/
  review-card…与原型一致）；`app.js` 主题持久化（本地设置，非 cookie）。
- DoD：六模块与 Red Pill 页视觉与原型一致；`prefers-reduced-motion` 生效；
  键盘全可达（浏览器测试）；中英混排检查截图。
- 风险：视觉打磨无限蔓延——以原型为冻结参照，差异需记录。
- 回滚：样式提交可整体 revert。

## P2-D：Windows 桌面产品

- 功能范围：方案 B 落地——薄壳（WebView2 宿主）+ PyInstaller onedir
  sidecar + Inno Setup；单实例、端口探测、launch ticket 自动登录、崩溃
  重启、托盘、升级/卸载（保留数据选项）。
- 技术依赖：WebView2 runtime（Win10 引导安装）；Inno Setup；PyInstaller。
- 文件级任务：`desktop/`（壳源码，新目录，不碰 `pac/` 语义）；
  `packaging/*.iss`；`main.py` 增加 `serve` 子命令（stdout 握手端口+ticket，
  仅新增不改既有命令）。
- 测试清单（打包冒烟）：无 Python/Node 环境安装；首次启动；MCP 客户端
  接入（真实 stdio 测试套件复用）；WindowsVault 在打包环境可用；升级不清
  数据；卸载保留数据选项。
- DoD：在干净 Windows 虚拟机完成 §10 全部安装验收。
- 风险：代码签名（SmartScreen）需用户决策；WebView2 兼容矩阵。
- 回滚：不迁移数据；旧启动方式（Start.cmd）保留至少一个版本。

## P2-E：Red Pill 与外部连接

- 功能范围：Red Pill 完整启用/预览/恢复/审计（策略快照=现有三张权限表
  的显式拷贝，关闭时写回并审计）；至少一个外部应用接入闭环（候选：QQ
  邮箱或本地文件夹，连接器已存在，补普通人向导与成功/失败反馈）。
- 技术依赖：`client_policy`/`entry_deny`/`bus.grants`、`config_audit`、
  `bus.connectors`。
- 文件级任务：Red Pill 动作（`redpill-enable/disable/preview`）与快照表
  （迁移 6）；来源向导页面；测试：启用/关闭往返权限完全一致；审计完整；
  失败路径不假装成功。
- DoD：Red Pill 全流程在真实数据上可演示；连接中心新增来源全流程可用。
- 风险：权限展开算法必须再次评审（哪些“全部”安全）；外部平台限流。
- 回滚：关闭=快照写回（本身即回滚）。

## P2-F：真实用户验收

- 范围：第二台 Windows 电脑安装；真实用户走 13 条旅程；记录理解障碍。
- DoD：全部旅程无阻断；用户无需帮助即可完成连接/审核/备份；问题清单
  转成 P2 修复项。

## 全局门槛

- 每个阶段结束：`git diff --check`、隔离快照全量回归、`check_static.py`、
  审计与权限回归集（tests/test_nightops_* 不变量）无退化。
- 不推送、零付费模型调用；测试产物一律写入临时目录。
