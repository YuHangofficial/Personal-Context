# The Living Archive — 视觉与交互设计系统

**设计方向**：现代 Claude 式交互精度（参考 [open-claude-ui](https://github.com/Caho1/open-claude-ui)
的层级表面、精确圆角、状态反馈、非线形淡出）× 19 世纪书卷档案美学。

关键词：Editorial · Archival · Scholarly · Warm · Elegant · Timeless · Precise。
用户打开软件的感觉：**在阅读一座不断生长的个人档案馆**，而不是企业后台。

红线：不堆砌花纹、不蒸汽朋克、不拟物、无花哨玻璃特效、无不可读装饰字体。

## 1. Design Tokens（原型与 P2-C 落地使用）

### 颜色（浅色 = 羊皮纸；深色 = 夜读档案室）

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--canvas` | `#f4efe4` | `#171310` | 页面底 |
| `--surface` | `#faf6ec` | `#201a15` | 卡片/面板 |
| `--elevated` | `#fffdf6` | `#292119` | 弹层/悬浮 |
| `--ink` | `#2c241b` | `#ece2d0` | 主文字 |
| `--ink-muted` | `#6b5d4a` | `#a99a83` | 次级文字 |
| `--line` | `#d8cbb4` | `#3a3128` | 细边框/分隔（hairline 用 1px+低对比） |
| `--bronze` | `#9a7b3f` | `#c9a25d` | 主强调/焦点/链接 |
| `--wine` | `#6e2b33` | `#b45a66` | 危险/Red Pill/删除 |
| `--ok` | `#4f6d4a` | `#7f9a74` | 成功/已批准 |
| `--warn` | `#a5712a` | `#c9965a` | 待确认/提醒 |

对比度：正文对 canvas ≥ 4.5:1（`--ink` 满足）；UI 组件边界 ≥ 3:1；禁用态
用透明度但保留可读性。Red Pill 启用态的全局提示用 `--wine` 描边 + 文字角标。

### 圆角 / 阴影 / 层级

- 卡片 `10px`、输入与按钮 `8px`、胶囊 `999px`、书签角标 `3px`。
- 阴影只用于弹层（`0 2px 12px rgba(44,36,27,.14)`）；卡片靠 1px `--line`
  边框分层，不用大投影（档案纸感）。
- 表面层级：canvas → surface → elevated（浅色逐级变亮、深色逐级变亮变暖）。

### 间距与栅格

4px 基准：`4 / 8 / 12 / 16 / 24 / 32 / 48`。页面左右留白 ≥ 24px；卡片内边距
16px；档案时间线的日期列固定 96px。所有尺寸用 rem（根 16px），Windows 缩
放 100–200% 不破版。

## 2. Typography（中英混排）

- **正文/UI**：`"Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", sans-serif`
  —— 中文黑体、拉丁 Segoe，行高 1.6；正文 14–15px。
- **标题/档案标题**：`Georgia, "Songti SC", "SimSun", serif` —— 仅用于页面大
  标题、档案条目标题与时间线年份，营造书卷气；正文绝不使用衬线（可读性优先）。
- **数字/代码/凭据**：`Consolas, "Cascadia Mono", monospace`，用于版本号、
  分享编号、时间戳与高级模式字段。
- 规则：标题字重 600（衬线不堆叠）；数字与拉丁词两侧加空格处理由组件完成；
  长中文段落 `text-align: justify` 关闭（保持左对齐，避免间隙）；中英文混排
  行距统一 1.6。

## 3. 组件库（P2-C 落地清单）

| 组件 | 关键规格 |
|---|---|
| `Button` | 4 尺寸（sm/md/lg/icon）× 5 变体（primary=bronze 实底白字、quiet=无底、
  danger=wine、outline=1px line、ghost）；按压位移 1px；焦点环 bronze 2px offset 2px |
| `Card / Sheet` | 1px `--line` 边框 + surface 底；可选左上档案标签（`ArchiveTag`） |
| `Badge` | 状态胶囊：`current` 铜金描边 / `pending` 琥珀 / `disputed` 酒红 / `historical` 灰 |
| `SegmentedControl` | 999px 胶囊，滑块 240ms ease-out；键盘左右切换 |
| `Field` | 标签 13px ink-muted + 输入 8px 圆角 1px 边框；错误态 wine 边框 + 文案；必填星号 bronze |
| `Toggle` | 40×22 胶囊；开=bronze 实底；`aria-checked`；禁用态不隐藏说明 |
| `Dialog` | elevated 层 + 遮罩（深色 rgba .42）；确认对话框标题衬线；ESC/遮罩关闭可配置 |
| `Toast` | 右上角，`role=status`；成功/错误图标内联 SVG；4.5s 自动消失 |
| `ReviewCard` | 对比卡：上“现在的说法”下“建议改成”，中间 1px line；删除建议显示“将被移除的内容”；底部提出者+依据摘要 |
| `PermissionRow` | 每条记忆一行：标题+来源徽标+`Toggle`；被禁止行显示 wine 描边 |
| `Timeline` | 左侧 96px 日期列 + 2px 铜线 + 节点 8px 圆；月分组标题衬线 |
| `EmptyState` | 居中衬线标题 + 一句引导 + 一个 primary 按钮（不显示数据库数量） |
| `Skeleton` | 加载态用 surface 色块 1.2s 呼吸，替代转圈 |
| `PromptCard` | 采集提示词卡片：等宽文本 + “复制”按钮 + 结果粘贴区（两步卡） |
| `NavRail` | 72px 宽窄导航：图标+10px 文字；选中态 bronze 左侧 2px 竖线 |

## 4. Motion System

- 微交互（hover/按压/开关）：120ms `ease-out`。
- 面板/页面切换：200ms 透明度+4px 位移，**无**滑动全屏。
- 审核批准后卡片“归档”动画：卡片高度收起 240ms + 左上角盖“已归档”章印
  （CSS 实现，不做拟物纹理）。
- `prefers-reduced-motion: reduce`：全部瞬时、无位移。
- 不引入 Framer Motion 级依赖；P2-C 用 CSS 变量+原生过渡实现（原型即证明）。

## 5. Navigation / 布局

- 左 `NavRail`（六模块 + 底部 Red Pill 状态灯）；顶栏 = 页面标题（衬线）+
  面包屑 + 主题切换 + 待确认角标。
- 总览：三栏叙事布局——左“现在的你”（画像摘要卡组）、中“最近发生的事”
  （时间线）、右“待你确认 / 已连接的 AI / 值得复盘”（卡片栈）。
- 记忆采集：三步流（给 AI 一张卡片 → 它带回来的报告 → 你逐条决定），
  顶部 Stepper（1 生成 / 2 导入 / 3 审核）。
- AI 读取：左 AI 列表 → 中权限矩阵（类别×条目）→ 右侧“以这个 AI 的视角看”
  抽屉；顶部一键撤销。
- 人生档案：左主题树（分类/人生阶段）→ 中条目列表（时间线模式/图谱模式切换）
  → 右单条详情（正文/历史版本/关联记忆/复盘入口）。
- 连接中心：来源卡片网格，每张卡=真实状态（连接正常/最近成功/阻塞原因）。
- 设置：分组列表（数据/连接/安全/外观/更新/诊断），Red Pill 独立成节且入口
  带 wine 描边。
- Red Pill UI：介绍页（数据流向图）→ 风险清单逐项勾选 → 权限变化预览表
  （前后对比）→ 启用确认（输入“OPEN”二次确认）→ 常驻角标；关闭=一键恢复
  策略快照并审计。

## 6. 无障碍与平台

- 键盘：全部可 Tab 到达，焦点环可见；SegmentedControl/列表支持方向键；
  对话框焦点陷阱；快捷键（Ctrl+K 搜索、Ctrl+1..6 模块切换）在设置中可关。
- 对比度/字号：正文 ≥4.5:1；Windows 缩放与高 DPI 用 rem+矢量图标（内联 SVG）。
- 深浅主题：跟随系统默认，可手动切换；两套 token 同构（深浅色板都保证对比度）。
- 屏幕阅读器：状态变化用 `aria-live`（Toast、角标、审核结果）；Toggle/
  Badge 语义正确（`aria-checked`/`role=status`）。

## 7. 第三方与许可证

- 参考 [open-claude-ui](https://github.com/Caho1/open-claude-ui)：MIT 许可；
  **只借鉴交互与层级理念，不复制其代码或资产**。
- 字体：仅系统字体栈（Segoe UI / Microsoft YaHei / Georgia / Songti SC /
  Consolas）——不随安装包分发任何商业字体（open-claude-ui 同样选择系统字体
  回退，合规）。
- 图标：全部内联 SVG 自绘（线性 1.5px 笔画），不使用图标字体与外部 CDN。
- 原型与 P2-C 组件库零运行时第三方依赖、零网络请求。
