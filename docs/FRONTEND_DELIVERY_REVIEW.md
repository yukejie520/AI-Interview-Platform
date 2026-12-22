# 知面｜第五阶段前端交付审查报告

**审查日期 2026-12-13　｜　结论：可评审本地前端演示，暂不具备 GitHub 完整交付或真实 AI 验收条件。**

- 本地演示通过本轮文字、录音、语音播报、基础页面与外观复测。真实转写、模型对话、检索、评分和报告尚未接通。
- 下载远端当前 main 只能得到 README。正式前端和文档尚未纳入版本管理。测试环境依赖本机已有的浏览器工具，不能声称已验证全新检出后可复现。
- 供团队评审的 [API 合同草案](API_CONTRACT_DRAFT.md) 含 18 个浏览器接口和 3 个内部等价接口。没有实施接口或更改业务逻辑。已实施情况参照 [赛题追踪矩阵](REQUIREMENTS_TRACEABILITY.md) 和 [品牌规范](BRAND_GUIDELINES.md)。本轮按不得覆盖现有文件的要求在此记录新增证据，不改旧矩阵，不提高任何真实 AI 需求的状态。

## 1. 仓库与交付清单

|核查项|实际结果|
|---|---|
|工作区|`./`|
|当前分支及 HEAD|feature/frontend · `8e78030674bf85cd54e2df1dc52e7606c33d31d8`（Initial commit）|
|本地分支|main、develop、feature/frontend 都指向该提交。仅 main 已跟踪 origin/main|
|origin|[yukejie520/AI-Interview-Platform](https://github.com/yukejie520/AI-Interview-Platform.git)|
|远端只读查询|git ls-remote --symref 显示默认 main，唯一可见 heads 引用为 main，指向相同提交。本地缓存亦仅有 origin/main 和 origin/HEAD|
|已跟踪、已修改和暂存|仅 README.md 已跟踪。已跟踪文件修改 0，暂存 0。普通 git diff 无法覆盖未跟踪源码|
|审查开始|47 个未跟踪文件。frontend 44 个、docs 2 个、根目录 Word 临时锁文件 1 个|
|本轮新增|docs/API_CONTRACT_DRAFT.md、docs/FRONTEND_DELIVERY_REVIEW.md。另在已忽略的 frontend/.verification/phase5/ 保存本地测试副本、日志、隔离构建和截图|
|忽略规则|frontend/.gitignore 排除 node_modules、dist、.verification、.env、.env.*（例外 .env.example）、*.local、*.log、*.tsbuildinfo。根赛题文件只被本机 .git/info/exclude 排除，未进入共享忽略规则|
|原件|Word SHA-256 为 `1F320A50592491C5C584967A364F5BDB6E635690E26311866F415ECBD984A478`，与上阶段一致。已知的 `~$26 软服实验室新生实训赛题.docx` 为未忽略临时锁文件，已保留。不要提交两者|
|README|SHA-256 为 `9F63AEC56209BF14157C50562CA0757E1D843E19332AAEA6A5F6B7321DA47856`。只有标题和简介，缺技术栈、目录、运行方式以及源码、知识库、过程资料三类路径。赛题七.3 尚未满足|

**建议交付白名单，未执行暂存。** frontend/src/ 下 38 个文件（18 个 Vue、15 个 TS、2 个 CSS、2 个 PNG、1 个 SVG），以及 frontend/ 下 .gitignore、index.html、package.json、package-lock.json、tsconfig.json、vite.config.ts。文档逐份审查 BRAND_GUIDELINES.md、REQUIREMENTS_TRACEABILITY.md、API_CONTRACT_DRAFT.md、FRONTEND_DELIVERY_REVIEW.md。原版和候选插图均保留，提交前确认素材授权和发布范围。不要整仓批量加入文件。私有仓库也须排除密钥、原音、临时锁文件和工具缓存。

## 2. 已交付前端能力与边界

|路径或模块|源码核对及实测|明确边界|
|---|---|---|
|首页 /|岗位快捷入口直达各自准备页，通用入口进入岗位选择。记录和概览为空状态|没有真实用户统计或历史数据|
|岗位 /jobs|Java 后端、Web 前端单选，选择后继续。换岗时清除旧选择|岗位清单来自本地 stores/jobs.ts。两个方向可选不能证明正式题库与评估模型已建成|
|准备 /prepare/:jobId?|有效岗位直达、刷新、换岗、无效 ID 及原有未接入提示均经回归|PrepareView.vue:17–23 显式 createDemoAdapter。真实入口未开放|
|工作台 /interviews/:sessionId?|独立布局，流程、消息、侧栏、输入、计时、主题、结束确认可操作，错误链接有返回入口|InterviewHeader.vue:27–30 固定演示标识及本地状态。计时依据浏览器时间，不是服务器会话心跳或暂停|
|文字输入与提交|空白拦截、桌面 Enter、Shift+Enter、移动换行、组合事件、防连发、保稿及失败提示。两种输入最终调用 store.act('answer')|实际 UI 操作成立。Pinia 内部仍只实例化演示适配器，没有在线确认回执|
|历史与状态|左右消息、时间、代码、复制、定位、滚动、跳过、主问题与追问统计、取消结束保稿、确认结束和时钟冻结|脚本按操作回放。sessionStorage 仅存岗位、时间和操作结果。刷新可恢复进度，回答正文、草稿、录音不跨页面保存|
|脚本与结束|每岗 5 主问题、前 3 题作答后各 1 次固定追问。跳过主问题时不追问。演示结束只有统计|[mock.ts](../frontend/src/api/interview/mock.ts) 第 32–78、97–99 行。追问不读关键词，未支持暂停、服务端流式输出或评估。结束不代表报告就绪|
|麦克风和试听|浏览器授权、真实采集、实时音量、时长、停止、取消、试听、暂停、重录、切换和权限拒绝降级均有证据|Web Audio 音量为本地振幅反馈，不能推断识别效果或沟通得分|
|录音资源|结束确认时停止录音，取消结束可回到试听。换题、结束、离开时清除临时地址和音轨；迟到授权测试通过|本机临时 ID 不能由服务端访问。不能把本机 blob: 链接放进正式请求|
|识别与回答|未接入提示、手填、编辑及确认路径可用，气泡注明手动填写|[工作台](../frontend/src/views/InterviewWorkspace.vue) 第 22 行未传 transcribe；[录音模块](../frontend/src/composables/useVoiceCapture.ts) 第 102–125 行在此条件下不上传。不存在真实识别结果或 ASR 联调证据|
|面试官播报|本机中文合成，播放、暂停、恢复、重播、停止、静音、缺少语音时的提示。代码围栏提示看屏幕|[播报模块](../frontend/src/composables/useQuestionSpeech.ts) 第 28–36 行仅选本地 zh-CN 声音。朗读的是预设题目，没有调用模型生成问题|

**赛题状态增量**　F05 保持已验证通过。F06、T07 有本轮补充证据，仍为开发中。F07–F10、T05 仍为仅演示。F02–F04、F11–F12、T01–T04、T06 在当前工作区无正式完成证据。不能借此推断队友在其他私有工作区的进度。E06、E08 仍缺版本记录和完整 README。合同文档仅补充工程过程材料。

## 3. 联调前要解决的问题

下表的风险来自静态审查。尚无真实服务，不能把推演出的线上问题写成已经在线复现的故障。

|优先级|具体证据与风险|建议负责人及验收条件|
|---|---|---|
|阻断远程交付|现有提交只含 README。其他机器无法从 GitHub 检出前端|队长核准白名单后另行授权版本管理，以真实里程碑保留贡献。成员 B 在干净目录独立复现。不要补造历史|
|阻断真实联调|[适配器](../frontend/src/api/interview/adapter.ts) 与 [状态管理](../frontend/src/stores/interview.ts) 分开定义。准备页和 Store 分别创建 Mock，Store 的 release 也会重置为 Mock|队长统一选择适配器和场次作用域。真实出错显示失败，不自动进入演示。正式文案、能力开关、会话恢复一并切换|
|阻断多模态|当前可选转写回调只返回字符串，无法回传正式音频、任务或确认凭据。当前 UI 承诺不上传|双方确认 V1–V4 和 C1。上传须另有明示同意、大小和时长限制、失效策略与识别失败分支。未授权时保持本地试听和文字输入|
|高|stores/interview.ts 的 act 将写操作和 refresh 放入同一 try。若未来写成功而刷新失败，可能提示重新提交。refresh 还并行取快照和消息，缺少版本水位|后端提供幂等键、版本和消息水位，队长分开“提交失败”和“已接收待同步”，对重复回执、断流和晚到回复做复测|
|高|当前 submitAnswer 仅返回 void，GenerationState 仅是类型。原始消息没有稳定的服务器 ID。InterviewStep.followUp 只有单值|锁定回复任务和消息 ID、追问层数、SSE 终态和重放规则。双方按 C3/C4/E1 用例验证无需再发回答|
|高|[请求工具](../frontend/src/api/client.ts) 仅处理同源 /api/v1 JSON，默认 15 秒。[Vite 配置](../frontend/vite.config.ts) 只监听回环接口且未配置 API 代理|后端负责同源部署与 SSE 转发，前端另设上传超时和独立事件监听。局域网手机麦克风须验证[受信任的安全上下文](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia)。本轮未开启局域网或公网|
|中|浏览器回归脚本与 playwright-core 位于被忽略的 .verification。package.json 没有自动化测试命令。旧主题脚本的两个选择器已经不唯一|成员 B 与队长另行评审可交付测试集、稳定定位方式和环境说明。本轮只修正隔离测试副本，原脚本仍需维护|

## 4. 工程验证与可复核证据

环境为 Windows、Node.js v24.16.0、npm 11.13.0、Chrome 158.0.8127.108。已安装的 10 个直接依赖版本均与 package-lock.json 对应条目一致。包括 Vue 3.5.47、Pinia 3.0.4、Vue Router 4.6.5、Element Plus 2.14.9、Vite 8.4.2、TypeScript 5.9.3。未安装依赖，未执行全新安装或全量依赖安全审计。

在 frontend/ 下执行。下表简称 P 指 `.verification/phase5/`。复用了本机现有 Playwright 与 Chrome。测试副本仅把预览指向隔离构建并分开截图目录，主题选择器复测另列。检查脚本使用既有 127.0.0.1:5173 开发服务，其他预览使用临时回环端口。本地证据受忽略规则保护，GitHub 阅读者无法直接取得这些日志。

|实际命令或测试副本|结果与范围|P 下日志|
|---|---|---|
|`npm.cmd run typecheck`|退出 0，vue-tsc --noEmit|typecheck.log|
|`npm.cmd run build -- --outDir .verification/phase5/dist`|退出 0，含再次类型检查，1670 个模块。工作台 JS 27.97 kB，gzip 10.70 kB。原 dist 未覆盖|build.log|
|`node .verification/phase5/basic.cjs`|退出 0，每个视口 10 个基础场景，含品牌、键盘、路由回退、错误 ID 和原提示|basic.log|
|`node .verification/phase5/preview.mjs`|退出 0，生产预览直接访问、刷新、触屏和导航|preview.log|
|`node .verification/phase5/text.mjs`|退出 0，Java、Web 各 4 种视口，含长回答、特殊字符、代码、滚动、取消与结束、进度恢复、存储异常和无效会话|text.log|
|`node .verification/phase5/native.mjs`|退出 0，未使用模拟麦克风。临时上下文自动授权，真实录音及试听、原生中文语音事件、拒权改用文字|native.log|
|`node .verification/phase5/synthetic.mjs --synthetic`|退出 0，Chrome 测试音源配原生 MediaRecorder。四视口音量变化、重录、切换主题、取消、确认、释放、迟到授权和无录音 API 降级|synthetic.log|
|`node .verification/appearance/controls.mjs`|退出 0，两个主题的基础控件、悬停、焦点与浮层|controls.log|
|`node .verification/phase5/theme.mjs`|**退出 1**。原选择器 .prepare .text-link 同时命中链接与按钮，在 1366 宽度中止|theme.log|
|`node .verification/phase5/theme-review.mjs`|退出 0。隔离副本将换岗定位为 .prepare a.text-link，将原提示按钮限定为带 aria-haspopup=dialog 的按钮。其余断言不变。66 个样本通过，含系统偏好、手动切换、刷新和首屏|theme-review.log，theme-review/measurements.json|

|视口|Java、Web 文字|语音区和切换主题|基础页面与外观|
|---|---|---|---|
|1920 × 1080|均通过|通过，模拟音源|通过，主题采用修正定位副本|
|1366 × 768|均通过|通过，另测本机输入|通过，主题采用修正定位副本|
|768 × 1024|均通过|通过，模拟音源|通过，主题采用修正定位副本|
|390 × 844|均通过|通过，另测拒权路径|通过，主题采用修正定位副本|

**实测音频**　Chrome 报告 3 个输入和 3 个本地中文声音。权限从 prompt 经自动化变为 granted，另一个上下文为 denied。音轨从 live 到 ended，实际录音为 `audio/webm;codecs=opus`，本次样本 21,548 字节。试听时间推进且可暂停。MP4 只通过能力探测，Ogg/Opus 在该环境探测为 false。未保存原音。未人工点系统权限框、听辨音质、使用实体手机或实测其他浏览器。中文输入法测试为组合事件模拟，不能代替实体输入法验收。工作台浏览器脚本未观察到外部或 API 请求，这是演示隔离证据，不是后端连通证据。

**截图索引**　P 下的 text/1366-java-backend-follow.png、text/1366-web-frontend-dark.png、native/native-mic.png、native/denied.png、native/speech-paused.png、synthetic/390-review.png 便于抽查。正式交付前仅归档经脱敏且获准的必要证据。

**合同校验**　从磁盘回读草案并检查 21 个不同方法与路径组合、27 段 JSON、5 条 SSE data。各接口均有参数、来源、场景、负责人、成功和错误样例。检查 URL 占位符与 path 键、GET 无实体、公共写操作幂等头、回复与历史编号、音频任务关联、五维及示例证据引用。未启动任何拟议 API。此为结构核对，不替代后端合同测试。

## 5. 协作与下一轮准入

1. **队长与成员 B 先解决可复现交付。** 逐项确认白名单、锁文件、测试归档和 README 缺项。授权前不暂存、不推送。发布后用全新检出环境查验运行方式和截图证据。
2. **前后端共同评审合同。** 优先定访客隔离、会话版本、幂等回执和恢复方式。队长维护 Vue、Pinia、媒体、适配器，后端成员维护候选 FastAPI 服务、数据库、文件、ASR、RAG、模型调用、SSE、部署及接口定义。双方只评审对方模块，不混合改动。
3. **双模态同时纳入联调门槛。** 先验证同一场次文字与录音经用户确认后使用同一 C1，拒权和转写失败可继续作答。再验证断线、并发、跨访客和迟到结果。未有真实识别前 T03/T04 不通过。
4. **队长以 Agent 负责人身份与后端确认内部运行边界。** 成员 A 提供正式双岗位题库与评分要点，后端提供可信检索来源。相同问题输入不同关键词必须能影响下一步。现场演示须使用真实模型、双岗差异化评估和可追溯报告，不能用脚本替代。

本阶段只提交本地审查材料供负责人审核，没有执行分支切换、暂存、提交、推送、合并、重置、清理或删除。
