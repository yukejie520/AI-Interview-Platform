# 知面 ZHIMIAN · 项目负责人交付总览

> 项目名称：AI 模拟面试与能力提升软件「知面 ZHIMIAN」  
> 交付范围：后端服务 + RAG 知识库 + 防幻觉可信报告链路 + 服务端集成 + 联调文档  
> 版本：`0.2.0`　｜　交付日期：`2026-12-18`（Asia/Shanghai）  
> 验收结论：**本地主链路验收通过，可作为项目阶段成果提交审阅，并进入真实外部服务与前端联合联调**

## 1. 一页结论

| 维度 | 交付结果 |
|---|---|
| 后端 API | FastAPI 服务可本地启动，`22 paths / 22 operations` 已实现并导出 OpenAPI 3.1 |
| 数据库 | 26 张规范化表，覆盖访客、会话、回答、生成、任务、音频、题库、知识库、证据、核验与报告 |
| RAG 知识库 | 官方题库 200 题 → 200 篇知识文档 → 586 个切块；版本 `kb-e2b8e83b0474`；混合检索 + 引用回查 |
| Agent 防幻觉 | 证据链、独立规则核验、盲输入可选语义核验、服务端算分、发布闸门、报告哈希复核全部落地 |
| 语音与 SSE | 音频上传/转写任务/确认/撤销闭环通过合同测试；SSE 支持 `Last-Event-ID` 重放与终态关闭 |
| 自动化验证 | 语法编译通过；`27 passed`；全链路冒烟 `ok=true`（`durationMs=1052`） |
| 交付材料 | 架构、API 矩阵、防幻觉实现、验收报告、OpenAPI、E2E 实测记录、前端联调说明齐全 |

本地验收不访问外网、不产生付费模型调用。真实 LLM / Embedding / ASR 供应商配置后需补做一次真实联调与效果评估。

## 2. 负责人建议阅读顺序

1. **本文**：快速了解范围、结果、边界和待协调事项。
2. [`docs/BACKEND_ACCEPTANCE.md`](docs/BACKEND_ACCEPTANCE.md)：查看验收基线、实测轨迹、核对清单与上线前待办。
3. [`docs/ANTI_HALLUCINATION_IMPLEMENTATION.md`](docs/ANTI_HALLUCINATION_IMPLEMENTATION.md)：查看“防幻觉五问”如何落到表、代码与测试。
4. [`docs/API_IMPLEMENTATION_MATRIX.md`](docs/API_IMPLEMENTATION_MATRIX.md) 与 [`docs/openapi.json`](docs/openapi.json)：核对接口范围与前后端合同。
5. [`FRONTEND_HANDOFF.md`](FRONTEND_HANDOFF.md)：查看交给前端工程师的联调入口与协作约定。
6. [`docs/BACKEND_ARCHITECTURE.md`](docs/BACKEND_ARCHITECTURE.md)：需要评审技术方案或后续扩展时再查阅。

## 3. 任务范围完成对照

### 3.1 后端开发

| 任务要求 | 完成情况 | 证据 / 说明 |
|---|---|---|
| Python FastAPI | 已完成 | FastAPI 0.168.1 + Uvicorn；应用工厂与生命周期管理 |
| 后端 API 接口 | 已完成 | 18 个公开接口 + 3 个内部接口 + `/healthz`，OpenAPI 22/22 |
| 数据库设计与管理 | 已完成（本地验收基线） | 26 张表；SQLite WAL；版本冻结、幂等回执、审计与任务表 |
| 用户及面试会话管理 | 已完成 | 访客 Cookie、会话创建/快照/暂停/恢复/结束、5 主问题 + 1 追问状态机 |
| 面试记录和报告存储 | 已完成 | 消息、回答、生成、快照、报告版本与内容哈希持久化；报告读取时复核完整性 |
| 前后端数据交互 | 已完成并提供交付件 | API 矩阵、OpenAPI、幂等/并发/错误信封、SSE、`FRONTEND_HANDOFF.md` |

### 3.2 RAG 知识库

| 任务要求 | 完成情况 | 证据 / 说明 |
|---|---|---|
| 知识库文档处理 | 已完成 | 导入官方 `知面_题库.xlsx`，生成 200 题与对应知识文档 |
| 文本切分 | 已完成 | 生成 586 个稳定切块，保留来源定位与偏移 |
| Embedding 向量化 | 已完成（本地模式） | 384 维确定性特征哈希；支持切换 OpenAI-compatible Embedding 后重建版本 |
| 向量数据库 | 已完成（单机基线） | 向量与元数据持久化于 SQLite，并通过 `KnowledgeVersion` 管理不可变版本；生产多实例可迁移专用向量库 |
| 知识检索 | 已完成 | BM25 + 向量 cosine + RRF 融合，支持岗位/题型加权，`topK` 1–5 |
| 检索结果提供给 Agent | 已完成 | 内部 I3 检索接口 + I1 上下文 / I2 决策协作；证据随报告链路可追溯 |

### 3.3 服务端集成

| 任务要求 | 完成情况 | 证据 / 说明 |
|---|---|---|
| 大模型 API 安全调用 | 已完成（协议适配） | `openai_compat` 适配、超时/重试、Key 仅后端环境变量；默认 local 模式零费用；真实供应商待联调 |
| 语音识别服务接入 | 已完成（协议适配） | ASR `openai_compat` 适配与上传/任务/确认状态机；本地合同测试通过；真实 ASR 服务待配置后联调 |
| Agent API 接口封装 | 已完成 | I1 上下文、I2 决策、I3 检索；内部令牌保护与版本/上下文一致性校验 |
| 本地完整项目运行 | 已完成 | 单命令启动 FastAPI；首次启动自动建库、导题库、建知识索引；全链路冒烟通过 |
| 前后端联调 | 已就绪 | 接口合同、OpenAPI、错误码、SSE/音频/报告状态说明和前端交接文档已提供；待与前端完成现场联调 |

## 4. 关键交付结果

### 4.1 可运行产品能力

- 访客身份、面试会话生命周期、文字答题、跳过、暂停/恢复、结束与报告查询。
- 持久化 Worker 任务队列：租约认领、过期回收、有限重试、终态防护。
- 语音上传与转写任务合同：大小/MIME/魔数/时长校验、确认版本单调、撤销与过期控制。
- SSE 事件流：答案级/会话级事件、断线重放、心跳、终态关闭。
- 可信报告链路：证据引用、独立核验、服务端算分、发布闸门与报告完整性复核。

### 4.2 实测验收证据

| 项目 | 基线值 |
|---|---|
| 编译检查 | `compileall: OK` |
| 自动化测试 | `27 passed`（API 合同 6 + 音频/SSE 6 + RAG/Worker 7 + 防幻觉 8） |
| 全链路冒烟 | `ok=true`，`generatedAt=2026-12-18T18:11:11+0800`，`durationMs=1052` |
| 端到端主流程 | 6 轮作答（含 1 次追问）→ 结束 → 报告生成 → 报告读取完整性通过 |
| RAG | 200 题 / 200 文档 / 586 切块；E2E 检索返回 3 条证据 |
| 防幻觉审计 | 9 条 claim / 18 条 claim-evidence / 9 条核验记录 |
| 报告样例 | `rep_ba052a98faf5da2f`，`status=ready`，`integrityVerified=true` |
| 验收快照 | `snap_bdf750c02734e9e3` |

> 冒烟中的 `overallScore=100` 来自 fixture 参考答案，只验证“证据 → 核验 → 算分 → 发布 → 复核”的链路正确性，不代表真实考生分数分布或模型效果。

### 4.3 防幻觉五问闭环

| 负责人问题 | 交付结论 |
|---|---|
| 1. 回答证据及版本管理如何落地 | 仅确认后的 `finalText` 进入证据链；保存原文/最终文本/哈希；语音确认与快照版本可追踪 |
| 2. RAG 知识库及引用追踪如何实现 | 不可变知识版本、切块偏移、混合检索、检索轨迹与五级引用链均可回查 |
| 3. Hallucination Guard 如何独立核验 | 不信任 Evaluator 结论，重新取快照/引文/知识块做确定性校验与规则复算；异常 fail-closed |
| 4. 服务端如何校验评分和核验结果 | 只对 `completed + supported` 的 claim 算分；ReportBuilder 校验不变量；R2 读取时重算 SHA-256 |
| 5. 核验失败时如何阻止不可信报告发布 | 失败/矛盾/无支持证据/组装异常均不写入已发布版本；对外明确返回 `failed / review_required / insufficient_data` |

## 5. 建议交付给项目负责人的文件清单

### 5.1 核心审阅材料（必交）

| 文件 | 内容 |
|---|---|
| [`PROJECT_DELIVERY.md`](PROJECT_DELIVERY.md) | 本总览：范围完成对照、成果、证据、边界与待决策项 |
| [`docs/BACKEND_ACCEPTANCE.md`](docs/BACKEND_ACCEPTANCE.md) | 正式验收报告与复现命令 |
| [`docs/ANTI_HALLUCINATION_IMPLEMENTATION.md`](docs/ANTI_HALLUCINATION_IMPLEMENTATION.md) | 防幻觉五问的实现映射、表结构、代码与测试证据 |
| [`docs/API_IMPLEMENTATION_MATRIX.md`](docs/API_IMPLEMENTATION_MATRIX.md) | 22 条接口的实现矩阵与调用约定 |
| [`docs/BACKEND_ARCHITECTURE.md`](docs/BACKEND_ARCHITECTURE.md) | 总体架构、状态机、数据模型、Worker、安全与演进建议 |
| [`docs/openapi.json`](docs/openapi.json) | OpenAPI 3.1 机器可读合同 |
| [`backend/data/acceptance/e2e_result.json`](backend/data/acceptance/e2e_result.json) | 全链路实测结果（机器可读） |

### 5.2 评审依据与原始输入（随包归档）

| 文件 | 内容 |
|---|---|
| [`docs/reference/API_CONTRACT_DRAFT.md`](docs/reference/API_CONTRACT_DRAFT.md) | 前后端 API 合同草案（设计输入与核对基线） |
| [`docs/reference/ANTI_HALLUCINATION_DESIGN.md`](docs/reference/ANTI_HALLUCINATION_DESIGN.md) | 防幻觉方案设计说明（设计输入与核对基线） |
| `data/raw/知面_题库.xlsx` | 官方模拟面试题库 |
| `data/raw/2026 软服实验室新生实训赛题.docx` | 赛题与软件要求原始文档 |

### 5.3 可验证工程与协作文档

| 路径 | 内容 |
|---|---|
| `backend/` | 可运行源码、脚本、自动化测试、依赖与 `.env.example` |
| [`README.md`](README.md) | 安装、启动、测试、配置与已知边界 |
| [`FRONTEND_HANDOFF.md`](FRONTEND_HANDOFF.md) | 可转交前端工程师的联调入口、流程与检查清单 |
| `pytest.ini` | 测试配置 |
| `SHA256SUMS.txt` | 交付包内关键文件的 SHA-256 校验清单（打包时生成） |

> 交付包不包含 `.venv/`、`__pycache__/`、实际 `.env`、真实 API Key 或本地运行数据库，避免环境垃圾和敏感信息外泄。首次运行会自动建库、导题库并构建本地知识索引。

## 6. 本地复验方式

在交付包根目录执行（Python 3.11+）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Copy-Item backend\.env.example backend\.env

$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe -m compileall -q backend\app backend\scripts backend\tests
.\.venv\Scripts\python.exe -m pytest backend\tests -q
```

如需复现全链路冒烟（会重建隔离验收库并刷新 ID/时间/哈希）：

```powershell
.\.venv\Scripts\python.exe backend\scripts\smoke_e2e.py
```

启动服务：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

- 健康检查：`http://127.0.0.1:8000/healthz`
- Swagger UI：`http://127.0.0.1:8000/docs`

## 7. 当前边界与需要负责人协调的事项

| 事项 | 当前状态 | 建议决策 / 下一步 |
|---|---|---|
| 真实 LLM / Embedding / ASR 供应商 | 协议适配已完成，本次未联网调用付费服务 | 负责人确认供应商、预算与 Key 注入方式；配置后执行真实端到端联调与延迟/错误率/费用记录 |
| 真实语音识别联调 | 本地状态机与合同测试通过，默认 ASR 为 `unconfigured` | 确认 ASR 供应商、音频格式与时长限制，安排前后端联合验收 |
| 前后端现场联调 | 文档与后端接口已就绪 | 约定前端框架/端口、联调窗口与接口冻结确认人 |
| 人工复核闭环 | `review_required` 已阻止不可信报告发布；尚未有复核工单/裁决/二次发布 | 确认是否纳入本次演示范围；如需上线应补后台复核流 |
| 生产部署形态 | 当前 SQLite WAL + 进程内 Worker，适合单节点演示/校内验收 | 若面向真实用户，评审 PostgreSQL、Redis/独立队列、对象存储与 Alembic 迁移 |
| 真实模型效果评估 | 本地规则较保守，未做大样本效果评测 | 收集真实脱敏面试样本，评估评分一致性、拒答/复核率与用户满意度 |

## 8. 交付状态

- **可移交状态**：后端代码、RAG、防幻觉链路、测试与文档已完成本地验收。
- **建议验收意见**：同意进入真实外部服务联调与前后端联调阶段。
- **不建议误读**：`27 passed` 与 `ok=true` 证明工程链路和合同行为通过；不等同于生产压测、正式安全审计或真实大模型效果验收。

---

最后更新：`2026-12-18`　｜　对应版本：`0.2.0`　｜　文档维护：后端负责人
