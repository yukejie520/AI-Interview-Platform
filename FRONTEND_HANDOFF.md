# 知面 ZHIMIAN · 前端联调交付说明

> 交付版本：`0.2.0`　｜　更新日期：`2026-12-18`　｜　后端基线：`27 passed` + 全链路冒烟 `ok=true`

这是给前端工程师的第一入口。接口的唯一机器可读事实源是 [`docs/openapi.json`](docs/openapi.json)，接口行为与错误语义以 [`docs/API_IMPLEMENTATION_MATRIX.md`](docs/API_IMPLEMENTATION_MATRIX.md) 为准。

## 1. 包内文件是什么

| 路径 | 用途 | 前端是否必读 |
|---|---|---|
| [`docs/openapi.json`](docs/openapi.json) | OpenAPI 3.1 定义，共 `22 paths / 22 operations`（18 个公开业务接口、3 个内部接口、1 个健康检查）；可导入 Swagger、Postman、Apifox 或代码生成工具 | 必读 |
| [`docs/API_IMPLEMENTATION_MATRIX.md`](docs/API_IMPLEMENTATION_MATRIX.md) | 22 条路由的实现矩阵、鉴权/幂等/并发约定、错误码、音频、SSE、报告状态 | 必读 |
| [`docs/reference/API_CONTRACT_DRAFT.md`](docs/reference/API_CONTRACT_DRAFT.md) | 双方最初的 API 合同草案与设计语义，便于对照字段命名与业务意图 | 必读 |
| `backend/`、`data/raw/知面_题库.xlsx` | 可在本地直接启动的完整后端源码与官方题库；用于真实前后端联调 | 联调必需 |
| [`docs/BACKEND_ACCEPTANCE.md`](docs/BACKEND_ACCEPTANCE.md) | 后端本地验收报告：环境、测试基线、全链路记录、检查清单与边界 | 建议阅读 |
| [`backend/data/acceptance/e2e_result.json`](backend/data/acceptance/e2e_result.json) | 一次完整 E2E 的实测摘要（会话、生成、SSE、报告、审计标识），用于核对字段与状态流转 | 建议阅读 |
| [`docs/BACKEND_ARCHITECTURE.md`](docs/BACKEND_ARCHITECTURE.md) | 后端架构、鉴权/CORS、状态机、幂等事务、SSE 与数据模型背景 | 查阅 |
| [`docs/ANTI_HALLUCINATION_IMPLEMENTATION.md`](docs/ANTI_HALLUCINATION_IMPLEMENTATION.md) | 报告为什么会出现 `review_required / failed` 以及发布闸门说明 | 查阅 |
| [`README.md`](README.md) | 完整后端说明、目录结构与验证命令 | 查阅 |

> 浏览器端只调用 `/api/v1/*`（以及本地联调时可选调用 `/healthz`）。`/internal/v1/*` 需要服务端密钥 `X-Internal-Token`，**不得从浏览器调用，也不得把内部令牌写入前端代码或 `.env.example` 以外的配置**。

## 2. 三分钟启动本地后端

要求：Python 3.11+（本机已验证 Python 3.14.5）。在交付包根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env

$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

首次启动会自动完成：创建 SQLite 数据库 `backend/data/zhimian.db` → 导入 `data/raw/知面_题库.xlsx` → 构建本地 384 维知识索引。**不需要预置数据库文件**。首次导入耗时取决于机器，启动日志出现 `Application startup complete` 后再开始联调。

启动后可验证：

- 健康检查：<http://127.0.0.1:8000/healthz>
- Swagger UI：<http://127.0.0.1:8000/docs>
- OpenAPI JSON：<http://127.0.0.1:8000/openapi.json>

默认配置为 `local` 模式：不访问外网、不消耗模型费用。文字面试、题库、RAG、报告状态链路均可离线跑通；默认 `ZHIMIAN_ASR_PROVIDER=unconfigured`，真实语音转写需要后端负责人配置 ASR 服务后再联调。

如果自动导入失败，可在同一根目录手工执行：

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe backend\scripts\init_db.py
.\.venv\Scripts\python.exe backend\scripts\import_question_bank.py
.\.venv\Scripts\python.exe backend\scripts\seed_knowledge.py
```

## 3. 前后端连接约定（先配置这 5 件事）

### 3.1 Base URL 与主机名

- 后端默认：`http://127.0.0.1:8000`
- 前端默认允许来源：`http://localhost:5173`、`http://127.0.0.1:5173`、`http://localhost:4173`、`http://127.0.0.1:4173`
- 如果前端使用其他端口，修改 `backend/.env` 中 `ZHIMIAN_ALLOWED_ORIGINS`（JSON 数组）并重启后端。
- **前后端统一使用 `localhost`，或统一使用 `127.0.0.1`**。混用可能让 `SameSite=Lax` 的访客 Cookie 无法随请求发送；不要用 `file://` 直接打开页面联调。

### 3.2 访客身份（Cookie）

- 首次调用 `POST /api/v1/guests`，后端签发 `zhimian_guest` Cookie：`HttpOnly + SameSite=Lax + Path=/`（非 dev/test 环境自动加 `Secure`）。
- 前端看不到 Cookie 值，也不要把 Cookie 写入 `localStorage`。浏览器在每个请求里自动携带。
- 所有 `fetch` 必须设置 `credentials: "include"`；SSE 同样需要携带 Cookie。
- 收到 `401 GUEST_UNAUTHORIZED` 时，重新调用 G1（`{"reuse": true}`）后再重试当前读取；不要伪造 Cookie。

### 3.3 幂等键

- **所有公开 `POST` 接口都要求请求头 `Idempotency-Key`**（1–128 字符）。缺失返回 `400 IDEMPOTENCY_KEY_REQUIRED`。
- 每个“新的业务动作”使用一个新键，例如 `crypto.randomUUID()`；同一个动作在网络超时或失败重试时**复用原键且保持请求体完全一致**。
- 同一个键但请求体不同会返回 `409 IDEMPOTENCY_CONFLICT`。音频上传的请求摘要包含文件 SHA-256，换文件即视为新请求。
- 回执默认保留 24 小时；`202` 只表示“已受理并持久化”，**不要因为 `202` 重复提交**。

### 3.4 会话版本与乐观并发

- `GET /api/v1/interviews/{session_id}`（S2）是权威快照，返回 `version`、`turn`、`currentQuestionId`、`lastSeq`、`status`、`generationId`、`elapsedMs` 等。
- 会推进面试状态的接口必须带 `expectedVersion`（值来自最近一次权威快照）。收到 `409 STALE_TURN`（或带 `currentVersion` 的状态冲突）时，停止当前提交，先重新拉取 S2 和 C3，再基于新版本操作。
- 会话状态：`awaiting_answer → generating → awaiting_answer`；可进入 `paused` 并恢复；`ended` 为终态。前端不自行推断状态机，以 S2 为准。

### 3.5 统一响应与错误信封

成功响应直接返回业务 JSON。所有错误统一为：

```json
{
  "code": "STALE_TURN",
  "message": "会话版本已变化，请刷新后重试",
  "requestId": "req_...",
  "retryable": false,
  "currentVersion": 4
}
```

- `requestId` 与响应头 `X-Request-Id` 一致；建议前端可在请求上发送 `X-Request-Id`，并在日志/提示中记录它。
- `retryable=true` 才做自动重试；`409` 类状态冲突先重新同步快照，不要盲目重试原请求。
- 常见状态码：`400` 参数/幂等键问题，`401` 访客失效，`404` 资源不存在，`409` 状态/版本/幂等冲突，`410` 音频/确认/事件游标过期，`413/415/422` 上传或业务校验失败，`429` 限流，`502/503/504` 外部模型/ASR/完整性异常。完整错误码见 API 实现矩阵。

一个推荐的 fetch 封装骨架：

```ts
const API_BASE = "http://127.0.0.1:8000";

async function apiFetch(path, { method = "GET", body, idempotencyKey, signal } = {}) {
  const headers = { "X-Request-Id": crypto.randomUUID() };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && method !== "HEAD") {
    headers["Idempotency-Key"] = idempotencyKey ?? crypto.randomUUID();
  }
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    credentials: "include",
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  const payload = await res.json().catch(() => null);
  if (!res.ok) {
    throw Object.assign(new Error(payload?.message ?? `HTTP ${res.status}`), {
      status: res.status,
      payload,
      requestId: res.headers.get("x-request-id"),
    });
  }
  return payload;
}
```

> 网络超时后重放同一动作时，把第一次生成的 `idempotencyKey` 传回来；不要重新生成。

## 4. 推荐联调主流程

### 4.1 初始化与开始面试

1. `POST /api/v1/guests`，请求体 `{"reuse": true}` → `200 {guestId, expiresAt}`，签发 Cookie。
2. `POST /api/v1/interviews`，请求体 `{"jobId": "java-backend"}`（或 `web-frontend`）→ `201`，返回 `id / jobId / status / version / currentQuestionId / startedAt`。
3. `GET /api/v1/interviews/{session_id}`（S2）→ 获取完整权威快照，后续 `expectedVersion`、`turn`、`questionId` 都从这里取。
4. 建立 `GET /api/v1/interviews/{session_id}/events`（E1）SSE 订阅，记录 `lastEventId` 与 `lastSeq`。

### 4.2 文字答题与追问

1. 用户提交后调用 `POST /api/v1/interviews/{session_id}/answers`（C1）：
   ```json
   {
     "questionId": "<S2.currentQuestionId>",
     "turn": 0,
     "expectedVersion": 1,
     "modality": "text",
     "originalText": "可选原文",
     "finalText": "最终提交文本"
   }
   ```
   接口返回 `202 {messageId, seq, version, turn, status: "generating", generationId}`。
2. 等待方式二选一：监听 SSE 的 `reply.completed / reply.failed`，或轮询 `GET /api/v1/interviews/{session_id}/generations/{generation_id}`（C4）。
3. 生成完成后重新拉取 S2 与 `GET /messages`（C3），以服务端为准更新当前题、追问标记、版本与消息列表；不要仅靠本地拼接状态。
4. 若 C4 返回失败且 `error.retryable=true`，可调用 `POST /generations/{generation_id}/retry`（C5），带上当前 `expectedVersion` 和新的幂等键。
5. 跳过当前题用 `POST /interviews/{session_id}/skip`（C2），返回 `202`，后续同样通过 C4/SSE 获得下一题。

### 4.3 语音答题

严格按以下顺序串联（默认本地模式 ASR 未配置，配置真实 ASR 后才可完成转写）：

1. **V1 上传音频** `POST /interviews/{session_id}/audio`（`multipart/form-data`）：
   - 文件字段 `file`；文本字段 `metadata` 是 JSON 字符串：
     `{"questionId":"...","turn":0,"expectedVersion":1,"mimeType":"audio/webm","durationMs":3500}`
   - 上限 10 MiB、声明时长 180 秒；服务端校验 MIME/魔数/声明时长；返回 `201 {id, mimeType, durationMs, expiresAt}`。
2. **V2 启动转写** `POST /interviews/{session_id}/transcriptions`，请求体 `{"audioId":"...","questionId":"...","language":"zh-CN"}` → `202 {taskId, status: "pending"}`。
3. **V3 查询转写** `GET /interviews/{session_id}/transcriptions/{task_id}`，或监听 SSE `asr.updated`，直到 `ready`（含 `text`、`revision`）或 `failed`。
4. **V4 确认文本** `POST /interviews/{session_id}/transcriptions/{task_id}/confirmations`，请求体包含 `questionId / turn / expectedVersion / revision / finalText` → `201 {confirmationId, audioId, taskId, revision, finalText}`。编辑文本后必须用编辑后的 `finalText` 重新确认；旧确认自动撤销。
5. **C1 提交语音回答**：`modality: "voice"`，`finalText` 必须与确认凭据中的文本完全一致，并携带 `confirmationId`。

### 4.4 暂停、恢复与结束

- 暂停：`POST /interviews/{session_id}/pause`，请求体 `{"expectedVersion": ...}`（仅 `awaiting_answer` 可暂停）。
- 恢复：`POST /interviews/{session_id}/resume`，请求体 `{"expectedVersion": ...}`。
- 结束：`POST /interviews/{session_id}/end`，请求体 `{"expectedVersion": ..., "reason": "user" | "completed"}`。
- 结束是终态且幂等；随后监听 SSE `session.ended` 并进入报告状态页（R1）。

## 5. 公开接口速查（浏览器可调用）

完整字段与约束请查 `openapi.json` 和 API 实现矩阵；这里只给调用顺序索引。

| 编号 | 方法与路径 | 说明 |
|---|---|---|
| G1 | `POST /api/v1/guests` | 建立/复用访客并签发 Cookie |
| S1 | `POST /api/v1/interviews` | 创建面试，冻结题目/Rubric/知识版本 |
| S2 | `GET /api/v1/interviews/{session_id}` | 拉取权威会话快照 |
| S3 | `POST /api/v1/interviews/{session_id}/pause` | 暂停面试 |
| S4 | `POST /api/v1/interviews/{session_id}/resume` | 恢复面试 |
| S5 | `POST /api/v1/interviews/{session_id}/end` | 结束面试并触发报告 |
| C1 | `POST /api/v1/interviews/{session_id}/answers` | 提交文字或已确认语音回答（202） |
| C2 | `POST /api/v1/interviews/{session_id}/skip` | 跳过当前问题（202） |
| C3 | `GET /api/v1/interviews/{session_id}/messages` | 分页拉取对话历史 |
| C4 | `GET /api/v1/interviews/{session_id}/generations/{generation_id}` | 查询单轮生成结果 |
| C5 | `POST /api/v1/interviews/{session_id}/generations/{generation_id}/retry` | 重试失败且可重试的生成 |
| V1 | `POST /api/v1/interviews/{session_id}/audio` | 上传音频 |
| V2 | `POST /api/v1/interviews/{session_id}/transcriptions` | 创建转写任务（202） |
| V3 | `GET /api/v1/interviews/{session_id}/transcriptions/{task_id}` | 查询转写结果 |
| V4 | `POST /api/v1/interviews/{session_id}/transcriptions/{task_id}/confirmations` | 确认/编辑转写文本 |
| E1 | `GET /api/v1/interviews/{session_id}/events` | SSE 事件流与断线重放 |
| R1 | `GET /api/v1/interviews/{session_id}/report/status` | 报告状态轮询 |
| R2 | `GET /api/v1/interviews/{session_id}/reports/{report_id}` | 读取已发布结构化报告 |

## 6. SSE 接入要点

- 路径：`GET /api/v1/interviews/{session_id}/events`，响应 `Content-Type: text/event-stream`。
- 每条事件由 `id`、`event` 与 JSON `data` 组成；`data` 至少包含 `sessionId / eventId / version`。
- 断线重连优先携带 `Last-Event-ID`（浏览器 `EventSource` 自动重连会带；自定义 `fetch` 流请自行保存并回传）；请求头存在时优先级高于 `afterEventId` 查询参数。
- 主要事件：`answer.accepted`、`reply.started`、`reply.completed`、`reply.failed`、`session.updated`、`session.ended`、`asr.updated`。
- 每 15 秒左右会发送 `: heartbeat` 注释行；会话结束且终态事件发完后服务端自动关闭流。
- 客户端必须按 `eventId` 去重，并在重连后结合 S2 与 C3 校准页面状态。收到 `410 EVENT_CURSOR_EXPIRED` 时，停止重放请求并重新拉取快照与消息。
- 当前版本为答案级/会话级事件，**不含 token 级 `reply.delta`**，不要按逐字流式输出设计交互。

## 7. 报告页状态与展示规则

R1 仅在会话已 `ended` 后可查；未结束时返回 `409 SESSION_ACTIVE`。对外状态固定为 5 种：

| status | 前端处理 |
|---|---|
| `pending` | 按 `retryAfterMs`（通常 1500ms）轮询，或等待 SSE `session.ended` 后再继续；展示“报告生成/核验中” |
| `ready` | 使用返回的 `reportId` 调用 R2，并渲染结构化报告 |
| `failed` | 展示失败态与 `error.message / error.requestId`，不要请求 R2 |
| `review_required` | 展示“报告未通过独立核验，需人工复核”，不要渲染空报告或伪造分数 |
| `insufficient_data` | 展示“回答不足，未生成报告”，不请求 R2 |

R2 每次读取都会在服务端重算报告完整性；响应是白名单投影，只依赖公开字段：

`reportId / sessionId / jobId / sessionVersion / rubricVersion / generatedAt / status / scale / overallScore / summary / dimensions / strengths / weaknesses / suggestions`

其中 `dimensions` 每项为 `key / label / score / rationale / messageIds / evidenceIds`，`suggestions` 每项为 `dimension / action / acceptance`。不要依赖 `integrity / claims / verificationSummary / scoringCalculation / snapshotId / knowledgeVersion` 等内部审计字段，它们不会对外返回。报告接口返回 `Cache-Control: no-store`，请勿缓存。

## 8. 本地模式与联调边界

- 默认 `ZHIMIAN_LLM_PROVIDER=local`、`ZHIMIAN_EMBEDDING_PROVIDER=local`、`ZHIMIAN_ASR_PROVIDER=unconfigured`：不联网、不产生费用。文字面试与报告状态机可离线验证；真实语义模型、Embedding 和语音识别需由后端负责人配置后重新联调。
- 当前 SSE 不提供 token 级 `reply.delta`。
- `review_required` 会阻止报告发布；当前版本尚未实现人工复核工单/二次发布界面，前端只需正确展示该终态。
- 完整已知边界见 [`README.md` 第 9 节](README.md#9-已知边界) 与 `docs/BACKEND_ACCEPTANCE.md`。

## 9. 前端联调完成检查清单

- [ ] 所有请求带 `credentials: "include"`，开发环境前后端使用同一主机名（都为 `localhost` 或都为 `127.0.0.1`）。
- [ ] 所有公开 `POST` 带 `Idempotency-Key`；超时重试复用原键、原请求体；新动作使用新键。
- [ ] 每次状态变更前从权威 S2 获取 `expectedVersion`；遇到 `409 STALE_TURN` 先刷新快照与消息再重试。
- [ ] 对 `202` 异步接口不重复提交，使用 SSE 或 C4/V3/R1 跟踪状态。
- [ ] SSE 支持 `Last-Event-ID` 重放、`eventId` 去重、心跳忽略与重连后的 S2/C3 校准。
- [ ] 报告页完整处理 `pending / ready / failed / review_required / insufficient_data` 五种状态。
- [ ] 语音流程严格按 V1 → V2 → V3 → V4 → C1（`modality=voice` + `confirmationId`）；确认文本与提交文本一致。
- [ ] 请求日志记录 `X-Request-Id`；错误提示包含 `code` 与 `requestId` 便于后端排障。
- [ ] 前端代码、构建产物和浏览器网络请求中不出现 `/internal/v1/*` 或 `X-Internal-Token`。
- [ ] 不把 `backend/.env`、`backend/data/zhimian.db`、`.venv/` 或真实 API Key 提交/打包进前端仓库。

## 10. 文档索引

- 机器可读接口定义：[`docs/openapi.json`](docs/openapi.json)
- 接口实现与错误语义：[`docs/API_IMPLEMENTATION_MATRIX.md`](docs/API_IMPLEMENTATION_MATRIX.md)
- 原始 API 合同草案：[`docs/reference/API_CONTRACT_DRAFT.md`](docs/reference/API_CONTRACT_DRAFT.md)
- 后端架构与配置：[`docs/BACKEND_ARCHITECTURE.md`](docs/BACKEND_ARCHITECTURE.md)
- 后端验收报告：[`docs/BACKEND_ACCEPTANCE.md`](docs/BACKEND_ACCEPTANCE.md)
- 全链路实测样例：[`backend/data/acceptance/e2e_result.json`](backend/data/acceptance/e2e_result.json)
- 后端主说明：[`README.md`](README.md)
