<div align="center">

# 知面 · ZHIMIAN

**面试，不止于回答。**

面向 Java 后端与 Web 前端的智能面试练习平台<br>
让能力被看见，让成长有依据。

[产品体验](#产品体验) · [复盘示例](#复盘示例) · [工作原理](#工作原理) · [本地运行](#本地运行) · [项目资料](#项目资料)

</div>

![知面首页：选择练习岗位或预览一轮问答](docs/assets/home.png)

## 产品体验

从选定目标岗位开始，完成一场面试；结束后回到自己的回答，看看哪些地方说清楚了，哪些值得再练一次。

| 环节 | 可以做什么 |
| --- | --- |
| 选择岗位与题型 | Java 后端、Web 前端各有 100 道题，支持技术题、项目深挖题、场景题、行为题。按选择抽取 5 道不同的主问题，本场题序固定。 |
| 作答与追问 | 在工作台输入文字，或录音后核对、编辑转写稿。提交确认后，模型可就回答中的具体说法追问，也可进入下一题。 |
| 逐题复盘 | 对照题目和自己提交的回答，查看模型点评、参考思路，以及下一次可以怎样改进。 |
| 五维反馈 | 从技术正确性、知识掌握深度、逻辑严谨性、岗位匹配度、沟通表达能力五个角度观察本场表现。五项反馈齐全时显示雷达图。 |
| 回看历史 | 从「面试记录」打开已结束的场次。记录保存在服务端 SQLite，按当前浏览器的访客身份访问，不作跨设备账号同步。 |

## 复盘示例

**例题：浏览器里的宏任务和微任务按什么顺序执行？** 下面的回答讲清了先执行一个宏任务、再清空微任务队列，但举例时只写了「微任」。点评指出了具体遗漏，并建议用 `await` 和 `setTimeout` 的输出顺序再练一次。

![Web 前端逐题复盘：候选人回答、模型点评、参考思路与下次练习建议](docs/assets/question-review.png)

*图为使用专门构造的练习回答完成的一次实际面试，不含个人面试记录。*

**如何读分数：** 普通练习的雷达图是模型对**本场已确认回答**的估分，不代表候选人的总体岗位胜任力。某一维度无法评价时保留缺项，不补零。独立核验、覆盖门槛和后端权威算分属于另一条[冻结量表试点流程](agent/assessment/)，不把普通练习估分当成正式成绩。

## 工作原理

```mermaid
flowchart LR
    UI["面试工作台"] -->|"文字 / 确认后的转写稿"| Session["会话服务"]
    UI -->|"录音"| ASR["语音识别服务"]
    ASR -->|"转写稿可编辑"| UI
    Session --> Worker["后台任务与面试 Agent"]
    KB["岗位题库与本地知识检索"] -->|"参考思路、考点"| Worker
    Worker -->|"本场问题与已确认回答"| LLM["DeepSeek"]
    LLM -->|"追问决策或教学反馈"| Worker
    Worker --> DB[("SQLite")]
    DB -->|"经服务端读取"| Review["逐题复盘与历史记录"]
```

- **前端：** Vue 3、TypeScript、Vite、Pinia、Vue Router、Element Plus。
- **后端：** FastAPI、SQLAlchemy、SQLite；后台任务推进会话并生成反馈。
- **知识与证据：** 从两岗题库构建本地索引，按岗位和题目检索参考材料。候选人原话与参考资料分开使用，不把资料中的经历当作候选人说过的话。默认本地检索不依赖外部 Embedding 服务。

## 本地运行

以下步骤适用于 Windows x64。准备 Python 3.14、Node.js（20.19 及以上的 20.x，或 22.12 及以上版本）和 npm。在项目根目录打开两个 PowerShell 窗口。

**1. 窗口一：安装后端依赖，检查运行材料。**

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r deploy/requirements-win-x64-py314.lock
.\.venv\Scripts\python.exe tools/start_local.py --check
```

`--check` 只核验随包提供的题库和量表，不调用模型。准备好自己的 DeepSeek 凭据后，在同一窗口设置：

```powershell
$env:ZHIMIAN_LLM_PROVIDER = "deepseek"
$env:ZHIMIAN_LLM_API_BASE = "https://api.deepseek.com/v1"
$env:ZHIMIAN_LLM_MODEL = "deepseek-flash"
$env:ZHIMIAN_LLM_API_KEY = [Net.NetworkCredential]::new('', (Read-Host 'DeepSeek API Key' -AsSecureString)).Password
$env:ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED = "1"
$env:ZHIMIAN_LLM_MAX_RETRIES = "0"
$env:ZHIMIAN_REPORT_MAX_ATTEMPTS = "1"
```

如需语音，请在启动前设置 `ZHIMIAN_ASR_PROVIDER`、`ZHIMIAN_ASR_API_BASE` 和 `ZHIMIAN_ASR_API_KEY`；使用兼容转写服务时还应指定 `ZHIMIAN_ASR_MODEL`。参见[环境变量示例](backend/.env.example)。未配置语音也可以文字作答。真实供应商调用可能计费；不要把密钥写入源码或提交到 Git。

```powershell
.\.venv\Scripts\python.exe tools/start_local.py --live
```

**2. 窗口二：安装并启动前端。**

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

打开 <http://127.0.0.1:5173/>，选择岗位开始练习。后端健康检查：<http://127.0.0.1:8000/healthz>。这些是本机地址，不是公开演示站。

## 项目资料

| 材料 | 具体路径 |
| --- | --- |
| **项目源代码** | [前端工作台 `frontend/src/`](frontend/src/) · [后端服务 `backend/app/`](backend/app/) · [面试 Agent 与证据核验 `agent/`](agent/) |
| **本地知识库资料** | [知识库说明 `knowledge/README.md`](knowledge/README.md) · [双岗位题库 `data/raw/知面_题库.xlsx`](data/raw/知面_题库.xlsx) · [逐题来源索引 `knowledge/SOURCES.tsv`](knowledge/SOURCES.tsv) |
| **工程开发过程文档及相关材料** | [文档目录 `docs/`](docs/) · [需求追踪](docs/REQUIREMENTS_TRACEABILITY.md) · [Agent 架构](docs/AGENT_ARCHITECTURE.md) · [接口实现矩阵](docs/API_IMPLEMENTATION_MATRIX.md) · [OpenAPI](docs/openapi.json) |
