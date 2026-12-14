# 知面（ZHIMIAN）

**智能模拟面试与能力提升平台** · 让能力被看见，让成长有依据。

知面面向计算机相关专业大学生，帮助学生按目标岗位练习技术回答、项目讲述和沟通表达。项目源于浙江工商大学软件服务外包实验室 2026 新生实训赛题，方向为智能计算。

**当前版本提供可独立运行的前端演示。** 选择 Java 后端或 Web 前端后，可以进入工作台练习回答、试听录音、跳过问题或结束面试。题目与追问来自本地 Mock 脚本，顺序由演示流程控制。系统不会根据回答内容生成新问题，也不会给出分数或报告。运行演示无需后端服务或模型密钥。

## 在 Windows 上运行

建议使用 Windows 11、PowerShell、Node.js 24 和随附的 npm。本轮检查环境为 Node.js 24.16.0 和 npm 11.13.0。建议用近期版本的 Chrome 或 Edge，并允许浏览器使用会话存储。仅在体验录音时需要麦克风及权限。

从包含 `frontend/` 的仓库根目录打开 PowerShell。首次安装或按锁文件重建依赖时运行以下命令。已有依赖目录会由 `npm ci` 重新创建。

```powershell
Set-Location .\frontend
npm.cmd ci
npm.cmd run dev
```

打开 <http://127.0.0.1:5173/>。开发服务仅监听本机，端口被占用时会退出。以后在 `frontend/` 直接执行 `npm.cmd run dev` 即可。按 `Ctrl+C` 停止服务。

在 `frontend/` 执行工程检查和生产预览。构建命令会先运行类型检查，默认产物写入 `frontend/dist/`。

```powershell
npm.cmd run typecheck
npm.cmd run build
npm.cmd run preview
```

预览地址以终端输出为准。依赖版本由 [package-lock.json](frontend/package-lock.json) 锁定，脚本定义见 [package.json](frontend/package.json)。

## 体验面试工作台

1. **选择岗位。** 首页的「开始模拟面试」进入岗位选择页。Java 后端开发工程师和 Web 前端开发工程师各有独立的准备页与演示题目，首页岗位快捷入口可直达准备页。
2. **进入演示。** 在准备页选择「进入演示工作台」。顶部展示「演示模式 · 预设内容」，可查看题目进度、当前岗位、对话和累计时间。真实面试入口尚未开放。
3. **文字回答。** 输入多行文字并发送，回答会出现在对话区。桌面端按 Enter 发送，Shift + Enter 换行。移动端用发送按钮提交。
4. **语音回答。** 切换到「语音回答」并授权麦克风。浏览器通过 MediaRecorder 采集真实音频，支持查看时长、停止、试听、取消和重新录制。录音仅供本地试听，不上传。自动语音识别（ASR）尚未接入，请试听后手动填写回答，确认后仅提交文字。无法使用麦克风时可切回文字回答。
5. **听题与结束。** 可用浏览器 SpeechSynthesis 播报预设题目，需要本机提供可用的中文语音。无法播报时仍可阅读题目。可跳过问题，或在结束确认框中查看进度和未提交的草稿，再决定继续或结束。

演示进度保存在当前标签页的 `sessionStorage` 中。刷新后可恢复进度，回答正文和录音不会恢复。首页的面试记录与能力概览目前为空状态。

### 外观

通过顶栏外观菜单选择「跟随系统」「浅色模式」或「深色模式」。默认跟随系统，仅在该模式下随系统外观变化。浅色使用冷白和银灰，深色使用 Quiet Graphite（静谧石墨）。浏览器允许本地存储时，`localStorage` 会保存主题偏好。

## 技术栈与项目结构

前端使用 Vue 3、TypeScript 和 Vite，采用 Vue Router 管理路由、Pinia 管理状态、Element Plus 提供基础交互组件。两套外观共用组件和 CSS 设计变量。

```text
.
├── README.md
├── docs/                       工程文档与审查材料
└── frontend/
    ├── index.html              页面入口
    ├── package.json            依赖与运行脚本
    ├── package-lock.json       依赖锁文件
    ├── tsconfig.json           TypeScript 配置
    ├── vite.config.ts          开发服务与构建配置
    └── src/
        ├── App.vue、main.ts    应用入口
        ├── api/                请求封装、面试适配器与演示脚本
        ├── assets/             插图与图标
        ├── components/         通用组件与面试工作台组件
        ├── composables/        录音、播报、主题等复用逻辑
        ├── layouts/            页面布局
        ├── router/             页面路由
        ├── stores/             岗位与面试状态
        ├── styles/             设计变量与基础样式
        ├── types/              岗位与面试类型
        ├── utils/              通用工具
        └── views/              首页、岗位选择、准备页与工作台
```

前端源码位于 [frontend/src/](frontend/src/)。[演示适配器](frontend/src/api/interview/mock.ts) 使用[预设脚本](frontend/src/api/interview/scripts.ts)。正式岗位题库和本地知识库资料尚未随本次前端交付提供，待团队确认目录后补充链接。

## 开发中的能力与协作

| 方向 | 尚待实现或接入 |
| --- | --- |
| 会话与语音 | 后端会话持久化、音频上传、真实 ASR 转写及结果确认 |
| 面试与检索 | 优先考虑 DeepSeek 作为核心大语言模型（LLM），负责面试对话、回答理解和评估报告生成。具体模型版本、API 接入方式及部署配置由团队共同确认。Agent 基于回答的动态追问、岗位知识库与 RAG 检索仍待开发。 |
| 评估与反馈 | 技术正确性、知识掌握深度、逻辑严谨性、岗位匹配度、沟通表达能力五维智能评分，以及基于回答证据的结构化报告和改进建议 |

队长负责前端与 Agent 核心逻辑。后端成员负责接口、会话、存储、RAG 和服务集成。题库成员整理岗位题目、参考答案与评分要点。文档与测试成员负责工程过程记录、软件测试、测试用例编写、验收证据整理，以及 PPT 和答辩材料准备。

团队计划采用 `main`、`develop` 和功能分支协作，通过 Pull Request 进行代码评审。下一步先共同确认接口草案，再联调会话、语音识别和真实面试流程，最后按需求矩阵验收评分和报告。服务密钥仅由服务端管理。

## 正式技术文档

| 文档 | 用途 |
| --- | --- |
| [docs/BRAND_GUIDELINES.md](docs/BRAND_GUIDELINES.md) | 品牌、双主题、组件与可访问性规范 |
| [docs/REQUIREMENTS_TRACEABILITY.md](docs/REQUIREMENTS_TRACEABILITY.md) | 赛题要求、实现状态和验收证据 |
| [docs/FRONTEND_DELIVERY_REVIEW.md](docs/FRONTEND_DELIVERY_REVIEW.md) | 第五阶段前端交付审查记录，反映当时的仓库与测试状态 |
| [docs/API_CONTRACT_DRAFT.md](docs/API_CONTRACT_DRAFT.md) | 前后端共同评审的接口草案，尚未定稿 |
