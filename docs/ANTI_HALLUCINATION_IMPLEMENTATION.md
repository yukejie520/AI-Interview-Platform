# 知面 ZHIMIAN · 防幻觉方案落地说明

> 对应设计输入：`docs/reference/ANTI_HALLUCINATION_DESIGN.md`  
> 落地状态：**本地确定性链路已实现并通过自动化验收**（2026-12-18）。外部 LLM / Embedding / ASR 协议适配已实现，但本次验收未联网调用付费服务。  
> 验收基线：`27 passed`、`compileall: OK`、`smoke_e2e: ok=true`（证据见 `docs/BACKEND_ACCEPTANCE.md`）。

## 0. 结论

知面不把大模型的自由文本直接当作报告。系统将可信链路拆成五道可检查的门槛：

1. **输入可信**：只有候选人最终确认的 `finalText` 才进入证据链；会话结束时冻结不可变快照。
2. **来源可追**：知识库按版本不可变存储，检索写入轨迹，每条评价陈述保留回答引文和知识证据引用。
3. **结论独立核验**：Hallucination Guard 重新读取快照、回答偏移和知识块，独立复算规则；配置外部 LLM 时再做盲输入语义核验，异常一律 fail-closed。
4. **分数服务端算**：只统计 `completed + supported` 的 claim；覆盖不足返回 `null`，不按 0 分补洞；组装器再次检查不变量。
5. **发布有闸门**：未通过核验不写入已发布报告；发布后每次读取 R2 都重新计算 SHA-256 并做白名单投影。

一句话：**模型只产生候选判断，不能决定引用是否真实、分数是否成立、报告是否可以发布。**

## 1. 五个问题与落地结果对照

| 问题 | 已落地控制 | 主要代码 / 数据表 | 自动化证据 |
|---|---|---|---|
| ① 回答证据及版本管理如何落地 | 确认后的 `finalText` 双写 `messages` / `answers`，保存原文、SHA-256、回答版本与确认凭据；语音确认版本单调递增、旧确认撤销、一次性消费；会话结束时冻结 `SessionSnapshot` 与快照哈希 | `interview_service.py`、`audio_service.py`；`answers`、`messages`、`transcription_confirmations`、`session_snapshots` | `test_audio_sse.py` 6 项；`test_anti_hallucination.py` 引用校验相关用例 |
| ② RAG 知识库及引用追踪如何实现 | 官方题库导入为 200 篇文档并按内容哈希生成不可变知识版本；切块保留偏移；本地 384 维向量 + BM25 + RRF 混合检索；每次检索落 `RetrievalRecord`；`Claim → ClaimEvidence → KnowledgeChunk → KnowledgeDocument → KnowledgeVersion` 全链路留痕并可重取 | `rag/*`、`knowledge_seed.py`、`evaluator.py`、`internal.py`；`knowledge_*`、`retrieval_records`、`claim_evidence` | `test_rag_guard.py` 7 项；E2E `retrievalRecords=10`、`claimEvidence=18` |
| ③ Hallucination Guard 如何独立核验 | 确定性检查（归属、快照、量表、角色、偏移、精确引文、知识块重取哈希）+ 独立规则复算 + 可选盲输入语义 LLM；核验记录逐条持久化；任一协议/解析异常使待核验 claim 进入 `failed`，不可发布 | `agent/guard.py`；`verification_records` | `test_guard_rechecks_exact_quote_knowledge_evidence_and_incorrect_status`、`test_independent_llm_layer_has_blind_inputs_and_fails_closed` 等 |
| ④ 服务端如何校验评分和核验结果 | 仅 `completed + supported` 进入服务端确定性算分；维度按权重与覆盖阈值计算，证据不足为 `null`；组装器校验五维集合、0–100 分数、claim 子集与摘要/建议引用；R2 读取时重算内容哈希 | `agent/scoring.py`、`report_builder.py`、`interview_service.py`；`reports`、`report_versions` | `test_score_report_only_counts_verified_supported_claims_and_enforces_coverage`、`test_server_score_and_publication_gate_reject_out_of_range_and_unverified_refs`、`test_published_report_integrity_is_reverified_before_return` |
| ⑤ 核验失败如何阻止不可信报告发布 | `failed` 先按任务预算重试，耗尽后进入 `failed`；无语义矛盾时对 `contradicted` 进入 `review_required`；无 `supported` claim 进入 `insufficient_data`；组装不变量失败进入 `review_required`；只有 `assemble_and_publish` 成功才写 `ReportVersion(status="published")` | `worker.py`、`report_builder.py`；`background_tasks`、`reports`、`report_versions` | `test_report_verification_failure_retries_then_blocks_report`、`test_report_verification_contradiction_blocks_with_review_required`、`test_zero_supported_claims_yields_insufficient_data_not_a_report` |

## 2. 可信数据流与信任边界

```text
V4 语音确认 / C1 文字提交
        │  finalText + finalTextSha256 + answerRevision
        ▼
Message / Answer ──(S5)──▶ SessionSnapshot(冻结 payload + SHA-256)
                                      │
                                      ├─ 冻结 questions / rubric / messages / answers
                                      └─ 冻结 questionBankVersion / rubricVersion / knowledgeVersion
                                      ▼
Evaluator 生成候选 Claim + ClaimEvidence（不给分、不判最终真伪）
                                      │
                                      ├─ RetrievalRecord（查询、版本、命中、耗时）
                                      └─ ClaimEvidence → KnowledgeChunk → KnowledgeDocument → KnowledgeVersion
                                      ▼
Hallucination Guard 独立核验
  1) 确定性检查：归属 / 快照 / 量表 / 角色 / 引文偏移 / 知识块重取
  2) 规则复算：重新执行 rule_assess
  3) 可选独立 LLM：盲输入 + 严格输出契约 + fail-closed
                                      │
                                      ▼
VerificationRecord（逐 claim 记录方法、状态、结论、检查明细）
                                      │
                    ┌─────────────────┴─────────────────┐
                    ▼                                   ▼
            Scoring 服务端算分                  ReportBuilder 发布闸门
        （仅 completed + supported）           （维度 / 分数 / 引用不变量）
                    └─────────────────┬─────────────────┘
                                      ▼
                   ReportVersion(published) + content_hash
                                      │
                                      ▼
                  R2 读取：重算 SHA-256 + 身份绑定 + 白名单投影
```

信任边界：

| 边界 | 不信任的输入 | 服务端控制 |
|---|---|---|
| 候选人输入 | 前端草稿、未确认 ASR 文本、过期确认、被撤销确认 | V4 单调确认版本；C1 精确匹配 `question_id` / `finalText` / SHA-256 / task revision；一次性消费 |
| 模型输出 | 自由文本、自报分数、自报“已核验”、额外字段、越权动作 | Evaluator 只产出候选 claim；Guard 重新取证；Scoring 只认 `VerificationRecord` |
| 检索结果 | 过期知识版本、其他岗位块、伪造 chunk hash | 检索按 `knowledgeVersion` 与岗位过滤；Guard 用 `refetch_evidence` 回数据库重取并比对 |
| 已发布报告 | 数据库被篡改、响应拼装错误、内部字段泄露 | 发布前内容哈希；R2 每次读取重算 hash、校验报告/会话绑定，失败 `503 REPORT_INTEGRITY_FAILED` |

## 3. ① 回答证据及版本管理

### 3.1 只有确认后的最终文本进入证据链

- 文字回答：C1 接收 `finalText`；`originalText` 可保留原始输入，若未单独提供则回退为 `finalText`。
- 语音回答：必须携带 V4 产生的 `confirmationId`；C1 成功时把 ASR 转写全文保存为 `originalText`，把用户确认/编辑后的内容保存为 `finalText`。
- 双写位置：`messages` 与 `answers` 同时保存 `original_text`、`final_text`、`final_text_sha256`、`answer_revision`、`confirmation_id`、题目及追问关联信息。
- 当前 V1 接口把已接受回答视为不可变证据，写入时 `answer_revision = 1`；语音编辑历史由 `TranscriptionConfirmation.confirmation_version` 记录，而不是覆盖已接受回答。

### 3.2 语音确认的版本与一次性凭据

V4 `create_confirmation`（`backend/app/services/audio_service.py`）执行：

1. 校验访客/会话归属、题目轮次与 `expectedVersion`。
2. 校验转写任务属于当前会话与题目，状态为 `ready`，且 `revision` 与请求一致。
3. 将旧的有效且未消费确认置为 `revoked_at`，新确认的 `confirmation_version = 历史最大值 + 1`。
4. 保存 `final_text`、`final_text_sha256`、过期时间与审计字段。

C1 `_validate_voice_confirmation`（`backend/app/services/interview_service.py`）必须同时满足：

- 确认记录属于当前访客与当前会话；
- 未撤销且 `consumed_message_id is None`；
- 未过期；
- `question_id`、`final_text`、`final_text_sha256` 与本次提交精确一致；
- 关联转写任务仍为 `ready`，`revision` 未变化，音频与题目仍匹配；
- 音频资源仍为 `uploaded` 且未过期。

校验通过后，C1 在同一事务内写入 `Message` / `Answer`，并设置 `conf.consumed_message_id = msg_id`。因此旧确认不能重放，编辑后必须重新生成新版本确认。

### 3.3 会话快照冻结

S5 结束时，`freeze_session_snapshot` 将以下内容冻结到 `session_snapshots.payload`：

- `session`：岗位、版本、`throughSeq`、回答/跳过计数、起止时间；
- `steps`、`questions`、`rubric`；
- `messages`：`messageId`、`seq`、角色、`finalText`、`finalTextSha256`、`answerRevision`、题目关联；
- `answers`：回答 ID、消息 ID、题目/追问、模态、最终文本与哈希；
- 三个版本字段：`question_bank_version`、`rubric_version`、`knowledge_version`。

`snapshot_hash = sha256_json(payload)`，同时保存 `session_version` 与 `through_seq`。Evaluator 与 Guard 只读取该快照，不会在报告生成过程中回读一份已经变化的会话状态。

## 4. ② RAG 知识库及引用追踪

### 4.1 离线知识版本构建

构建链路：

```text
知面_题库.xlsx（200 题）
  → build_question_bank_documents：每题 1 篇 KnowledgeDocument
  → chunk_text：标题/句子边界感知切块
  → Embedding：默认 LocalHashEmbedder（384 维，TF 特征哈希，L2 归一化）
  → KnowledgeVersion：id = kb-<content_hash[:12]>
  → 激活新版本，旧版本置 retired
```

验收版本：`kb-e2b8e83b0474`，含 `200` 篇文档、`586` 个知识块。题面、参考答案、评分要点、追问提示、模块、难度、来源均进入文档或元数据。

不可变约束：

- `KnowledgeVersion` 记录 `content_hash`、embedding provider/model/dim、chunker 版本、文档数与块数；
- `KnowledgeDocument` / `KnowledgeChunk` 归属具体 `version_id`，不原地修改；
- 相同内容哈希复用已有版本；重新激活复用已有不可变数据；
- 会话创建与 S5 快照冻结 `knowledgeVersion`，报告只检索该版本。

### 4.2 切块与 Embedding

`backend/app/rag/chunker.py` 参数：

| 参数 | 值 | 作用 |
|---|---:|---|
| `target_chars` | 380 | 目标块长，优先按句子/换行聚合 |
| `overlap_chars` | 60 | 相邻块重叠上下文 |
| `max_chars` | 800 | 过长句硬切上限 |

每个知识块保留：`chunk_index`、`char_start`、`char_end`、`heading`、`content_hash`、`embedding`、`embedding_dim`。

默认 `LocalHashEmbedder`：

- `blake2b` 将 token 映射到 384 维；
- 词频使用 `1 + log(tf)` 做 sublinear TF；
- 输出 L2 归一化 float32 向量；
- 完全离线、可复现、零 API 费用。

可通过 `ZHIMIAN_EMBEDDING_PROVIDER=openai_compat` 切换外部 embedding；切换后必须重建知识版本，避免查询向量与旧索引维度或不一致分布混用。

### 4.3 混合检索与轨迹

`RagService._search_impl` 与 `RagIndex.search`：

1. 按 `jobId` 过滤当前岗位或 `common` 知识块；
2. BM25（`k1=1.5`、`b=0.75`）与向量 cosine（矩阵内积）各产生排名；
3. RRF 融合：`sum(1 / (60 + rank + 1))`；
4. 规则加权：权威度 `primary 1.15 / secondary 1.0 / tertiary 0.9`，题号命中 `×1.25`，查询 token 重合度 `>= 50%` 时 `×1.08`；
5. 返回 `topK`（默认 3，范围 1–5），每次检索写入 `RetrievalRecord`（query、topK、knowledgeVersion、filters、results、status、latencyMs）；
6. 内部 I3 接口做白名单投影，只对外暴露 `evidenceId / excerpt / source / score`，不泄露 `chunkId`、`retrievalId` 等内部定位。

### 4.4 引用链与证据重取

引用链固定为：

```text
Claim
  └─< ClaimEvidence
         └── chunk_id → KnowledgeChunk
                        ├── document_id → KnowledgeDocument
                        └── version_id  → KnowledgeVersion
```

`Claim` 保存：

- `criterion_id`、`dimension_key`、`proposed_status`；
- `answer_message_id`、`quote`、`quote_start`、`quote_end`；
- `rationale`、`derived_from`。

`ClaimEvidence` 保存：

- `chunk_id`、`document_id`、`knowledge_version`；
- `chunk_hash`、`quote`、`locator`、`support_type`、`score`。

Evaluator 为每条 claim 按“题干 + 回答片段”检索 `top_k=2` 并挂载证据；检索失败时不会伪造知识证据，claim 仅保留回答引文，由 Guard 与覆盖阈值决定是否足够支持结论。

Guard 不信任 `ClaimEvidence` 中保存的摘要，而是通过 `rag.refetch_evidence(db, chunk_id, snapshot.knowledge_version)` 回数据库重取，并核对：

- `chunkId`、`documentId`、`knowledgeVersion` 与引用一致；
- 重取块 `contentHash` 与记录一致；
- 块所属岗位为当前报告岗位或 `common`；
- 引用的知识版本等于快照冻结版本。

## 5. ③ Hallucination Guard 如何独立核验

入口：`backend/app/agent/guard.py::verify_claims`。Guard 对每条 claim 生成 `VerificationRecord`，不修改回答、不直接算分、不发布报告。

### 5.1 第一层：确定性检查

每条 claim 都执行以下检查，结果写入 `VerificationRecord.checks.deterministic`：

| 检查 | 内容 |
|---|---|
| `claim_belongs_to_report` | `claim.report_id == report_id` |
| `claim_in_snapshot_session` | `claim.session_id == snapshot.session_id` |
| `proposed_status_allowed` | 状态属于 `MET / PARTIAL / INCORRECT / NOT_OBSERVED / INSUFFICIENT` |
| `criterion_exists` | 量表 criterion 存在 |
| `criterion_dimension_matches` | criterion 所属维度与 claim 维度一致 |
| `criterion_type_matches` | criterion ID 与 claim 引用的 criterion 一致 |
| `candidate_message_exists` | 回答消息存在且角色为 `candidate` |
| `message_within_through_seq` | 消息序号不超过快照 `through_seq` |
| `quote_offsets_valid` | 引文起止偏移合法 |
| `quote_exact_match` | `text[quote_start:quote_end] == quote` |
| `knowledge_evidence_refetch_valid` | 已挂载知识证据逐条重取并通过版本/哈希/岗位校验 |

任一确定性检查失败，该 claim 直接判 `contradicted`，不再交给后续 LLM 核验。

### 5.2 第二层：规则复算

Guard 对同一快照回答重新执行 `rule_assess(criterion, finalText, question)`，不沿用评估器的最终结论：

- 候选 `INCORRECT`：当前 V1 无反证支持路径，直接判 `contradicted`；
- 候选 `INSUFFICIENT / NOT_OBSERVED`：独立规则也为不足时判 `insufficient`，否则 `contradicted`；
- 候选 `MET / PARTIAL`：必须与独立规则结论一致才判 `supported`；独立规则为不足时判 `insufficient`，其余判 `contradicted`。

这意味着 `supported` 是严格匹配，不是“模型自认为有道理”。

### 5.3 第三层：可选的独立语义 LLM 核验

仅当配置了外部 LLM（`settings.has_llm`）且 claim 已通过确定性检查、未被规则层直接否定时启用。调用输入只含：

`claimId`、`criterionId`、`criterionLabel`、`criterionDescription`、`question`、`referenceAnswer`、`scoringPoints`、`questionType`、`rawAnswer`、`quote`、`proposedStatus`。

刻意排除：评估器 `rationale`、评估器分数、规则权重、其他 claim 的结论。调用温度为 `0.0`，输出必须严格满足：

```json
{"results":[{"claimId":"claim_...","verdict":"supported|contradicted|insufficient"}]}
```

服务端校验项包括：

- 顶层只有 `results` 且为列表；
- 条数与请求一致；
- 每条键集合严格为 `claimId`、`verdict`；
- `claimId` 集合无缺失、无重复、无越界；
- `verdict` 只能取 `supported / contradicted / insufficient`。

任何网络异常、超时、JSON 解析失败或契约校验失败，`llm_verdicts=None`；所有尚未被确定性/规则层直接拦截的 claim 记录为 `status="failed"`、`verdict=None`。**核验没完成，不等于核验通过。**

### 5.4 核验记录与汇总

`verification_records` 持久化：

- `claim_id`、`report_id`；
- `method`：`deterministic / rule / llm_independent`；
- `status`：`completed / failed`；
- `verdict`：`supported / contradicted / insufficient / null`；
- `independent_status`（规则层独立状态）；
- `rationale`；
- `checks`（deterministic / rule / llm 元数据）；
- `verifier_provider`、`verifier_model`、`call_id`、`latency_ms`。

汇总结构包含 `total / supported / contradicted / insufficient / failed / verificationIds / method`，通过条件为：

```text
ok = (failed == 0) and (contradicted == 0)
```

## 6. ④ 服务端如何校验评分和核验结果

### 6.1 服务端确定性算分

`backend/app/agent/scoring.py::score_report` 只接受同时满足 `status == "completed"` 且 `verdict == "supported"` 的 claim。

状态映射：

| 候选状态 | 数值 |
|---|---:|
| `MET` | 1.0 |
| `PARTIAL` | 0.5 |
| `INCORRECT` | 0.0 |
| `INSUFFICIENT` / `NOT_OBSERVED` | 不入分 |

维度分：

```text
coverage = Σ(该维度已支持且可计分 criterion 权重) / Σ(该维度全部 criterion 权重)
dimensionScore = round(100 × Σ(value_i × weight_i) / Σ(observed_weight_i))
```

- 无任何可计分证据或 `coverage < coverageThreshold`（默认 0.5）时，维度分为 `null`；
- `null` 表示“证据不足”，不是 0 分；
- 总分默认要求 `minScoredDimensions = 3` 且 `minWeightCoverage = 0.6`；未达到时 `overallScore = null`；
- 达到时按非空维度权重加权平均。

### 6.2 报告组装不变量

`backend/app/agent/report_builder.py::assemble_and_publish` 在写入 `ReportVersion` 前强制检查：

1. `supported` claim 非空；
2. 输出维度 key 序列与 Rubric 维度完全一致、无重复；
3. 每个非空分数在 `0–100` 之间；
4. 每个维度 `claimIds` 必须是 `supported` claim ID 的子集；
5. `strengths` / `weaknesses` 与对应 claim ID 数量一致；
6. 每条建议必须绑定 `supported` claim，且 criterion 存在；
7. `summaryClaimIds` 全部来自 `supported` claim；
8. 内容规范化 JSON 计算 `content_hash` 后才附加 `integrity = {algorithm: "sha256", contentHash}`，避免哈希包含自身。

对外 `strengths` 来自 `MET` 支持项，`weaknesses` 来自 `PARTIAL` / `INCORRECT` 支持项；在当前 V1 规则层下 `INCORRECT` 会被 Guard 判为 `contradicted`，因此实际可发布的不足项以 `PARTIAL` 为主。

### 6.3 发布投递与 R2 读取复核

只有 `assemble_and_publish` 成功，才会：

- 写入 `ReportVersion(status="published", content=..., content_hash=...)`；
- 将 `Report.status` 置为 `ready`；
- 由 Worker 将 `session.report_status` 置为 `ready`。

R2 `get_published_report` 每次读取都做服务端复核：

1. 会话已结束；报告属于当前访客会话且 `session.report_id == report_id`；
2. `Report.status == "ready"`，存在 `status == "published"` 的 `ReportVersion`；
3. `integrity.algorithm == "sha256"`；
4. 去掉 `integrity` 后重新计算规范化 JSON SHA-256；
5. 计算值必须同时等于 `ReportVersion.content_hash` 和 `integrity.contentHash`；
6. `raw.reportId`、`raw.sessionId` 必须与当前报告/会话一致；
7. `dimensions`、`suggestions` 项结构合法。

任一步失败返回 `503 REPORT_INTEGRITY_FAILED`，不返回报告正文。校验通过后只返回白名单投影：

- 顶层：`reportId / sessionId / jobId / sessionVersion / rubricVersion / generatedAt / status / scale / overallScore / summary / dimensions / strengths / weaknesses / suggestions`；
- 维度：`key / label / score / rationale / messageIds / evidenceIds`；
- 建议：`dimension / action / acceptance`。

`integrity`、`claims`、`verificationSummary`、`scoringCalculation`、`snapshotId`、`knowledgeVersion` 均保留在内部审计数据中，不通过 R2 暴露。响应头固定 `Cache-Control: no-store`。

## 7. ⑤ 核验失败时如何阻止不可信报告发布

`backend/app/worker.py::_run_report` 的发布闸门：

| 场景 | 内部分支 | 会话对外状态（R1） | 是否生成 `ReportVersion` | 是否重试 |
|---|---|---|---|---|
| 无 claim，或 `supported == 0` | `_set_insufficient` | `insufficient_data` | 否 | 否 |
| `summary.failed > 0` 且任务仍有重试额度 | `report.status=failed`，任务重新排队，错误码 `VERIFICATION_FAILED` | `pending`（内部生成状态归一） | 否 | 自动重试（默认最多 2 次尝试） |
| `summary.failed > 0` 且重试耗尽 | `report.status=failed`，任务失败 | `failed`，附 `error` | 否 | 不再自动重试 |
| 无 `failed` 且 `contradicted > 0` | 错误码 `VERIFICATION_CONTRADICTION`，任务失败 | `review_required`，附 `error` | 否 | 否 |
| `ReportAssemblyError` | 错误码 `REPORT_ASSEMBLY_REJECTED`，任务失败 | `review_required`，附 `error` | 否 | 否 |
| 核验通过且组装不变量通过 | `assemble_and_publish` | `ready` | 是，`status=published` | 否 |

失败优先级：若同一轮同时出现 `failed` 与 `contradicted`，先按“核验未完成”走 `VERIFICATION_FAILED`；只有 `failed == 0` 时才直接以语义矛盾进入 `review_required`。

另外三层防线：

1. **发布前**：Worker 未调用 `assemble_and_publish` 成功，数据库不会出现 published 版本。
2. **发布事务内**：ReportBuilder 的硬不变量不通过直接抛 `ReportAssemblyError`，整次报告任务进入 `review_required`。
3. **发布后读取**：R2 每次重算哈希并做报告/会话绑定，数据库内容被改动或版本不一致时 `503 REPORT_INTEGRITY_FAILED`。

补充：`VERIFICATION_FAILED` 的 `error.retryable` 反映失败类型属于可重试故障；当前公开合同没有独立的“重试报告”接口，重试由 Worker 在预算内自动完成，前端不应把它解释为可直接重复提交 S5。

## 8. 代码、数据表与测试索引

| 模块 | 文件 | 数据表 / 关键职责 |
|---|---|---|
| 回答与快照 | `backend/app/services/interview_service.py` | `answers`、`messages`、`session_snapshots`；C1 校验、快照冻结、R1/R2 |
| 语音确认 | `backend/app/services/audio_service.py` | `transcription_confirmations`；V4 单调确认与撤销 |
| 知识构建 | `backend/app/services/knowledge_seed.py`、`backend/app/rag/chunker.py`、`embeddings.py`、`service.py` | `knowledge_versions / documents / chunks`、`retrieval_records` |
| 混合索引 | `backend/app/rag/index.py` | BM25 + cosine + RRF + 规则加权 |
| 评估候选 | `backend/app/agent/evaluator.py` | `claims`、`claim_evidence`；只产候选，不给分 |
| 独立核验 | `backend/app/agent/guard.py` | `verification_records`；确定性 + 规则 + 可选 LLM |
| 算分与组装 | `backend/app/agent/scoring.py`、`report_builder.py` | `reports`、`report_versions`；分值、引用与哈希 |
| 发布闸门 | `backend/app/worker.py` | 任务重试、状态迁移、失败封锁 |
| 内部投影 | `backend/app/api/internal.py` | I3 RAG 白名单输出 |

### 8.1 自动化证据

`backend/tests/test_anti_hallucination.py`（8 项）：

1. `test_score_report_only_counts_verified_supported_claims_and_enforces_coverage`
2. `test_published_report_integrity_is_reverified_before_return`
3. `test_guard_rechecks_exact_quote_knowledge_evidence_and_incorrect_status`
4. `test_independent_llm_layer_has_blind_inputs_and_fails_closed`
5. `test_report_verification_failure_retries_then_blocks_report`
6. `test_report_verification_contradiction_blocks_with_review_required`
7. `test_zero_supported_claims_yields_insufficient_data_not_a_report`
8. `test_server_score_and_publication_gate_reject_out_of_range_and_unverified_refs`

相关链路测试：`test_rag_guard.py` 7 项（知识版本/证据重取、Worker 租约、结束会话取消在途任务、显式重试、内部决策校验与并发）、`test_audio_sse.py` 6 项（语音确认版本、撤销/过期、转写轮次、SSE 重放）、`test_api_contract.py` 6 项（OpenAPI、幂等、错误信封、访客隔离）。

全量结果：`27 passed in 13.29s`。端到端验收（fixture 参考答案）：

- `ok=true`，`durationMs=1052`，`generatedAt=2026-12-18T18:11:11+0800`；
- `claims=9`、`claimEvidence=18`、`verificationRecords=9`、`retrievalRecords=10`；
- `snapshotId=snap_bdf750c02734e9e3`；
- 报告 `rep_ba052a98faf5da2f`：`status=ready`，`integrityVerified=true`；
- `contentHash=8d91ab4714993ae8cfd19c8f54de1321613668a160baa2a0e4cae80faf73d649`。

> `overallScore=100` 来自 fixture 参考答案与评分要点，仅证明核验、算分、发布和完整性链路工作，不代表真实考生能力分布。

## 9. 当前边界与后续增强项

1. **默认本地模式**：本次未真实调用付费 LLM / Embedding / ASR；外部模式已有协议与严格输出校验，但上线前仍需真实联调并补录延迟、错误率、费用与核验样本。
2. **独立语义层按配置启用**：默认无外部 LLM 时，Guard 使用确定性检查 + 规则复算。不能把规则模式标称为 CoVe 或外部模型独立核验。
3. **规则层不主动产生 `INCORRECT`**：当前只有外部独立 LLM 的语义核验路径可能给出冲突判断；没有反证路径时 `INCORRECT` 候选直接判 `contradicted`，不会进入已支持弱项。
4. **知识证据非强制非空**：当前允许 claim 仅由回答精确引文与量表规则支持；若业务要求所有技术事实性陈述必须绑定知识块，可新增 `knowledge_evidence_present` 门禁，而不改变现有证据链。
5. **语音级回答版本**：`answer_revision` 当前固定为 1；编辑版本由 `confirmation_version` 保存。若后续需要“已接受回答再编辑”，需扩展回答修订表与重评流程。
6. **人工复核闭环**：当前 `review_required` 会正确阻止发布，但尚未实现人工复核工单、裁决回写与二次发布事务。
7. **防御深度而非形式化证明**：本方案显著降低无依据结论、伪造引用、错误算分与篡改报告的放行概率，但不能证明模型永不出错；高影响结论仍应保留人工复核与抽样评估。
8. **生产基础设施**：SQLite + 进程内 Worker 适合本地验收；多实例部署需迁移 PostgreSQL、Redis/独立队列与集中式版本发布管理。