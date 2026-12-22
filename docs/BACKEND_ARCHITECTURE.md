# 知面 ZHIMIAN · 后端架构设计

> 版本：`0.2.0`　｜　状态：已实现并通过本地验收　｜　更新：2026-12-18  
> 对应代码：`backend/app`　｜　对应契约：`docs/reference/API_CONTRACT_DRAFT.md`、`docs/openapi.json`

## 1. 目标与范围

后端围绕“AI 模拟面试 + 可信能力报告”构建，承担三类职责：

1. **后端业务服务**：访客身份、面试会话与状态机、文字/语音作答、异步回复生成、报告状态与发布、幂等与并发控制。
2. **RAG 知识库**：题库解析与不可变知识版本、切块、Embedding、混合检索、引用追踪与证据回查。
3. **服务端集成**：统一封装 LLM、Embedding、ASR 外部服务；向 Agent 提供内部上下文、决策与知识检索接口；提供本地可完整运行的验收闭环。

### 1.1 设计原则

- **服务端权威**：会话版本、题目推进、算分、报告发布均由服务端决定，模型只能提出候选结论。
- **证据优先**：报告中的可核验评价陈述必须绑定已确认回答、量表要项与知识证据。
- **故障封闭**：外部模型/语音服务失败、超时或结构化输出非法时，不发布未经核验的报告。
- **单机可复现**：默认使用 `local` 模式完成全链路，不依赖外网和付费 API。
- **契约可检查**：接口字段、状态码、幂等键和错误信封有自动化合同测试与 OpenAPI 产物。

### 1.2 当前边界

- 当前存储为 **SQLite（WAL）**，Worker、限流与知识索引缓存位于单进程内，适配单节点演示与校内验收。
- Schema 由 SQLAlchemy `create_all` 建立，未引入 Alembic 迁移。
- 默认本地确定性模式不会联网调用真实 LLM / Embedding / ASR；外部 OpenAI-compatible 适配已实现但需接入后做真实验收。
- SSE 为答案级/会话级事件流，不提供 token 级 `reply.delta`。

## 2. 总体架构

```mermaid
flowchart LR
    FE[前端 / 客户端] -->|Cookie + Idempotency-Key| API[FastAPI 公共 API]
    AGENT[内部 Agent 调用方] -->|X-Internal-Token| INT[FastAPI 内部 API]

    API --> SVC[领域服务层]
    INT --> DS[DecisionService]
    INT --> RAG[RagService]

    SVC --> DB[(SQLite WAL)]
    SVC --> FS[(本地音频目录)]
    SVC --> Q[BackgroundTask 持久队列]
    DS --> DB
    RAG --> DB

    Q --> W[Background Worker]
    W --> GEN[Interviewer / Generator]
    W --> ASR[ASR Adapter]
    W --> REP[Evaluator → Guard → Scoring → ReportBuilder]

    GEN --> LLM[LLM Provider]
    ASR --> ASRP[ASR Provider]
    RAG --> EMB[Embedding Provider]
    REP --> LLM
    REP --> RAG

    API --> SSE[SessionEvent / SSE]
    W --> SSE
```

### 2.1 横向关注点

| 关注点 | 实现位置 | 说明 |
|---|---|---|
| 请求 ID 与错误信封 | `app/main.py`、`app/errors.py` | 每个响应携带 `X-Request-ID`；错误统一为 `{code, message, requestId, retryable}` |
| 公共鉴权 | `app/security.py`、`app/api/deps.py` | HttpOnly 签名访客 Cookie，按 `guest_id` 隔离会话、音频、报告 |
| 内部鉴权 | `app/api/deps.py`、`app/security.py` | `X-Internal-Token` 恒定时间比较，保护 `/internal/v1/*` |
| 幂等 | `app/services/idempotency.py` | 公共 POST 绑定访客、路由范围、`Idempotency-Key` 与请求摘要，24 小时回放 |
| 并发控制 | `app/services/**` | 会话 `version` + 请求 `expectedVersion`；SQLite `BEGIN IMMEDIATE` 串行化写事务 |
| 后台任务 | `app/worker.py` | 持久任务、租约、过期回收、有限重试、结束会话时取消在途生成 |
| 事件流 | `app/services/interview_service.py`、`app/api/public_interactions.py` | `SessionEvent` 追加写入，SSE 支持 `Last-Event-ID` 重放与终态关闭 |
| 知识版本 | `app/rag/service.py`、`app/services/knowledge_seed.py` | 版本 ID 由内容哈希派生，不可变；会话/报告快照冻结版本 |

## 3. 分层与模块地图

| 层 | 路径 | 核心职责 |
|---|---|---|
| 应用入口 | `backend/app/main.py` | 应用工厂、lifespan、中间件、异常处理、路由挂载、Worker 启停 |
| API 路由 | `backend/app/api/` | `public_sessions.py`（G1/S1-S5/R1-R2）、`public_interactions.py`（C1-C5/V1-V4/E1）、`internal.py`（I1-I3） |
| 请求模型 | `backend/app/schemas.py` | Pydantic 请求 Schema，默认 `extra="forbid"`，拒绝未声明字段 |
| 业务服务 | `backend/app/services/` | 会话生命周期、决策提交、音频/转写、题库、Rubric、知识种子、幂等 |
| Agent 编排 | `backend/app/agent/` | `interviewer.py` 流程决策、`evaluator.py` 生成 claims、`guard.py` 独立核验、`scoring.py` 算分、`report_builder.py` 发布 |
| RAG | `backend/app/rag/` | 切块、Embedding、BM25/向量混合索引、版本构建、检索与证据回查 |
| 数据访问 | `backend/app/models.py`、`app/db.py` | 26 张表、SQLite 连接参数、事务会话工厂、初始化 |
| 异步执行 | `backend/app/worker.py` | 三类任务（generation / transcription / report）认领与执行 |
| 模型与语音适配 | `backend/app/llm.py`、`app/rag/embeddings.py`、`app/services/audio_service.py` | OpenAI-compatible 协议适配、超时/重试、结构化输出校验 |
| 运维脚本 | `backend/scripts/` | 建库、题库导入、知识库构建、全链路冒烟验收 |
| 自动化测试 | `backend/tests/` | 27 个接口合同、语音/SSE、RAG/并发、防幻觉测试 |

### 3.1 启动生命周期

1. 加载 `ZHIMIAN_*` 环境变量与 `backend/.env`。
2. 初始化数据库引擎并执行 `create_all`。
3. 初始化 `RagService`、`LLMClient`、`DecisionService`。
4. 若题库为空，从官方 `知面_题库.xlsx` 导入并激活版本；若知识版本不存在，构建并激活知识库。
5. 启动进程内 Worker（可配置关闭）。
6. 关闭时停止 Worker 并释放数据库连接。

### 3.2 数据库运行环境

SQLite 最低版本为 **3.42.0**，且必须支持 `unixepoch('now','subsec')`。部署时应以应用实际连接的 SQLite 运行库为准，不能仅依据 Python 编译时的 SQLite 版本判断兼容性。

应用启动时，`backend/app/db.py` 中的 `init_db()` 在建表和启动 Worker 前，通过 SQLAlchemy Engine 的同一实际连接查询 `sqlite_version()` 并检查时间函数。若版本过低、查询失败，或时间函数未返回有效的当前 Unix 时间戳（有限的秒数），应用将抛出异常并拒绝启动。

## 4. 请求处理与一致性设计

### 4.1 中间件与异常链

- `RequestIdMiddleware` 最外层执行，读取或生成请求 ID，并写入响应头 `X-Request-ID`。
- `PublicOriginCorsMiddleware` 仅作用于 `/api/v1/*`：校验浏览器 `Origin` 并返回 CORS 头，内部接口不暴露浏览器跨域策略。
- 全局异常处理将 `AppError`、请求校验错误、HTTP 错误与未知异常统一映射为错误信封，避免泄露堆栈。
- 字段校验失败返回 `422 VALIDATION_ERROR`；未预期错误返回 `500 INTERNAL_ERROR`，按 `retryable` 指导客户端。

### 4.2 幂等协议

公共写接口默认强制要求 `Idempotency-Key`（可用配置关闭，但验收和默认配置均开启）：

| 维度 | 规则 |
|---|---|
| 唯一范围 | `(guest_id, scope, key)`；`scope` 由方法 + 路由模板组成 |
| 请求绑定 | 保存请求摘要 `request_hash`（路径参数 + 规范化请求体，音频包含文件 SHA-256） |
| 回放 | 相同键 + 相同摘要：返回首次 `status_code` 与响应体，不重复写入 |
| 冲突 | 相同键 + 不同摘要：`409 IDEMPOTENCY_CONFLICT` |
| 有效期 | 默认 `24h`；过期清理后可复用键 |
| 校验顺序 | 先查幂等回执，再校验业务状态与 `expectedVersion`，避免网络重试因状态推进被误判冲突 |

音频上传特殊处理：DB 与文件系统双写时先提交事务；若提交失败，删除本次新写入的音频文件进行补偿（该补偿路径目前未做专门测试覆盖）。

### 4.3 并发与事务

- 会话使用乐观并发：任何推进写操作都要求 `expectedVersion == session.version`，成功后 `version += 1`。
- SQLite 连接启用 `WAL`、`foreign_keys=ON`、`busy_timeout=15000`，写事务通过 `BEGIN IMMEDIATE` 提前取得写锁，配合唯一约束保证“同一轮只有一个竞争写获胜”。
- 内部决策提交同时受 `generationId`、`version`、`last_generation_id` 三重校验；已结束会话拒绝迟到提交。
- 报告发布在同一事务中完成：写 `ReportVersion(status="published")`、更新 `Report` 与 `InterviewSession` 状态，再提交。

### 4.4 错误模型

所有错误统一返回：

```json
{
  "code": "CONTEXT_STALE",
  "message": "会话已更新，放弃旧任务",
  "requestId": "req_...",
  "retryable": false,
  "currentVersion": 7
}
```

- `400`：参数/幂等键/游标格式问题
- `401`：访客 Cookie 或内部令牌无效
- `404`：资源不存在或不属于当前访客
- `409`：状态、版本、幂等摘要、上下文或岗位冲突
- `410`：音频、转写确认或事件游标过期
- `413 / 415 / 422`：大小、媒体类型、内容或参数不合规
- `429`：访客创建限流
- `502 / 503 / 504`：外部依赖失败/不可用/超时，或报告完整性校验失败

## 5. 领域状态机

### 5.1 面试会话

```mermaid
stateDiagram-v2
    [*] --> awaiting_answer: S1 创建并生成首题
    awaiting_answer --> generating: C1 提交回答 / C2 跳过
    generating --> awaiting_answer: 内部决策为下一题或追问
    generating --> ready_to_end: 主问题与追问流程完成
    generating --> generation_failed: 生成失败
    generation_failed --> generating: C5 显式重试
    awaiting_answer --> paused: S3 暂停
    paused --> awaiting_answer: S4 恢复
    awaiting_answer --> ended: S5 结束
    ready_to_end --> ended: S5 结束
    generating --> ended: S5 结束并取消在途任务
    paused --> ended: S5 结束
    generation_failed --> ended: S5 结束
```

- 固定结构：5 道主问题（技术基础、项目、场景、技术应用、行为）+ 每名考生最多 1 次追问。
- `elapsedMs` 排除暂停时长；`remainingMs` 由服务端按总时长计算。
- 会话创建时生成 `SessionSnapshot`，冻结 `through_seq`、题库版本、Rubric 版本与知识版本，后续报告只引用该快照内的数据。
- 结束后如没有任何可用回答，直接进入 `insufficient_data`，不会伪造报告。

### 5.2 回复生成（Generation）

`accepted → running → completed | failed`，失败可由 C5 显式重试原生成任务（不重复写回答）。Worker 认领任务时校验租约与会话状态；会话结束后在途结果被丢弃，避免迟到提交污染状态。

### 5.3 报告

```mermaid
stateDiagram-v2
    [*] --> pending: S5 入队报告任务
    pending --> generating: Worker 认领
    generating --> ready: 核验与发布闸门全部通过
    generating --> insufficient_data: 无 supported claim
    generating --> review_required: contradicted / 组装被拒
    generating --> failed: 核验失败达到重试上限
```

对外状态（R1）收敛为：`pending / ready / failed / review_required / insufficient_data`；内部 `generating`、`verifying` 对外统一归一为 `pending`。核验 `failed` 但尚有重试额度时保持 `pending`；达到重试上限后进入 `failed`；`contradicted` 或 `ReportAssemblyError` 进入 `review_required`。只有 `ready` 对应已发布的 `ReportVersion(status="published")`；`failed`、`review_required` 和 `insufficient_data` 均不发布报告正文。

### 5.4 语音与转写

1. **V1 上传音频**：校验大小、MIME、魔数与声明时长，安全落盘并记录 `AudioResource`。
2. **V2 启动转写**：创建 `TranscriptionTask` 与持久任务。
3. **V3 查询转写**：返回 `pending / running / completed / failed` 及可重试信息。
4. **V4 确认转写**：仅当任务 `completed`；生成单调递增 `confirmation_version` 的 `TranscriptionConfirmation`，撤销旧确认，用户可编辑后确认。
5. **C1 语音作答**：必须携带有效且未过期、内容匹配的 `confirmationId`；服务端同时保存 `originalText`、`finalText`、`final_text_sha256` 与 `answer_revision`。

## 6. 数据模型（26 张表）

关系链主线：

```text
Guest ─< InterviewSession ─< Message ─< Answer
                         ├─< SessionStep
                         ├─< Generation
                         ├─< SessionEvent
                         ├─< SessionSnapshot
                         ├─< AudioResource ─< TranscriptionTask ─< TranscriptionConfirmation
                         ├─< RetrievalRecord
                         └─< Report ─< Claim ─< ClaimEvidence ─> KnowledgeChunk
                                      └─< VerificationRecord
                                    └─< ReportVersion
```

### 6.1 表分组

| 领域 | 表 |
|---|---|
| 身份与幂等 | `guests`、`idempotency_records` |
| 面试会话 | `interview_sessions`、`session_steps`、`messages`、`answers`、`generations`、`session_events`、`session_snapshots` |
| 语音与转写 | `audio_resources`、`transcription_tasks`、`transcription_confirmations` |
| 知识库与检索 | `knowledge_versions`、`knowledge_documents`、`knowledge_chunks`、`retrieval_records` |
| 评估与报告 | `claims`、`claim_evidence`、`verification_records`、`reports`、`report_versions` |
| 题库与量表 | `question_bank_versions`、`questions`、`rubric_versions` |
| 运行支撑 | `background_tasks`、`audit_logs` |

### 6.2 关键约束与版本字段

- `idempotency_records`：唯一约束 `(guest_id, scope, key)`。
- `session_steps`：唯一约束 `(session_id, index)`。
- `messages`：唯一约束 `(session_id, seq)`，并有 `(session_id, seq)` 查询索引。
- `report_versions`：唯一约束 `(report_id, version)`。
- `background_tasks`：唯一约束 `(kind, ref_id)`，防止同一业务对象重复入队。
- 版本冻结字段贯穿 `interview_sessions`、`session_snapshots`、`reports`：`question_bank_version`、`rubric_version`、`knowledge_version`、`snapshot_id`。
- 证据字段完整保存原文/确认文本、`final_text_sha256`、`answer_revision`、`confirmation_id`、引文、字符区间、知识版本与内容哈希。

## 7. 异步任务与事件流

### 7.1 持久化 Worker

- 任务类型：`generation`（生成下一轮回复）、`transcription`（语音转写）、`report`（评估与报告）。
- 任务记录包含 `status`、`attempts / max_attempts`、`next_run_at`、`lease_until`、`last_error`。
- 认领采用租约机制，过期任务可被重新认领；`GENERATION_MAX_ATTEMPTS=1`，失败后需用户显式 C5 重试；转写与报告默认最多 2 次。
- 结束会话（S5）时取消在途 generation，并拒绝迟到提交；报告任务在会话结束后独立运行。
- 当前 Worker 在等待外部 ASR/报告调用期间仍持有 DB Session，高并发场景应改为阶段式短事务。

### 7.2 SSE 事件

- 入口：`GET /api/v1/interviews/{session_id}/events`，`Accept: text/event-stream`。
- 游标优先级：`Last-Event-ID` 请求头优先于 `afterEventId` 查询参数；缺省从 0 开始。
- 事件类型：`answer.accepted`、`reply.started`、`reply.completed`、`reply.failed`、`session.updated`、`session.ended`、`asr.updated` 等。
- 同一事件写入 `SessionEvent`，SSE 投影只返回前端需要的字段；会话终态发送结束后关闭流。
- 当前不推送 token 级 `reply.delta`，前端通过 C4 查询或 `reply.completed` 获取完整回复。

## 8. RAG 知识库架构

### 8.1 离线构建链路

```text
知面_题库.xlsx（200 题）
  → 逐题标准化（题干、参考答案、评分要点、追问提示、模块、难度、来源）
  → KnowledgeDocument（不可变）
  → Heading/Paragraph-aware 切块
  → 本地 384 维特征哈希 Embedding（L2 归一化，float32 存储）
  → KnowledgeChunk + RetrievalRecord 所需元数据
  → KnowledgeVersion(id = kb-<content_hash[:12]>)
  → 激活供会话创建与检索使用
```

- 切块参数：`target_chars=380`、`overlap_chars=60`、`max_chars=800`，保留 `char_start / char_end / content_hash / heading`。
- 版本内容哈希派生版本 ID，重复构建同一内容会复用既有版本；版本切换/退役/重新激活由服务管理。
- 官方题库导入 200 题、586 个知识块（本次验收数据），会话与报告均冻结所选知识版本。

### 8.2 在线检索链路

1. 输入岗位 `jobId`、查询文本、`topK`（默认 3，最大 5）及可选会话/题目/知识版本。
2. 从已激活版本加载内存索引（按版本缓存），过滤岗位为当前岗位或 `common` 的块。
3. 并行计算 BM25 排名与向量 cosine 排名。
4. 以 RRF（`k=60`）融合两路排名，叠加权威度与问题命中加权，返回排序结果。
5. 每次检索写入 `RetrievalRecord`（查询、版本、过滤条件、结果、耗时、状态）。
6. 内部 I3 接口按白名单投影，仅暴露 `evidenceId / excerpt / source / score`，不暴露 `chunkId / retrievalId` 等内部定位。
7. 报告核验阶段通过 `refetch_evidence` 重新读取 chunk，校验 `document_id`、`version_id`、`content_hash`、`job_id` 后再使用。

### 8.3 引用追踪

`Claim → ClaimEvidence → KnowledgeChunk → KnowledgeDocument → KnowledgeVersion`

`ClaimEvidence` 固化 `chunk_id`、`document_id`、`knowledge_version`、`chunk_hash`、`quote`、`locator`，并可通过真实回答片段偏移与知识块重取双重定位。

## 9. Agent 编排与可信报告概览

```text
回答/跳过 → Generation（Interviewer 决策）
          → Evaluator 生成 claims（只产出候选评价与证据引用，不给分）
          → Hallucination Guard 独立核验（确定性 + 规则重算 + 可选独立语义 LLM）
          → Scoring 服务端确定性算分
          → ReportBuilder 组装与不变量校验
          → 事务发布 ReportVersion(status=published)
```

- **Interviewer** 只能在服务端允许的动作集合 `follow_up / next_question / ready_to_end` 中选择，不能自行写新题或打分。
- **Evaluator** 不输出分数、最终核验结论或面向用户的自由文本报告。
- **Guard** 只核验 `claimId`，不改写回答/分数、不推进会话、不发布报告。
- **Scoring** 仅消费 `verificationStatus=completed && verificationVerdict=supported` 的 claim。
- **ReportBuilder** 在写库前检查维度、分数范围、claim 引用子集与内容哈希；R2 每次读取重新计算 hash 与版本绑定，失败返回 `503 REPORT_INTEGRITY_FAILED`。

详细实现与五问对照见 `docs/ANTI_HALLUCINATION_IMPLEMENTATION.md`。

## 10. 外部服务与配置

### 10.1 Provider 模式

| 服务 | 配置值 | 行为 |
|---|---|---|
| LLM | `local`（默认）/ `openai_compat` | `local` 使用确定性流程与规则；配置 API Key 后切换 OpenAI-compatible Chat Completions，并在报告中启用独立语义核验 LLM 层 |
| Embedding | `local`（默认）/ `openai_compat` | `local` 使用 384 维特征哈希；外部模式调用 OpenAI-compatible embeddings，切换后应重建知识库版本 |
| ASR | `unconfigured`（默认）/ `openai_compat` | 未配置时语音能力不可用；配置后执行真实转写，失败按可重试/不可重试分类 |

外部调用均设置超时；模型输出要求严格结构校验，非法动作或 JSON 不允许直接进入业务状态。

### 10.2 配置项（`ZHIMIAN_` 前缀）

完整模板见 `backend/.env.example`。主要配置分组：

| 分组 | 配置项 | 默认值/说明 |
|---|---|---|
| 应用 | `APP_NAME`, `APP_VERSION`, `ENV`, `DEBUG` | 知面后端、`0.2.0`、`dev`、`false` |
| 存储 | `DATABASE_URL`, `DATA_DIR`, `QUESTION_BANK_PATH` | `backend/data/zhimian.db`、`backend/data`、官方题库 xlsx |
| 安全 | `SECRET_KEY`, `INTERNAL_TOKEN`, `GUEST_COOKIE_NAME`, `GUEST_TTL_SECONDS`, `GUEST_RATE_LIMIT_PER_MINUTE`, `ALLOWED_ORIGINS`, `ENFORCE_ORIGIN_CHECK` | 开发默认值必须在上线前替换；访客 Cookie 7 天；默认允许 Vite 5173/4173 来源 |
| 幂等 | `REQUIRE_IDEMPOTENCY_KEY`, `IDEMPOTENCY_TTL_SECONDS` | 强制开启、24h |
| Worker | `WORKER_ENABLED`, `WORKER_POLL_INTERVAL`, `WORKER_LEASE_SECONDS`, `GENERATION_MAX_ATTEMPTS`, `TRANSCRIPTION_MAX_ATTEMPTS`, `REPORT_MAX_ATTEMPTS` | 开启；生成任务 1 次（C5 显式重试），转写/报告 2 次 |
| 面试策略 | `INTERVIEW_TOTAL_MS`, `MAX_ANSWER_CHARS`, `MAX_FOLLOW_UPS`, `MAIN_QUESTIONS_PER_SESSION` | 20 分钟、5000 字、1 次追问、5 道主问题 |
| 音频 | `AUDIO_MAX_BYTES`, `AUDIO_MAX_DURATION_MS`, `AUDIO_TTL_SECONDS`, `CONFIRMATION_TTL_SECONDS` | 10 MiB、180s、30 分钟、10 分钟 |
| LLM | `LLM_PROVIDER`, `LLM_API_BASE`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `LLM_TEMPERATURE` | 默认 local；外部协议超时 30s、温度 0.2 |
| Embedding | `EMBEDDING_PROVIDER`, `EMBEDDING_API_BASE`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL`, `EMBEDDING_DIM` | 默认 local / 384 维 |
| ASR | `ASR_PROVIDER`, `ASR_API_BASE`, `ASR_API_KEY`, `ASR_MODEL`, `ASR_TIMEOUT_SECONDS` | 默认未配置；超时 60s |
| 知识库 | `KNOWLEDGE_TOP_K_DEFAULT`, `KNOWLEDGE_TOP_K_MAX` | 默认 3、最大 5 |

## 11. 安全设计

- 访客 Cookie 使用 HMAC 签名、`HttpOnly`、`SameSite=Lax`，生产 HTTPS 下启用 `Secure`；所有资源访问按 `guest_id` 校验归属。
- 内部接口使用 `X-Internal-Token` 恒定时间比较；生产环境必须替换默认开发令牌。
- 公共写接口强制幂等键，限制滥用与重放。
- 访客创建接口启用进程内滑窗限流（单节点边界）。
- CORS/Origin 仅作用于公共 API；生产环境应配置精确前端域名。
- 上传音频校验大小、MIME、文件魔数和声明时长，落盘文件名由服务端生成并限制在数据目录内。
- 错误响应不返回堆栈或数据库细节；支持 `ENV=prod` 关闭 `/docs`、`/redoc`、`/openapi.json`。
- 请求与审计信息包含 `requestId`、幂等资源 ID、会话事件序列，便于串接排障。

## 12. 工程质量与验证

| 质量门禁 | 现状 |
|---|---|
| 语法编译 | `compileall` 通过 |
| 自动化测试 | 27 passed（API 合同 6、语音/SSE 6、RAG/并发生命周期 7、防幻觉 8） |
| 全链路冒烟 | `backend/scripts/smoke_e2e.py` → `ok=true`，隔离 SQLite 重建并验证 200 题知识库、6 轮作答、报告与事件重放 |
| 接口契约 | 22 paths / 22 operations，OpenAPI 导出至 `docs/openapi.json` |
| 数据库规模 | 26 张表，关键唯一约束与版本冻结字段已落表 |
| 幂等与并发 | 合同测试覆盖重复提交回放、同键不同内容冲突、并发内部决策只允许一个提交 |

## 13. 面向生产环境的演进方向

1. **存储层**：从 SQLite 迁移至 PostgreSQL，冻结首版 schema 并引入 Alembic；高并发下使用连接池与更细粒度锁。
2. **任务层**：将 `background_tasks` 拆为 Redis/Celery、RQ 或独立队列服务，减少长事务持锁。
3. **限流与缓存**：访客限流与知识索引缓存迁移至 Redis，支持多实例一致。
4. **语音**：补真实音频解码/静音检测与对象存储，替换本地文件目录。
5. **可观测性**：接入结构化日志、指标（延迟、队列深度、失败率）、链路追踪与告警。
6. **外部模型治理**：为 LLM/Embedding/ASR 建立密钥托管、配额、熔断、审计与离线评估基线。
7. **前端流式体验**：如产品需要逐字输出，再扩展 token 级 SSE `reply.delta`，并保持答案级事件不变。

## 14. 关键代码入口

| 入口 | 文件 |
|---|---|
| 应用工厂与生命周期 | `backend/app/main.py` |
| 配置 | `backend/app/config.py`、`backend/.env.example` |
| 数据库与事务 | `backend/app/db.py`、`backend/app/models.py` |
| 公共会话/报告路由 | `backend/app/api/public_sessions.py` |
| 作答/语音/SSE 路由 | `backend/app/api/public_interactions.py` |
| 内部 Agent/RAG 路由 | `backend/app/api/internal.py` |
| 会话服务 | `backend/app/services/interview_service.py` |
| 内部决策提交 | `backend/app/services/decision_service.py` |
| 音频与转写 | `backend/app/services/audio_service.py` |
| RAG 服务 | `backend/app/rag/service.py`、`backend/app/rag/index.py` |
| 防幻觉实现 | `backend/app/agent/guard.py`、`scoring.py`、`report_builder.py` |
| Worker | `backend/app/worker.py` |
| 全链路验收 | `backend/scripts/smoke_e2e.py` |
