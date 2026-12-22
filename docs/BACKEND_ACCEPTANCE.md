# 知面 ZHIMIAN · 后端验收报告

> 版本：`0.2.0`　｜　验收日期：`2026-12-18`（Asia/Shanghai）  
> 验收范围：本地单机后端、RAG 知识库、Agent 防幻觉链路、任务 Worker、SSE、语音链路与前后端接口合同  
> 验收方式：确定性本地模式，不访问外网，不产生 LLM / Embedding / ASR 费用  
> 验收结论：**本地主链路通过，可作为后续真实外部服务联调与前端联调的稳定基线**

## 1. 验收摘要

| 验收维度 | 结果 | 证据 |
|---|---|---|
| API 合同 | **通过** | `22 paths / 22 operations`：21 个业务接口 + `GET /healthz` |
| 数据模型 | **通过** | `backend/app/models.py` 共 26 张表，关键约束与版本冻结字段已落表 |
| 自动化测试 | **通过** | `27 passed in 13.29s`（合同 6 + 语音/SSE 6 + RAG/Worker 7 + 防幻觉 8） |
| 语法编译 | **通过** | `compileall: OK` |
| 全链路冒烟 | **通过** | `ok=true`，`durationMs=1052`，`generatedAt=2026-12-18T18:11:11+0800` |
| RAG 知识库 | **通过** | 200 题、200 篇文档、586 个切块；版本 `kb-e2b8e83b0474` |
| 防幻觉链路 | **通过** | 9 条 claim / 18 条证据 / 9 条核验记录；发布后完整性复核通过 |
| SSE 与终态 | **通过** | 支持 `Last-Event-ID` 重放；会话结束后可重放 `session.ended` 并自动关闭 |
| 语音链路 | **通过（本地合同）** | 上传/转写/确认/撤销/过期/一次性消费已自动化验证；未真实调用外部 ASR |
| 真实外部模型 | **待联调** | LLM / Embedding / ASR 的 OpenAI-compatible 适配已实现，本次未联网调用 |

验收数据库与机器可读结果位于：

- `backend/data/acceptance/e2e.sqlite3`
- `backend/data/acceptance/e2e_result.json`
- `docs/openapi.json`

> 说明：本报告证明当前代码在本地确定性环境中跑通了完整业务与安全闸门，不等同于生产容量压测、真实模型效果评估或正式安全审计。

## 2. 验收环境

| 项目 | 版本 / 值 |
|---|---|
| 操作系统与 Shell | Windows / PowerShell |
| 项目目录 | `D:\AI面试平台` |
| Python | `3.14.5`（虚拟环境 `.venv`） |
| Web 框架 | FastAPI `0.168.1`、Uvicorn `0.58.0` |
| 数据与校验 | SQLAlchemy `2.1.10`、Pydantic `2.14.4`、SQLite WAL |
| 检索与题库 | NumPy `2.5.5`、OpenPyXL `3.1.5` |
| 外部协议与测试 | HTTPX `0.29.0`、pytest `9.2.0`、pytest-asyncio `1.5.0` |
| 运行模式 | `local` LLM / `local` Embedding / `unconfigured` ASR |
| 验收数据源 | 官方题库 `200` 题；Rubric 版本 `2` 条；知识版本 `1` 条 |

## 3. 验证命令与结果

以下命令均在项目根目录的 PowerShell 中执行：

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='backend'

.\.venv\Scripts\python.exe -m compileall -q backend\app backend\scripts backend\tests
.\.venv\Scripts\python.exe -m pytest backend\tests -q
.\.venv\Scripts\python.exe backend\scripts\smoke_e2e.py
```

实际结果：

| 命令 | 结果 |
|---|---|
| `compileall` | 通过，无语法错误 |
| `pytest backend\tests -q` | `27 passed in 13.29s` |
| `smoke_e2e.py` | `ok=true`，输出 `backend/data/acceptance/e2e_result.json` |

> 注意：`smoke_e2e.py` 会重建隔离验收库 `backend/data/acceptance/e2e.sqlite3`，因此每次执行都会刷新验收 ID、时间戳与哈希；本报告引用的是 `2026-12-18T18:11:11+0800` 这一轮基线。

### 3.1 自动化测试分布

| 测试文件 | 用例数 | 主要覆盖 |
|---|---:|---|
| `backend/tests/test_api_contract.py` | 6 | OpenAPI 路由契约、幂等回放/冲突、统一错误信封、访客隔离 |
| `backend/tests/test_audio_sse.py` | 6 | 音频校验、转写任务、确认版本、撤销/过期、SSE 重放与终态关闭 |
| `backend/tests/test_rag_guard.py` | 7 | 知识版本与证据重取、混合检索、Worker 租约与取消、并发决策、显式重试 |
| `backend/tests/test_anti_hallucination.py` | 8 | 引文校验、独立核验、服务端算分、发布闸门、失败封锁、R2 完整性复核 |
| **合计** | **27** | **全部通过** |

## 4. 全链路验收记录

### 4.1 主流程轨迹

验收脚本通过真实 ASGI 请求完成以下链路：

1. 创建访客并签发签名 HttpOnly Cookie：`guest_5d2f04a80a96e0c0`。
2. 创建 `java-backend` 面试：`sess_10e4d934a7a3bbcd`，冻结题库 / Rubric / 知识版本快照。
3. 通过内部接口完成一次 RAG 检索：返回 3 条证据，首条分数 `0.035124`，并写入 `retrieval_records`。
4. 完成 6 轮作答，其中 1 次追问；主问题与追问按固定结构推进：
   - `JAVA_005` → `JAVA_005f`（追问）→ `JAVA_028` → `JAVA_034` → `JAVA_013` → `JAVA_038`。
5. 决策结果依次为：`follow_up`、`next_question`、`next_question`、`next_question`、`next_question`、`ready_to_end`，每轮均有 `completed` generation。
6. 调用 S5 结束面试，冻结 `SessionSnapshot` 并取消在途任务，再触发报告评估、独立核验、服务端算分与发布。
7. 验证第二场 `web-frontend` 无回答会话：`sess_1f7d450e0710e06c` 结束后直接进入 `insufficient_data`，不生成报告正文。
8. 验证结束态 SSE 重放：能够读取 `event: session.ended` 并正常关闭。
9. 调用 R2 读取已发布报告，服务端重新计算 SHA-256、校验绑定关系并返回白名单投影。

### 4.2 报告与审计基线

| 项目 | 验收值 |
|---|---|
| 报告 ID | `rep_ba052a98faf5da2f` |
| 报告状态 | `ready` |
| 报告总分 | `100`（fixture 参考答案，仅验证链路） |
| 五个维度 | 技术正确性、知识掌握深度、逻辑严谨性、岗位匹配度、沟通表达能力，均为 `100` |
| 优势 / 不足 / 建议数量 | `9 / 0 / 0` |
| 内容哈希 | `8d91ab4714993ae8cfd19c8f54de1321613668a160baa2a0e4cae80faf73d649` |
| 读取时完整性复核 | `integrityVerified=true` |
| 会话快照 ID | `snap_bdf750c02734e9e3` |
| Claims | `9` |
| ClaimEvidence | `18` |
| VerificationRecords | `9` |
| RetrievalRecords | `10` |

> `overallScore=100` 来自测试 fixture 中的参考答案与评分要点，只用于证明“证据校验 → 独立核验 → 算分 → 组装 → 发布 → 读取复核”全链路可运行，**不能代表真实考生能力分布**。

### 4.3 数据表计数（验收基线）

| 表 | 行数 | 表 | 行数 |
|---|---:|---|---:|
| `questions` | 200 | `knowledge_documents` | 200 |
| `knowledge_chunks` | 586 | `knowledge_versions` | 1 |
| `question_bank_versions` | 1 | `rubric_versions` | 2 |
| `interview_sessions` | 2 | `guests` | 1 |
| `answers` | 6 | `generations` | 6 |
| `messages` | 13 | `session_steps` | 10 |
| `session_events` | 22 | `session_snapshots` | 2 |
| `background_tasks` | 7 | `idempotency_records` | 11 |
| `retrieval_records` | 10 | `claims` | 9 |
| `claim_evidence` | 18 | `verification_records` | 9 |
| `reports` | 1 | `report_versions` | 1 |
| `audio_resources` | 0 | `transcription_tasks` | 0 |
| `transcription_confirmations` | 0 | `audit_logs` | 0 |

## 5. 交付清单与验收核对

### 5.1 API 与合同

- [x] 22 条路由 / 22 个 OpenAPI operation 全部实现，导出至 `docs/openapi.json`。
- [x] 公共接口 18 条：G1、S1–S5、R1–R2、C1–C5、V1–V4、E1。
- [x] 内部接口 3 条：I1 上下文、I2 决策提交、I3 RAG 检索，均强制 `X-Internal-Token`。
- [x] 运维接口 1 条：`GET /healthz`。
- [x] 公共写接口默认强制 `Idempotency-Key`，支持 24h 回执回放与同键异载荷冲突检测。
- [x] 统一错误信封 `{code, message, requestId, retryable}`；错误不泄露堆栈与数据库细节。
- [x] 会话推进接口以 `expectedVersion` 实现乐观并发；冲突返回 `409` 并附 `currentVersion`。

### 5.2 数据库与业务状态机

- [x] 26 张规范化表，覆盖访客、幂等、会话、消息、回答、生成、事件、快照、音频、知识库、证据、报告、任务、题库、Rubric 与审计。
- [x] 面试固定为 5 道主问题 + 最多 1 次追问；支持暂停、恢复、结束、超时与迟到任务防护。
- [x] S5 在会话终态下具备幂等保护：重复结束不重复建报告任务，也不因旧 `expectedVersion` 产生误导性失败。
- [x] 内部决策按 `generationId` 幂等，并校验 `contextRef`、会话版本与序列号；同一轮只有一次提交生效。
- [x] 结束会话后取消在途生成，Worker 拒绝迟到结果覆盖终态。
- [x] 报告对外状态收敛为 `pending / ready / failed / review_required / insufficient_data` 五种；内部生成/核验状态统一映射为 `pending`。

### 5.3 RAG 知识库

- [x] 官方题库 xlsx 可脚本化导入为 200 题、200 篇知识文档与 586 个切块。
- [x] 知识版本以内容哈希标识并保持不可变；E2E 版本为 `kb-e2b8e83b0474`。
- [x] 本地 Embedding 为 384 维确定性特征哈希；支持切换 OpenAI-compatible Embedding 后重建版本。
- [x] 检索采用 BM25 + 向量 cosine + RRF 融合与岗位/题型加权，`topK` 支持 1–5。
- [x] 每次检索写入 `RetrievalRecord`，保存查询、版本、命中与耗时，供审计复现。
- [x] 引用链完整：`Claim → ClaimEvidence → KnowledgeChunk → KnowledgeDocument → KnowledgeVersion`。
- [x] Guard 通过 `refetch_evidence` 回库重取知识块并比对哈希，拒绝伪造或过期证据。

### 5.4 Agent 与防幻觉

- [x] Interviewer 只能提交允许的动作，不能自行出题或打分。
- [x] Evaluator 只产生候选 claim 与证据，不输出最终分数、核验结论或用户报告。
- [x] Guard 独立执行归属/快照/量表/角色/偏移/精确引文/知识块重取校验，并做规则复算。
- [x] 外部 LLM 模式采用盲输入与严格 JSON 契约；解析/协议/超时异常按 fail-closed 处理。
- [x] 服务端算分只接受 `completed + supported` 的 claim；覆盖不足返回 `null` 而不是 0 分。
- [x] ReportBuilder 在发布前校验维度集合、0–100 分数范围、claim 引用子集、摘要/建议绑定与内容哈希。
- [x] 核验失败、语义矛盾、无支持证据或组装不变量被拒时，均不会写入已发布 `ReportVersion`。
- [x] R2 每次读取重新计算 SHA-256 并校验报告/会话绑定；异常返回 `503 REPORT_INTEGRITY_FAILED`。

### 5.5 Worker、SSE 与语音

- [x] SQLite 持久化任务队列：租约认领、过期回收、有限重试、任务状态与错误码可追踪。
- [x] 转写与报告任务默认最多 2 次尝试；失败耗尽后进入终态，不在外部无限重试。
- [x] SSE 支持 `Last-Event-ID` 优先于 `afterEventId`，事件含 `id/event/data` 并能重放、去重和终态关闭。
- [x] 音频上传校验大小、MIME、文件魔数与声明时长；资源本地安全落盘并带 TTL。
- [x] 转写确认版本单调递增；编辑或重确认会撤销旧版本；C1 只接受未过期、未消费且内容精确匹配的确认凭据。

### 5.6 工程与安全

- [x] 访客 Cookie 使用 HMAC 签名、HttpOnly、SameSite；所有资源访问校验 `guest_id` 归属。
- [x] 内部接口令牌使用恒定时间比较；生产环境可关闭 Swagger/ReDoc/OpenAPI 路由。
- [x] CORS/Origin 校验、访客创建限流、路径穿越防护与统一请求 ID 已实现。
- [x] 默认 `local` 模式零外网依赖；配置集中在 `ZHIMIAN_` 环境变量并提供 `.env.example`。
- [x] 架构、API 矩阵、防幻觉实现、验收报告与 OpenAPI 五类交付文档齐全。

## 6. 防幻觉五问验收结论

| 负责人关注问题 | 落地结论 | 验收证据 |
|---|---|---|
| 1. 回答证据及版本管理如何落地 | 仅确认后的 `finalText` 进入证据链；回答保存原文、最终文本、SHA-256 与版本；语音确认单调递增、撤销、过期且一次性消费；S5 冻结会话快照与哈希 | `test_audio_sse.py`；`test_anti_hallucination.py` 引文/归属用例；`snap_bdf750c02734e9e3` |
| 2. RAG 知识库及引用追踪如何实现 | 不可变知识版本 + 切块偏移 + 384 维本地向量 + BM25/向量/RRF 检索 + 检索轨迹；证据可经五级引用链回查并重取哈希 | `test_rag_guard.py`；E2E `retrievalRecords=10`、`claimEvidence=18` |
| 3. Hallucination Guard 如何独立核验 | Guard 不信任 Evaluator 结论，重新读取快照、回答引文与知识块并做确定性校验和规则复算；外部 LLM 开启后使用盲输入独立语义核验；异常 fail-closed | `test_guard_rechecks_exact_quote_knowledge_evidence_and_incorrect_status`；`test_independent_llm_layer_has_blind_inputs_and_fails_closed` |
| 4. 服务端如何校验评分和核验结果 | 只有 `completed + supported` claim 参与服务端确定性算分；覆盖不足为 `null`；ReportBuilder 执行引用/范围/一致性不变量；R2 读取重算 SHA-256 | `test_score_report_only_counts_verified_supported_claims_and_enforces_coverage`；`test_server_score_and_publication_gate_reject_out_of_range_and_unverified_refs`；`test_published_report_integrity_is_reverified_before_return` |
| 5. 核验失败时如何阻止不可信报告发布 | Worker 发布闸门按 `failed` 重试、`contradicted` → `review_required`、无支持证据 → `insufficient_data`、组装失败 → `review_required` 处理；只有 `assemble_and_publish` 能写 published 版本 | `test_report_verification_failure_retries_then_blocks_report`；`test_report_verification_contradiction_blocks_with_review_required`；`test_zero_supported_claims_yields_insufficient_data_not_a_report` |

详细设计、代码入口、数据表与边界见 `docs/ANTI_HALLUCINATION_IMPLEMENTATION.md`。

## 7. 已知边界与上线前待办

以下事项不影响本次本地验收结论，但进入生产或正式比赛演示前应明确处理：

| 类别 | 当前状态 | 上线前建议 |
|---|---|---|
| 真实模型 / ASR 联调 | 本次未联网调用付费 LLM / Embedding / ASR | 配置正式供应商后执行一次真实端到端联调，补录延迟、错误率、费用与核验样本 |
| 独立语义核验 | 默认本地模式只跑确定性检查 + 规则复算 | 配置外部 LLM 后验证盲输入语义核验；不要在无外部模型时宣称已完成模型级独立核验 |
| 规则层语义边界 | 本地规则不主动产生 `INCORRECT` 语义反证；规则不足或候选 `INCORRECT` 会阻止发布 | 对外说明“可信但保守”；结合真实 LLM 核验与抽检样本完善覆盖 |
| 人工复核闭环 | `review_required` 会阻止发布，但尚无复核工单/裁决/二次发布接口 | 上线前补运营后台或人工复核流程 |
| 存储与任务 | SQLite WAL + 进程内 Worker + 进程内限流，仅适合单节点 | 多实例部署迁移 PostgreSQL、Redis/独立队列与集中限流 |
| 数据库迁移 | 当前由 `create_all` 建表，无 Alembic 迁移 | 冻结首版 schema 后建立 Alembic 基线 |
| SSE 粒度 | 有答案级/会话级事件，无 token 级 `reply.delta` | 若前端需要逐字输出，再扩展流式增量事件 |
| 音频解码 | 仅校验大小、MIME、魔数与声明时长，未做真实音轨解码/转码 | 接入真实 ASR 前增加解码、静音检测、对象存储与病毒扫描 |
| Worker 事务 | 等待外部调用期间仍持有数据库会话 | 高并发时改为阶段式短事务并引入连接池与超时预算 |
| 防幻觉性质 | 防御深度，不是形式化证明 | 对高影响结论保留人工抽检与离线评估，持续监控拒答/复核率 |

## 8. 交接与复现

### 8.1 首次初始化

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='backend'

.\.venv\Scripts\python.exe backend\scripts\init_db.py
.\.venv\Scripts\python.exe backend\scripts\import_question_bank.py
.\.venv\Scripts\python.exe backend\scripts\seed_knowledge.py
```

### 8.2 启动服务

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

- 健康检查：`http://127.0.0.1:8000/healthz`
- Swagger UI：`http://127.0.0.1:8000/docs`
- OpenAPI JSON：`http://127.0.0.1:8000/openapi.json`

### 8.3 交付文档导航

| 文档 | 用途 |
|---|---|
| `README.md` | 项目总览、启动、验证命令与外部服务配置 |
| `docs/BACKEND_ARCHITECTURE.md` | 分层架构、状态机、数据模型、Worker、安全与演进路线 |
| `docs/API_IMPLEMENTATION_MATRIX.md` | 22 个接口的鉴权、幂等、状态码、错误码与合同对照 |
| `docs/ANTI_HALLUCINATION_IMPLEMENTATION.md` | 防幻觉五问的代码、表、证据与边界说明 |
| `docs/BACKEND_ACCEPTANCE.md` | 本验收报告与交接基线 |
| `docs/openapi.json` | OpenAPI 3.1 机器可读合同 |

## 9. 验收签署信息

- **验收对象**：知面 ZHIMIAN 后端 `0.2.0`
- **验收日期**：2026-12-18（Asia/Shanghai）
- **验收环境**：本地单机、无外网付费调用
- **自动化基线**：`compileall: OK`；`27 passed in 13.29s`；`smoke_e2e: ok=true`
- **最终意见**：**通过本地验收，可移交后端负责人进行真实外部服务联调与前后端联调；生产上线前完成第 7 节待办。**