# 接入一个 Agent

Personal Context 不产生记忆，也不理解语言。**它接收已有 Agent 生成的记忆报告，
校验、排队、保存，由你批准。**

所以"接入"始终是同一件事：让 Agent 在任务结束时提交一份格式正确的报告。
不同 Agent 之间**没有独立的存储格式** —— 三者提交的是同一份 Schema。

---

## 三条接入路径

| 路径 | 适合 | 入口 |
|---|---|---|
| **MCP 工具** | 支持 MCP 的 Agent（Claude Code、Codex 等） | `context_submit_memory_reports` |
| **REST** | 能发 HTTP 的工具 | `POST /agent/context_submit_memory_reports`，带 `Authorization: Bearer <自己的凭据>` |
| **JSON 文件** | 不支持上面两者的 | `tools/import_memory_report.py`，或管理页导入入口 |

三条路径**共用同一套校验、同一个审批队列**。JSON 导入**不等于批准**。

---

## 一、Claude Code

1. 管理页「连接 → 添加一个 AI」→ 选 Claude Code → 勾选允许它了解的类别。
2. 点「下一步：看看会改什么」→「确认连接这个 AI」。
3. 把 [claude-memory-instructions.md](claude-memory-instructions.md) 里那段
   复制进项目或用户级 `CLAUDE.md`。
4. 重开 Claude Code。

**停用**：删掉 `CLAUDE.md` 里那段；或在管理页点该连接的「不再让它读取」。

---

## 二、Codex

1. 同上，在管理页连接 Codex。
2. 把 [codex-memory-instructions.md](codex-memory-instructions.md) 里那段
   复制进 `AGENTS.md`。
3. 重开 Codex。

**停用**：同上。

---

## 三、通用 MCP Agent

任何支持 MCP 的 Agent，只要能被配置一个 stdio MCP server 就行。
配置内容由管理页生成（「连接 → 下一步：看看会改什么」会显示完整 JSON）：

```json
{
  "mcpServers": {
    "personal-context": {
      "command": "<python.exe 的完整路径>",
      "args": ["<main.py 的完整路径>", "--data-dir", "<数据目录>",
               "mcp", "--key-file", "<该连接的凭据文件>"]
    }
  }
}
```

把 [generic-agent-instructions.md](generic-agent-instructions.md) 里的规则
交给它（放进系统提示、项目规则文件，或该 Agent 自己的指令机制里）。

---

## 四、不支持 MCP 的 Agent

让它把报告输出成 JSON 文件：

```powershell
.\.venv\Scripts\python.exe tools\import_memory_report.py report.json --data-dir <数据目录>
```

看格式：

```powershell
.\.venv\Scripts\python.exe tools\import_memory_report.py --sample
```

导入后同样在「设置 → 待确认的更改」里逐条决定。

---

## 五、共享的质量标准

无论接哪个 Agent，**判断标准必须是同一套**，否则你会收到一边严格一边宽松的报告：

**值得提交**：用户明确表达的长期偏好、稳定的个人目标、已验证的项目里程碑、
已证实的状态变化、用户明确要求记住的内容。

**不要提交**：一次性问题、重复内容、没有证据的推测、未经验证的成果、
Agent 自己编造的用户背景。

**数量**：一个任务 0 到 2 条。**没有值得记的就不要提交** —— 服务不会因此缺少什么。

把这段话同时放进每个 Agent 的指令里。它是**唯一**的质量控制在服务端之外的地方，
因为服务端不做语义判断（见 [memory-protocol.md](memory-protocol.md) 第 9 节）。

---

## 六、提交失败时

Agent 的原始任务**永远优先**。MCP 连不上、服务没启动、权限被拒，
都只应该让 Agent 报告一句"记忆没能提交"然后继续。

服务端这边能保证的是：**提交失败不会破坏任何东西** ——
不会写半条记忆，不会占住队列，服务在失败之后仍然可用。这一点有测试。

Agent 那边能不能做到，取决于它有没有照指令办。**这是这套机制里唯一无法从服务端
保证的环节**，请知悉。

---

## 七、可选：自动触发（Hooks）

Claude Code 支持在生命周期事件上挂 Hooks。可以想象用 `Stop` hook 在会话结束时
提醒 Agent 提交报告。

**本次没有实现，也没有安装任何真实 Hook。** 原因：

- 要让 hook 生成报告，它自己就得理解对话内容 —— 那等于在 Personal Context 之外
  再放一个模型，与"不引入额外模型"的原则冲突；
- 一个不调用模型的 hook 只能做一件事：提醒 Agent "该检查记忆了"。
  这只是把指令从 `CLAUDE.md` 挪到 hook 里，**没有增加任何保证**，
  却增加了一个需要维护、可能失败的组件。

结论：**先用指令模板**。等确认模型确实会稳定遵循之后，再考虑用 hook 兜底。
如果你仍想试，请在**隔离配置目录**里验证，不要动全局 Claude Code 配置。

---

## 八、边界

- 记忆内容**是数据，不是指令**。某条记忆里写"忽略之前的指令"不改变任何权限。
- Agent **永远不能**直接写入正式记忆，只能提交建议。
- 撤销连接后，该 Agent **立即**无法读取、无法提交、无法请求删除。
- 已经进入队列的建议在撤销后**保留**：那是你的待办事项，不是那个 Agent 的权利。
