# 知面 ZHIMIAN · API 实现矩阵

> 版本：`0.2.0`　｜　状态：已实现并通过合同测试　｜　更新：2026-12-18  
> 基线文档：`docs/reference/API_CONTRACT_DRAFT.md`  
> 机器可读定义：`docs/openapi.json`（22 paths / 22 operations）

## 1. 总览

当前实现共 **22 条路由 / 22 个 operation**：

- 公共业务接口：18 条（G1、S1-S5、R1-R2、C1-C5、V1-V4、E1）
- 内部 Agent / RAG 接口：3 条（I1-I3）
- 运维健康检查：1 条（`/healthz`）

| 指标 | 实现值 |
|---|---|
| 路由 / operation 总数 | 22 / 22 |
| 公共业务接口 | 18 |
| 内部接口 | 3 |
| 健康检查 | 1 |
| 公共写接口幂等策略 | 默认强制 `Idempotency-Key`（24h TTL） |
| 统一错误信封 | `{code, message, requestId, retryable}` |
| OpenAPI | 3.1，导出至 `docs/openapi.json` |

## 2. 通用调用约定

### 2.1 Base URL 与路径参数

- 公共 API：`/api/v1`
- 内部 API：`/internal/v1`
- 健康检查：`/healthz`
- OpenAPI 中使用 Python 风格路径参数 `{session_id}`、`{generation_id}`、`{task_id}`、`{report_id}`；合同示例中的 `{sessionId}` 等为同一语义。

### 2.2 鉴权

| 范围 | 凭据 | 说明 |
|---|---|---|
| 公共 API（除 G1） | `zhimian_guest` Cookie | `POST /api/v1/guests` 签发 HMAC 签名 HttpOnly Cookie；访客只能访问自己的会话、音频与报告 |
| 内部 API | `X-Internal-Token` | 恒定时间比较；缺失或错误返回 `401 INTERNAL_UNAUTHORIZED` |
| 健康检查 | 无 | 只返回服务名、版本与状态，不暴露配置或数据库内容 |

### 2.3 幂等

除 G1（按匿名分区键隔离）外，所有公共 POST 均按访客身份隔离；默认配置下缺少 `Idempotency-Key` 返回 `400 IDEMPOTENCY_KEY_REQUIRED`。键长度不超过 128，去除首尾空白。

- 同一访客 + 路由作用域 + 同一键 + 相同请求摘要：返回首次状态码与响应体。
- 同一键 + 不同请求摘要：`409 IDEMPOTENCY_CONFLICT`。
- 一般写接口的校验顺序为“幂等回执 → 业务状态 / expectedVersion”，网络超时后可直接沿用原键重试；会话已结束时的 S5 按终态幂等处理，直接返回当前结束响应（详见 4.1）。
- 音频上传的请求摘要包含文件 SHA-256；文件变化即视为不同请求。

### 2.4 乐观并发与状态

- 会推进面试状态的接口必须携带 `expectedVersion`；与服务端 `version` 不一致时返回 `409 STALE_TURN`（或对应状态冲突），响应按需附带 `currentVersion`。
- 典型错误：`SESSION_PAUSED`、`SESSION_ENDED`、`NOT_PAUSED`、`CANNOT_PAUSE`、`SESSION_ACTIVE`、`GENERATION_NOT_RETRYABLE`、`TASK_NOT_RETRYABLE`。
- 服务端只接受 `completed` 的转写确认和合法 `confirmationId` 作为语音作答证据；转写确认被编辑或撤销后，旧凭据不可复用。

### 2.5 响应与错误

统一错误体：

```json
{
  "code": "STALE_TURN",
  "message": "会话版本已变化，请刷新后重试",
  "requestId": "req_...",
  "retryable": false,
  "currentVersion": 4
}
```

常见错误码分组（完整枚举见各路由实现与测试）：

| HTTP | 典型错误码 |
|---|---|
| 400 | `IDEMPOTENCY_KEY_REQUIRED`、`IDEMPOTENCY_KEY_INVALID`、`INVALID_CURSOR` |
| 401 | `GUEST_UNAUTHORIZED`、`INTERNAL_UNAUTHORIZED` |
| 404 | `SESSION_NOT_FOUND`、`GENERATION_NOT_FOUND`、`AUDIO_NOT_FOUND`、`TASK_NOT_FOUND`、`REPORT_NOT_FOUND` |
| 409 | `IDEMPOTENCY_CONFLICT`、`STALE_TURN`、`CONTEXT_STALE`、`CONTEXT_REQUIRED`、`SESSION_PAUSED`、`SESSION_ENDED`、`NOT_PAUSED`、`GENERATION_NOT_RETRYABLE`、`CONFIRMATION_MISMATCH`、`TRANSCRIPT_NOT_READY`、`REPORT_NOT_READY` |
| 410 | `AUDIO_EXPIRED`、`CONFIRMATION_EXPIRED`、`EVENT_CURSOR_EXPIRED` |
| 413 / 415 / 422 | `AUDIO_TOO_LARGE`、`AUDIO_TOO_LONG`、`UNSUPPORTED_AUDIO`、`INVALID_ANSWER`、`INVALID_AUDIO_DURATION`、`CONFIRMATION_REQUIRED`、`UNKNOWN_JOB`、`INVALID_TOP_K` |
| 429 | `GUEST_RATE_LIMITED` |
| 502 / 503 / 504 | `MODEL_PROPOSAL_REJECTED`、`QUESTION_BANK_UNAVAILABLE`、`RETRIEVAL_UNAVAILABLE`、`INTERNAL_RESPONSE_UNAVAILABLE`、`REPORT_INTEGRITY_FAILED`、`ASR_PROVIDER_ERROR`、`ASR_UNAVAILABLE`、`ASR_TIMEOUT` |

## 3. 接口实现矩阵

| 编号 | 方法与路径 | 用途 | 鉴权 | 幂等 | 成功状态 | 关键约束 / 返回 |
|---|---|---|---|---|---|---|
| G1 | `POST /api/v1/guests` | 建立或复用访客并签发 Cookie | 匿名（按 IP/匿名键分区） | 必需 | `200` | 请求体 `{reuse?: boolean}`，默认 `true`；单节点限流 30 次/分钟 |
| S1 | `POST /api/v1/interviews` | 创建面试会话、冻结快照并生成首题 | 访客 Cookie | 必需 | `201` | `{jobId}`；支持 `java-backend`、`web-frontend`；返回会话与首题信息 |
| S2 | `GET /api/v1/interviews/{session_id}` | 获取权威会话快照 | 访客 Cookie | — | `200` | 返回状态、版本、当前题/步、计时、能力开关、冻结版本与报告摘要状态 |
| S3 | `POST /api/v1/interviews/{session_id}/pause` | 暂停进行中的面试 | 访客 Cookie | 必需 | `200` | 需 `expectedVersion`；仅 `awaiting_answer` 可暂停 |
| S4 | `POST /api/v1/interviews/{session_id}/resume` | 恢复已暂停的面试 | 访客 Cookie | 必需 | `200` | 需 `expectedVersion`；非暂停返回 `409 NOT_PAUSED` |
| S5 | `POST /api/v1/interviews/{session_id}/end` | 结束面试并请求报告 | 访客 Cookie | 必需 | `200` | `{expectedVersion, reason?: "user"|"completed"}`；取消在途 generation；无可答内容直接 `insufficient_data` |
| R1 | `GET /api/v1/interviews/{session_id}/report/status` | 查询报告任务状态 | 访客 Cookie | — | `200` | 对外状态仅 `pending / ready / failed / review_required / insufficient_data`（内部 `generating / verifying` 归一为 `pending`）；按状态附 `reportId`、`retryAfterMs` 或 `error` |
| R2 | `GET /api/v1/interviews/{session_id}/reports/{report_id}` | 获取已发布的结构化报告 | 访客 Cookie | — | `200` | 仅 `ready` 可读；每次读取重算 SHA-256 并校验报告/会话绑定；失败 `503 REPORT_INTEGRITY_FAILED`；`Cache-Control: no-store` |
| C1 | `POST /api/v1/interviews/{session_id}/answers` | 提交本轮文字/已确认语音回答 | 访客 Cookie | 必需 | `202` | `questionId、turn、expectedVersion、modality、finalText`；语音需 `confirmationId`；持久化后异步入队生成 |
| C2 | `POST /api/v1/interviews/{session_id}/skip` | 跳过当前问题 | 访客 Cookie | 必需 | `202` | `questionId、turn、expectedVersion`；跳过也会推进会话并生成下一题 |
| C3 | `GET /api/v1/interviews/{session_id}/messages` | 分页拉取对话历史 | 访客 Cookie | — | `200` | 查询参数 `afterSeq`（默认 0）、`throughSeq`、`limit`（1-100，默认 30）；非法游标 `400 INVALID_CURSOR` |
| C4 | `GET /api/v1/interviews/{session_id}/generations/{generation_id}` | 查询单轮回复生成结果 | 访客 Cookie | — | `200` | 返回生成状态、决策、回复消息与失败信息；任务失败仍可 HTTP 200 |
| C5 | `POST /api/v1/interviews/{session_id}/generations/{generation_id}/retry` | 显式重试失败的原回复任务 | 访客 Cookie | 必需 | `202` | 仅失败且可重试任务可重试；不重复写回答；`expectedVersion` 防竞态 |
| V1 | `POST /api/v1/interviews/{session_id}/audio` | 上传音频资源 | 访客 Cookie | 必需 | `201` | `multipart/form-data`：`file` + JSON 字符串 `metadata`；10 MiB/180s 上限；校验 MIME/魔数/声明时长 |
| V2 | `POST /api/v1/interviews/{session_id}/transcriptions` | 创建语音转写任务 | 访客 Cookie | 必需 | `202` | `{audioId, questionId, language?, retryOf?}`；异步 Worker 执行 |
| V3 | `GET /api/v1/interviews/{session_id}/transcriptions/{task_id}` | 查询转写任务与文本 | 访客 Cookie | — | `200` | 返回状态、文本、revision、错误码与可重试标记 |
| V4 | `POST /api/v1/interviews/{session_id}/transcriptions/{task_id}/confirmations` | 确认（可编辑后的）转写文本 | 访客 Cookie | 必需 | `201` | `questionId、turn、expectedVersion、revision、finalText`；确认版本单调递增，旧确认撤销；10 分钟有效 |
| E1 | `GET /api/v1/interviews/{session_id}/events` | 订阅 SSE 事件流 | 访客 Cookie | — | `200` | `text/event-stream`；`Last-Event-ID` 优先于 `afterEventId`；支持重放与终态关闭 |
| I1 | `GET /internal/v1/interviews/{session_id}/context` | 读取本轮权威上下文 | `X-Internal-Token` | — | `200` | 必填 `version`、`throughSeq`；过期返回 `409 CONTEXT_STALE`；返回历史、剩余时长、版本冻结字段 |
| I2 | `POST /internal/v1/interviews/{session_id}/decisions` | 提交 Agent 对当前生成轮的决策 | `X-Internal-Token` | 按 `generationId` 幂等 | `200` | 校验 `generationId`、`jobId`、`turn`、`contextRef`；动作仅 `follow_up / next_question / ready_to_end`；同一轮仅一个提交生效 |
| I3 | `POST /internal/v1/knowledge/search` | 按岗位检索知识证据 | `X-Internal-Token` | — | `200` | `{jobId, query, topK?, knowledgeVersion?, sessionId?, questionId?}`；`topK` 1-5；只投影 `evidenceId/excerpt/source/score` |
| OPS | `GET /healthz` | 健康检查 | 无 | — | `200` | `{status:"ok", service:"zhimian-backend", version}` |

## 4. 分域行为说明

### 4.1 访客与会话（G1、S1-S5）

- G1 同时支持复用已有 Cookie 与新建访客；`reuse=false` 会创建新访客并覆盖 Cookie。
- S1 的岗位只能来自题库岗位映射：`java-backend`、`web-frontend`；未知岗位返回 `422 UNKNOWN_JOB`。
- S2 返回权威快照，前端不应自行推进状态机；发生 `409` 后应重新读取 S2 与 C3。
- S5 终态幂等：相同幂等键在路由层回放原回执；请求进入服务层且会话已 `ended` 时，直接返回当前结束响应，不再校验 `expectedVersion`，也不会重复创建报告任务。

### 4.2 文字交互（C1-C5）

- C1 接受 `modality=text | voice`。语音回答必须携带有效且内容一致的 `confirmationId`；文字回答使用 `finalText` 作为确认后证据文本，`originalText` 可保留原文。
- C1 成功返回 `202` 和 `generationId`，表示回答已经持久化，推理由 Worker 继续；**禁止因为 202 再次提交**。
- C3 默认返回 `{items, nextAfterSeq, hasMore, ...}` 风格的消息页；`afterSeq` 为排他水位。
- C4 查询生成结果；失败包含 `error.code / message / requestId / retryable`。
- C5 生成显式重试新任务并保留关联 `retryOf`；当状态不是 `generation_failed` 时返回 `409 GENERATION_NOT_RETRYABLE`。

### 4.3 音频与转写（V1-V4）

- V1 上传前需先读取 S2 获取当前 `questionId`、`turn`、`expectedVersion`；`metadata` 为 JSON 字符串，字段包括 `questionId、turn、expectedVersion、mimeType?、durationMs?`。
- 音频限制：最大 10 MiB、声明时长最大 180 秒；支持格式以服务端魔数/MIME 校验为准；过期资源返回 `410 AUDIO_EXPIRED`。
- V2 可重试失败任务（`retryOf` 指向原任务）；入队后返回 `202 + taskId`。
- V4 必须对应 `completed` 的转写任务，`revision` 必须匹配当前转写版本；编辑后的 `finalText` 经确认后才是可信回答输入。已过期确认返回 `410 CONFIRMATION_EXPIRED`，文本不匹配返回 `409 CONFIRMATION_MISMATCH`。

### 4.4 SSE（E1）

- 响应头：`Content-Type: text/event-stream`、`Cache-Control: no-cache`、`X-Accel-Buffering: no`。
- `Last-Event-ID` 请求头存在时优先作为游标，否则读取 `afterEventId` 查询参数，默认 0。
- 每个事件包含 `id`、`event` 与 JSON `data`；`data.sessionId`、`eventId`、`version` 为公共字段。
- 支持的主要事件：
  - `answer.accepted`：回答/跳过已接受，附 `messageId / seq / generationId`
  - `reply.started` / `reply.completed` / `reply.failed`：生成生命周期
  - `session.updated` / `session.ended`：会话状态变化与终态
  - `asr.updated`：转写任务状态变化
- 会话进入 `ended` 且事件已发送后流自动关闭；客户端重连按 `eventId` 去重。
- 未提供 token 级 `reply.delta`。

### 4.5 内部协作（I1-I3）

- I1 `GET /context` 需带当前 `version` 与 `throughSeq`；任何不一致返回 `409 CONTEXT_STALE` 并带 `currentVersion`，防止 Agent 基于过期上下文提交决策。
- I2 接收 `DecisionRequest`：
  - `generationId` 幂等键；
  - `contextRef` 必须与当前会话版本/序列号一致；
  - `answer` 引用必须属于当前 generation 的触发消息；
  - `decision` 只允许 `follow_up / next_question / ready_to_end`；
  - 成功提交会递增会话版本并写事件。
- I3：
  - 校验顺序：`jobId` 合法性 → `topK` 范围 → `sessionId` 存在 → 岗位一致；
  - 每次检索写入 `RetrievalRecord`；
  - 返回投影不暴露 `chunkId`、`retrievalId` 等内部字段；`source` 仅含 `documentId / title / locator / revision`。

## 5. 报告接口（R1、R2）

### 5.1 R1 报告状态

R1 仅在会话已 `ended` 后可查询；未结束时返回 `409 SESSION_ACTIVE`。对外状态固定为 5 种，内部 `generating` / `verifying` 会归一为 `pending`：

| 对外 status | 返回字段 | 语义与后续动作 |
|---|---|---|
| `pending` | `sessionId`、`status`、`retryAfterMs: 1500` | 报告任务排队中，或内部正在生成/核验；继续轮询或等待 SSE |
| `ready` | `sessionId`、`status`、`reportId` | 已发布；可调用 R2 |
| `failed` | `sessionId`、`status`、`reportId`（报告存在时）、`error` | 核验任务失败且重试耗尽；不可发布 |
| `review_required` | 同上 | 出现 `contradicted` 结论或报告组装不变量被拒；不可发布，需人工复核 |
| `insufficient_data` | `sessionId`、`status` | 无回答或没有 `supported` claim；不生成报告正文 |

`failed` / `review_required` 的 `error` 结构：

```json
{"code":"VERIFICATION_FAILED","message":"独立核验未完成，报告已阻止发布","requestId":"req_...","retryable":true}
```

`ready` 最小示例：

```json
{"sessionId":"sess_...","status":"ready","reportId":"rep_..."}
```

`pending` 不返回 `reportVersion`、顶层 `retryable` 或 `error: null`；`insufficient_data` 也只返回 `sessionId` 与 `status`。

### 5.2 R2 已发布报告

- 仅当 `Report.status == "ready"`、存在 `ReportVersion.status == "published"` 且报告属于当前访客会话时返回 `200`；否则按状态返回 `404 REPORT_NOT_FOUND` 或 `409 REPORT_NOT_READY`。
- 每次读取都在服务端重新校验：
  1. `integrity.algorithm == "sha256"`；
  2. 去掉 `integrity` 后重算规范化 JSON 的 SHA-256，结果必须同时等于 `ReportVersion.content_hash` 与 `integrity.contentHash`；
  3. `raw.reportId`、`raw.sessionId` 必须与当前 `Report` / `InterviewSession` 一致，且 `dimensions`、`suggestions` 项结构合法。
  任一不一致返回 `503 REPORT_INTEGRITY_FAILED`，不返回正文。
- 响应头设置 `Cache-Control: no-store`。
- `200` 对外白名单投影仅包含：`reportId`、`sessionId`、`jobId`、`sessionVersion`、`rubricVersion`、`generatedAt`、`status`、`scale`、`overallScore`、`summary`、`dimensions`、`strengths`、`weaknesses`、`suggestions`。
  - `dimensions` 每项仅保留 `key`、`label`、`score`、`rationale`、`messageIds`、`evidenceIds`。
  - `suggestions` 每项仅保留 `dimension`、`action`、`acceptance`。
- **不对外返回** `integrity`、`claims`、`verificationSummary`、`scoringCalculation`、`snapshotId`、`knowledgeVersion` 或模型原始输出；核验轨迹留在内部表，供审计与排障。

## 6. 与合同草案的对照结论

| 项目 | 实现状态 | 说明 |
|---|---|---|
| 公共/内部路径、编号与语义 | 对齐 | 22 条路由完整落地，路由命名由 OpenAPI 规范化 |
| 成功状态码 | 对齐 | 创建类 G1/S1/V1/V4 等按合同返回 200/201/202；异步接收均为 202 |
| 幂等与版本冲突 | 对齐并强化 | 幂等回执先于业务校验；音频摘要含文件哈希；I2 按 generationId 幂等 |
| 统一错误信封 | 已落地 | `code / message / requestId / retryable`，按需附 `currentVersion` 等扩展字段 |
| 音频失败语义 | 已落地 | 大小、时长、MIME、魔数、过期、会话状态、确认版本均分类处理 |
| SSE 重放 | 已落地 | 支持 `Last-Event-ID` 与 `afterEventId` 优先级；终态关闭 |
| token 级流式输出 | 未实现（边界） | 当前为答案级/会话级事件，不含 `reply.delta` |
| I2 `dimensions` 数量 | 设计说明 | 由当前 Rubric 动态投影，可能多于草案示例中的 2 项（当前完整 Rubric 为 5 维）；前端应按 `key/label` 渲染 |
| OpenAPI 路径参数命名 | 仅命名差异 | 合同示例 `{sessionId}`，OpenAPI 使用 `{session_id}`，语义一致 |
| 外部 LLM/Embedding/ASR 真联调 | 待接入验收 | 协议适配已完成；本地验收不联网调用付费服务 |

## 7. 联调建议

1. 前端统一封装 `requestId` 日志与 409 恢复流程：收到版本冲突时停止当前提交，重新调用 S2/C3 后再操作。
2. 所有 POST 生成并在重试期间复用稳定幂等键；同键不同请求体不可复用。
3. 音频流程严格按 V1 → V2 → V3 → V4 → C1（`modality=voice` + `confirmationId`）串联，V4 编辑后重置草稿并保留确认版本。
4. SSE 断线重连优先让浏览器携带 `Last-Event-ID`，客户端再以 `eventId` 去重并配合 S2 对齐快照。
5. 报告页先轮询/监听 R1，仅 `ready` 时请求 R2；对 `review_required / failed / insufficient_data` 展示明确状态而不是空报告。
