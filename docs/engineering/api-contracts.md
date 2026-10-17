# Phase 1 接口契约

所有接口行为都有测试；未实测项单独标注。既有 V1–V7 接口不变，本节只列
Phase 1 新增/变更面；完整既有接口见 `docs/PROFILE_API.md`。

## 1. Agent 通道错误码（新增）

`POST /agent/{method}` 失败响应新增 `code` 字段（状态码与既往一致）：

```json
{"error": "<不变的中文消息>", "code": "<机器可读码>"}
```

| code | 触发示例 | HTTP |
|---|---|---|
| `UNAUTHORIZED` | 缺少 Bearer 凭据 | 401 |
| `FORBIDDEN` | 凭据无效/已撤销；越权访问 | 403 |
| `INVALID_INPUT` | 未知操作、多余参数、畸形 JSON | 400 |
| `NOT_FOUND` | 目标记忆/批次不存在 | 404 |
| `CONFLICT` | 来源/关联引用版本变化；报告目标版本过期 | 409 |
| `DUPLICATE_REQUEST` | 同一幂等键携带不同内容 | 409 |
| `STORAGE_ERROR` | 数据库异常 | 500 |

`REVIEW_REQUIRED`（202）已定义：需要用户确认的拒绝路径会带该码；正常进入
待审队列的提交返回 200 + `status=pending`，不是错误。

## 2. 条目写入字段（`context_record_observations` 的 entries 新增）

| 字段 | 约束 |
|---|---|
| `valid_from` | 可空；ISO-8601 且**必须带时区**；进入 `profile_meta` |
| `related` | 可空；≤32 项 `{id, version}`；须指向画像记忆的**最新**版本；提交与批准时两次复核 |

适用时段重叠的替代提案会得到待审原因“适用时间与当前认识重叠，需确认替代”。
决策候选与决策包背景（`decision_claim_packet`）现在携带 `valid_from`。

## 3. Owner 新动作（`POST /api/action/{action}`）

| action | 请求体 | 返回 |
|---|---|---|
| `entry-deny` | `{"client","id"}` | `{"status":"denied",...}`；条目级禁止覆盖类别允许（T15） |
| `entry-allow` | `{"client","id"}` | `{"status":"allowed_again",...}` |
| `access-preview` | `{"client"}` | 该客户端当前实际会读到的 `items` + `categories` + `can_write` |

权限预览复用真实读取的同一视图构建函数，且**不**更新 `last_read_at`、不进
访问日志——预览不是一次真实读取。

## 4. 采集提示词（新工具）

`tools/collection_prompt.py`：
- `--mode a --client … --window-hours N [--dedup-window-hours M]`：定时采集提示词。
- `--mode b`：手动粘贴提示词（含可直接导入的 JSON 格式示例）。
- `--sample-report`：打印协议 v1 示例报告。

只生成文本；不调用模型、不验证接收 AI 是否执行。

## 5. 配置审计（新）

`Store.config_audit(limit)` 返回 owner 动作的元数据审计（连接/撤销/审核/
删除/规则/条目禁止/来源授权/备份/恢复/迁移）。不含正文、证据、凭据。
`access_log`（Agent 调用审计）语义不变。

## 6. 明确不在本阶段

- 自动触发/定时执行（未实现，`automatic_trigger_verified=false`）。
- 真实模型行为验证（NOT RUN；费用预算 0）。
- MCP 工具错误串中的 `code` 前缀（REST 已有结构化码；MCP 消息仍为原文）。
