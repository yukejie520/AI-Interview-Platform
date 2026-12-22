# 知面｜前后端 API 接口合同草案

**评审稿 v0.1 · 2026-12-13 · 待前端、后端、Agent 负责人共同确认**

对应本地 feature/frontend 工作区，HEAD 为 `8e78030`。HEAD 仅含 README，本文核对的是同时存在的未跟踪前端源码。当前工作区未见后端实现或 OpenAPI 文件。**下文所有 HTTP 路径、响应码、状态与样例均为提案，均未联调。** 文中的问题、访客、知识来源、评估和分数均为虚构的协议样例，不是用户记录或验收结果。技术选型、服务商、部署方式和评分权重均未锁定。

## 1. 评审先看这三条路径

|场景|建议顺序|必须保证|
|---|---|---|
|首次文字面试|G1 访客 → S1 创建 → S2 快照与 C3 历史 → C1 作答 → E1 事件或 C4 查询 → S5 结束 → R1 状态 → R2 报告|一次提交只产生一个回答，一个生效的下一步决策|
|语音作答|本地录音及试听 → 明示上传并取得同意 → V1 音频 → V2 识别 → V3 结果 → 编辑 → V4 确认 → C1 同一回答入口|未确认的识别原文不能推进轮次。用户拒绝上传、识别失败或放弃时仍可改用文字|
|刷新或断线|S2 获取版本和事件水位 → C3 补消息 → E1 从水位恢复，必要时 C4 查结果|不重新开场，不重发已接受的回答，不用演示结果兜底|

**先决选择**　推荐同源 REST 命令加 SSE 单向通知，初期也可只用 REST 轮询。只有后续确定要双向实时音频时再讨论 WebSocket。本稿的语音传输是一段录音停止后一次上传。Agent、RAG 默认建议为后端内部模块；I1–I3 给出可测试的 HTTP 等价描述，若进程内调用，仅保留同名参数和返回结构，不必新增监听端口。浏览器无权调用内部操作。

## 接口速查

|编号|场景|HTTP|拟议路径|
|---|---|---|---|
|G1|建立或复用访客|POST|`/api/v1/guests`|
|S1|创建面试|POST|`/api/v1/interviews`|
|S2|获取权威会话快照|GET|`/api/v1/interviews/{sessionId}`|
|S3|暂停|POST|`/api/v1/interviews/{sessionId}/pause`|
|S4|恢复|POST|`/api/v1/interviews/{sessionId}/resume`|
|S5|结束并请求报告|POST|`/api/v1/interviews/{sessionId}/end`|
|C1|提交本轮回答|POST|`/api/v1/interviews/{sessionId}/answers`|
|C2|跳过当前问题|POST|`/api/v1/interviews/{sessionId}/skip`|
|C3|获取多轮对话记录|GET|`/api/v1/interviews/{sessionId}/messages`|
|C4|获取单轮 AI 回复|GET|`/api/v1/interviews/{sessionId}/generations/{generationId}`|
|C5|重试失败的回复任务|POST|`/api/v1/interviews/{sessionId}/generations/{generationId}/retry`|
|V1|上传音频|POST|`/api/v1/interviews/{sessionId}/audio`|
|V2|启动识别任务|POST|`/api/v1/interviews/{sessionId}/transcriptions`|
|V3|获取识别结果与失败原因|GET|`/api/v1/interviews/{sessionId}/transcriptions/{taskId}`|
|V4|确认经编辑的转写结果|POST|`/api/v1/interviews/{sessionId}/transcriptions/{taskId}/confirmations`|
|E1|订阅面试事件|GET|`/api/v1/interviews/{sessionId}/events`|
|I1|读取当前轮上下文|GET|`/internal/v1/interviews/{sessionId}/context`|
|I2|接收已确认回答并决策|POST|`/internal/v1/interviews/{sessionId}/decisions`|
|I3|按岗位检索知识与证据|POST|`/internal/v1/knowledge/search`|
|R1|查询报告状态|GET|`/api/v1/interviews/{sessionId}/report/status`|
|R2|获取最终结构化报告|GET|`/api/v1/interviews/{sessionId}/reports/{reportId}`|

## 2. 源码与建议合同对照

字段分类贯穿下文。**现**表示已有前端字段或类型，不保证已接服务。**增**表示拟增加的传输字段。**议**表示双方需确认的字段或映射。每张接口卡给出字段来源，未列在“现”或“议”的示例字段均为“增”。请求和响应中引用 ID 的字段均为字符串（事件、消息序号与版本号除外），以示例 JSON 基本类型为准。路径、查询和请求头只体现传输提案，不改变本地 TypeScript 定义。

|来源与字段|实际含义与类型|接口转换与缺口|
|---|---|---|
|现 · `InterviewSnapshot`|id、jobId 为字符串，startedAt、endedAt? 为毫秒数。steps 为 InterviewStep[]，current、turn、answered、skipped 为整数，dimensions 为 string[]|现有 current 是从 0 开始的主问题下标，追问不推进 current。turn 计已处理的主问题与追问，不等于主问题数。新增 version 单独处理暂停、恢复、生成等非答题变化|
|现 · `InterviewStep`|stage 是名称，outcome? 为 answered 或 skipped，followUp? 还可为 current|现有结构只能表达一层追问。议定首版最多一次；若允许多次，需用追问数组替换单值并迁移左栏|
|现 · `InterviewMessage`|role 为 interviewer、candidate 或 system，text 为字符串，at 为毫秒数，question? 为主问题下标，followUp? 为布尔值，answer?、questionAudio? 可选|增 messageId、seq、questionId、parentQuestionId 实现排重与归属。语音资源字段只有类型预留，当前播报由设备本地合成|
|现 · `InterviewAnswer`|modality 为 text 或 voice，originalText 与 finalText 为字符串。voice 分支还带 audio 和 transcription|文字可直接提交。语音拟用 confirmationId 引用服务端原文，避免信任浏览器伪造的识别文本。当前手填语音演示在正式模式下应走 text，禁止伪造 ready|
|现 · `AudioResource` 和 `Transcription`|id、mimeType 为字符串，durationMs 为整数。status 为 unavailable、pending、failed 时 text 为 null，ready 时为字符串|本地 local- 标识、blob: URL 均不是上传凭据。V1 返回持久期受控的资源 ID，V2 返回 taskId，V4 返回 confirmationId。不可混用|
|现 · 设备及任务|RecordingState 为 idle/requesting/recording/stopping/ready/error，PlaybackState 为 idle/starting/playing/paused/ended/error，GenerationState 仅声明 idle/generating/failed|录音、试听、TTS 是本机状态，不上传。提交锁 busy、模型回复、识别、连接、暂停、报告分别维护。服务端 generation 的 pending/running 映射为 generating，终态由适配层处理|
|现 · `InterviewAdapter`|mode、supportsSkip、supportsPause、supportsStreaming、supportsReport。当前 demo 仅支持跳题|现有 createSession 返回 ID，写命令返回 void，getMessages 返回数组，getReportStatus 返回字符串。真实适配层需提取分页和异步回执，增加取回复、事件订阅及销毁能力，不能丢掉 generationId|
|增 · 身份与一致性|guestId、sessionId、questionId、messageId、generationId、taskId、confirmationId、reportId 均为不透明字符串。version、seq、eventId 为非负整数|id 与路径 sessionId 指同一面试。消息序号、事件序号和版本号分别递增，彼此不能替代。服务端校验归属，ID 本身不授权|
|议 · 策略|访客凭据、过期时间、上传上限、原音留存、识别重试、报告就绪时间、评分尺度与权重、时限、追问上限、流式重放窗口|所有数字和时限只用于评审。正式知识源、题库版本和评分规则由岗位负责人共同核对|

核对源文件均相对 `frontend/src/`。可从 [类型](../frontend/src/types/interview.ts)、[适配器](../frontend/src/api/interview/adapter.ts)、[脚本回放](../frontend/src/api/interview/mock.ts)、[Pinia](../frontend/src/stores/interview.ts)、[录音](../frontend/src/composables/useVoiceCapture.ts)、[播报](../frontend/src/composables/useQuestionSpeech.ts)、[回答框](../frontend/src/components/interview/AnswerComposer.vue) 和 [工作台](../frontend/src/views/InterviewWorkspace.vue) 复查。

## 3. 通用调用规则

- 公共路径以 `/api/v1` 开头，与 [现有请求工具](../frontend/src/api/client.ts) 对齐。调用 request 时只传前缀后的相对片段。工具已有同源凭据、JSON 响应检查、默认 15 秒超时和 X-Request-Id 读取；调用方仍需序列化请求及设置 JSON 请求头。Vite 当前没有 API 代理，联调前由双方确认同源入口。禁止前端持有服务密钥。
- 以下每个 JSON 示例块依次包含 request、success 和 error 三个**示例栏**，不是要求线上再包一层。path/query/headers 表示 URL 和头部参数，body 才是 JSON 实体。GET 不发送 body。success.http 和 error.http 表示 HTTP 状态，线上正文为各自的 body，V1、E1 另有传输说明。示例默认 UTF-8，所有时间戳、时长均为毫秒，SSE 的 id 行用十进制字符串。
- 建议 G1 签发不透明会话 Cookie，正式环境 HttpOnly、Secure、SameSite=Lax，同源写操作校验来源和防跨站请求凭据。局域网演示需单独确认受信任 HTTPS 入口。访客只能查看本人会话、音频、消息、事件和报告，越权与不存在统一 404。非公开结果禁止共享缓存。内部接口采用服务身份，服务端重新核对会话、岗位及版本。
- 所有公共 POST 带 `Idempotency-Key`，同一个操作超时重试沿用同一键及内容。按访客、路径、键及请求摘要去重，先查询回执再校验版本，同键不同内容 409 IDEMPOTENCY_CONFLICT。I2 用 generationId 幂等。用 sessionId + questionId + turn + expectedVersion 保护回答和跳题，暂停、恢复、结束使用 expectedVersion。服务端事务中只接受一个竞争写。409 时保稿，重新读取 S2、C3 后让用户核对。
- 建议状态为 awaiting_answer → generating → awaiting_answer 或 ready_to_end，awaiting_answer 可经 paused 恢复。生成失败进入 generation_failed。S5 可从上述任一未结束状态结束，阻止迟到生成和转写推进会话。结束不等于报告就绪。暂停仅冻结面试有效计时，网络中断不自动暂停。未支持的动作按 capabilities 隐藏，服务端仍需拒绝。无当前问题时 currentQuestionId 为 null，current 可等于 steps.length。
- 标准错误字段为 code、message、requestId、retryable，按需带 currentVersion 或 retryAfterMs。区分 400 参数错误、401 访客失效、404 不可访问、409 状态冲突、410 游标或资源过期、413 过大、415 格式不支持、422 内容不合规、429 限流、503 暂不可用和 504 超时。现有 ApiError 尚不保存 retryable 等扩展字段。超时不证明写入失败，先恢复状态再按原键重试。失败不能静默切到 Mock。
- 示例分支以 s1 的第一个问题 q1 为起点。C1 文字和语音是二选一，C2、S3–S4、重试、异常各为独立备选分支。S5、报告示例描述同一场次后续可能的终态。字符串 ID 为阅读缩写。除显式可选项外示例中的输入均必填。数字范围、枚举和授权约束以接口卡及通用规则合读。


## 4. 访客与会话

### G1 · 建立或复用访客

**POST** `/api/v1/guests`

- 参数与约束　reuse 为布尔值，建议传 true。仅复用当前浏览器有效凭据，成功由响应头 Set-Cookie 发放或续签，不把凭据写进 JSON。
- 字段归属　增 guestId、expiresAt、reuse。议 Cookie 生命周期与校内演示环境。
- 调用场景　正式模式首次进入准备页时调用。演示模式不调用。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {"body":{"reuse":true},"headers":{"Idempotency-Key":"op-g1"}},
  "success": {"http":200,"body":{"guestId":"u1","expiresAt":1797202800000}},
  "error": {
    "http": 429,
    "body": {
      "code": "GUEST_RATE_LIMITED",
      "message": "创建过于频繁",
      "requestId": "req-g1",
      "retryable": true,
      "retryAfterMs": 5000
    }
  }
}
```

### S1 · 创建面试

**POST** `/api/v1/interviews`

- 参数与约束　jobId 取 java-backend 或 web-frontend。岗位清单目前由前端维护，服务端另行校验。建议首题从正式题库同步选取并记录。
- 字段归属　现 jobId、id、startedAt。增 version、status、currentQuestionId。议首题是否同步。
- 调用场景　准备页确认启动真实场次后调用，取 id 进入 /interviews/:sessionId。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {"body":{"jobId":"java-backend"},"headers":{"Idempotency-Key":"op-s1"}},
  "success": {
    "http": 201,
    "body": {
      "id": "s1",
      "jobId": "java-backend",
      "status": "awaiting_answer",
      "version": 1,
      "currentQuestionId": "q1",
      "startedAt": 1797116400000
    }
  },
  "error": {
    "http": 422,
    "body": {"code":"UNKNOWN_JOB","message":"不支持该岗位","requestId":"req-s1","retryable":false}
  }
}
```

### S2 · 获取权威会话快照

**GET** `/api/v1/interviews/{sessionId}`

- 参数与约束　sessionId 为路径参数。正在生成时 generationId 指向活动任务。没有任务时为 null。
- 字段归属　现 InterviewSnapshot、五项已有能力。增 lastSeq、lastEventId、currentQuestionId、version、status、generationId、serverTime、elapsedMs。议 supportsAsr 和计时规则。
- 调用场景　进入、刷新、断线、写冲突后获取。先记水位，再取 C3，合并重复消息和事件。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {"path":{"sessionId":"s1"}},
  "success": {
    "http": 200,
    "body": {
      "id": "s1",
      "jobId": "java-backend",
      "startedAt": 1797116400000,
      "steps": [
        {"stage":"技术基础"},
        {"stage":"项目深挖"},
        {"stage":"场景分析"},
        {"stage":"技术应用"},
        {"stage":"行为沟通"}
      ],
      "current": 0,
      "dimensions": ["技术正确性","知识掌握深度"],
      "turn": 0,
      "answered": 0,
      "skipped": 0,
      "version": 1,
      "status": "awaiting_answer",
      "currentQuestionId": "q1",
      "generationId": null,
      "elapsedMs": 0,
      "serverTime": 1797116400000,
      "lastEventId": 1,
      "lastSeq": 1,
      "capabilities": {
        "mode": "live",
        "supportsSkip": true,
        "supportsPause": true,
        "supportsStreaming": true,
        "supportsReport": true,
        "supportsAsr": true
      }
    }
  },
  "error": {
    "http": 404,
    "body": {
      "code": "SESSION_NOT_FOUND",
      "message": "会话不存在或不可访问",
      "requestId": "req-s2",
      "retryable": false
    }
  }
}
```

### S3 · 暂停

**POST** `/api/v1/interviews/{sessionId}/pause`

- 参数与约束　expectedVersion 为 S2 的最近版本。仅 supportsPause 且处于待答时允许。停止本机录音并保留草稿。
- 字段归属　现 id。增 expectedVersion、version、status、elapsedMs。议暂停次数及可用阶段。
- 调用场景　未来暂停入口。当前演示无此能力。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {"expectedVersion":1},
    "headers": {"Idempotency-Key":"op-s3"}
  },
  "success": {"http":200,"body":{"id":"s1","status":"paused","version":2,"elapsedMs":10000}},
  "error": {
    "http": 409,
    "body": {"code":"CANNOT_PAUSE","message":"当前阶段不能暂停","requestId":"req-s3","retryable":false}
  }
}
```

### S4 · 恢复

**POST** `/api/v1/interviews/{sessionId}/resume`

- 参数与约束　expectedVersion 为暂停版本。仅 paused 可恢复，保留题号和轮次。
- 字段归属　现 id。增版本与状态。议暂停时长上限。
- 调用场景　用户主动恢复后重建计时基准，重新获取 S2。刷新或网络恢复不隐式调用。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {"expectedVersion":2},
    "headers": {"Idempotency-Key":"op-s4"}
  },
  "success": {
    "http": 200,
    "body": {
      "id": "s1",
      "status": "awaiting_answer",
      "version": 3,
      "currentQuestionId": "q1",
      "elapsedMs": 10000,
      "serverTime": 1797116430000
    }
  },
  "error": {
    "http": 409,
    "body": {"code":"NOT_PAUSED","message":"当前面试未暂停","requestId":"req-s4","retryable":false}
  }
}
```

### S5 · 结束并请求报告

**POST** `/api/v1/interviews/{sessionId}/end`

- 参数与约束　reason 取 user 或 completed。版本必填。结束只统计已接受回答，草稿不自动提交。已结束时返回原结束结果，不重复建报告。
- 字段归属　现 id、endedAt、answered、skipped。增 expectedVersion、version、reason、reportStatus。议空场报告策略。
- 调用场景　确认弹窗提交。成功即停止采集和计时，按 R1 查询，不直接展示分数。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {"expectedVersion":3,"reason":"user"},
    "headers": {"Idempotency-Key":"op-s5"}
  },
  "success": {
    "http": 200,
    "body": {
      "id": "s1",
      "status": "ended",
      "endedAt": 1797116430000,
      "version": 4,
      "answered": 1,
      "skipped": 0,
      "reportStatus": "pending"
    }
  },
  "error": {
    "http": 409,
    "body": {
      "code": "STALE_TURN",
      "message": "问题或版本已改变，请刷新会话",
      "requestId": "req-s5",
      "retryable": false,
      "currentVersion": 2
    }
  }
}
```

建议无已答题时 reportStatus 为 insufficient_data，显示“证据不足”。生成任务与结束竞争时只允许先提交的版本生效，终态拒绝迟到的提问。


## 5. 文字回答、历史与回复

### C1 · 提交本轮回答

**POST** `/api/v1/interviews/{sessionId}/answers`

- 参数与约束　路径 sessionId。文字要求 originalText、finalText 为非空字符串，最终文字去空白后建议 1–5000 字。voice 要求有效确认凭据及完全一致的 finalText。服务端从凭据绑定音频和识别原文，不信任客户端转写。
- 字段归属　现 turn、modality、originalText、finalText。增 questionId、expectedVersion、messageId、generationId。议语音引用 confirmationId 或合并确认。
- 调用场景　工作台两种输入最终均调用一次。202 表示已持久化回答，推理仍待完成。禁止因此重复提交。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {
      "questionId": "q1",
      "turn": 0,
      "expectedVersion": 1,
      "modality": "text",
      "originalText": "不能，键可以映射到 null。可用 containsKey 判断。",
      "finalText": "不能，键可以映射到 null。可用 containsKey 判断。"
    },
    "headers": {"Idempotency-Key":"op-c1"}
  },
  "success": {
    "http": 202,
    "body": {
      "messageId": "m2",
      "seq": 2,
      "version": 2,
      "turn": 1,
      "status": "generating",
      "generationId": "g1"
    }
  },
  "error": {
    "http": 409,
    "body": {
      "code": "STALE_TURN",
      "message": "问题或版本已改变，请刷新会话",
      "requestId": "req-c1",
      "retryable": false,
      "currentVersion": 2
    }
  }
}
```

语音分支请求示例，响应与错误结构同上。凭据过期返回 410 CONFIRMATION_EXPIRED，文字与已确认版本不符返回 409 CONFIRMATION_MISMATCH。请重新核对，不自动转成文字提交。

```json
{
  "path": {"sessionId":"s1"},
  "headers": {"Idempotency-Key":"op-c1-voice"},
  "body": {
    "questionId": "q1",
    "turn": 0,
    "expectedVersion": 1,
    "modality": "voice",
    "confirmationId": "cf1",
    "finalText": "不能，键可以映射到 null。可用 containsKey 判断。"
  }
}
```

建议同一事务保存候选人消息、轮次变更、操作回执和待执行任务。正式模式收到回执后清除对应草稿，用 messageId 对齐乐观消息。刷新失败单独提示“已接收，同步中”，避免当前 act 将写操作与刷新异常视作同一次失败。

### C2 · 跳过当前问题

**POST** `/api/v1/interviews/{sessionId}/skip`

- 参数与约束　参数与作答共用锁。主问题跳过后不再追问，跳过追问保留主答。服务端校验 supportsSkip。
- 字段归属　现 turn、skipped。增 questionId、expectedVersion、generationId。议跳过对计分的影响。
- 调用场景　草稿和录音丢弃确认后调用。和 C1 属于互斥分支。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {"questionId":"q1","turn":0,"expectedVersion":1},
    "headers": {"Idempotency-Key":"op-c2"}
  },
  "success": {
    "http": 202,
    "body": {"turn":1,"skipped":1,"version":2,"status":"generating","generationId":"g-skip"}
  },
  "error": {
    "http": 409,
    "body": {
      "code": "SKIP_NOT_ALLOWED",
      "message": "当前不能跳过此题",
      "requestId": "req-c2",
      "retryable": false
    }
  }
}
```

### C3 · 获取多轮对话记录

**GET** `/api/v1/interviews/{sessionId}/messages`

- 参数与约束　afterSeq 为已获取的最后序号，默认 0。throughSeq 为可选快照上界。limit 建议 1–100，默认 30。按 seq 升序，下一页使用 nextAfterSeq。
- 字段归属　现 InterviewMessage 角色、文字、时间和下标。增 seq、messageId、questionId、parentQuestionId、items、nextAfterSeq、hasMore。议历史可见时长。
- 调用场景　首次进入、刷新、断流后补齐可见消息。已知消息按 messageId 合并。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {"path":{"sessionId":"s1"},"query":{"afterSeq":0,"throughSeq":3,"limit":30}},
  "success": {
    "http": 200,
    "body": {
      "items": [
        {
          "messageId": "m1",
          "seq": 1,
          "role": "interviewer",
          "text": "HashMap.get 返回 null 能否断言键不存在？",
          "at": 1797116400000,
          "question": 0,
          "questionId": "q1",
          "followUp": false
        },
        {
          "messageId": "m2",
          "seq": 2,
          "role": "candidate",
          "text": "不能，键可以映射到 null。可用 containsKey 判断。",
          "at": 1797116415000,
          "question": 0,
          "questionId": "q1"
        },
        {
          "messageId": "m3",
          "seq": 3,
          "role": "interviewer",
          "text": "换成 ConcurrentHashMap 时，对 null 的限制有什么变化？",
          "at": 1797116417000,
          "question": 0,
          "questionId": "q1f",
          "parentQuestionId": "q1",
          "followUp": true
        }
      ],
      "nextAfterSeq": 3,
      "hasMore": false
    }
  },
  "error": {
    "http": 400,
    "body": {"code":"INVALID_CURSOR","message":"消息游标无效","requestId":"req-c3","retryable":false}
  }
}
```

### C4 · 获取单轮 AI 回复

**GET** `/api/v1/interviews/{sessionId}/generations/{generationId}`

- 参数与约束　generationId 来自 C1、C2、C5 或 S2。状态为 pending、running、completed、failed、cancelled。completed 时 decision 为 follow_up、next_question 或 ready_to_end，最后一种无 message。
- 字段归属　现 message 的显示字段。增任务 ID、status、version、decision、message、error。议首字和整轮超时。
- 调用场景　流未启用、断线或等待超时时查询任务。完成后拉 S2 同步主问题及追问状态。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {"path":{"sessionId":"s1","generationId":"g1"}},
  "success": {
    "http": 200,
    "body": {
      "generationId": "g1",
      "status": "completed",
      "version": 3,
      "decision": "follow_up",
      "message": {
        "messageId": "m3",
        "seq": 3,
        "role": "interviewer",
        "text": "换成 ConcurrentHashMap 时，对 null 的限制有什么变化？",
        "at": 1797116417000,
        "question": 0,
        "questionId": "q1f",
        "parentQuestionId": "q1",
        "followUp": true
      }
    }
  },
  "error": {
    "http": 404,
    "body": {
      "code": "GENERATION_NOT_FOUND",
      "message": "回复任务不存在或不可访问",
      "requestId": "req-c4",
      "retryable": false
    }
  }
}
```

任务执行失败仍可返回 HTTP 200。仅此任务进入失败态，已接受的 m2 保留。

```json
{
  "generationId": "g1",
  "version": 3,
  "status": "failed",
  "error": {"code":"MODEL_TIMEOUT","message":"本轮生成超时","requestId":"req-g1","retryable":true}
}
```

### C5 · 重试失败的回复任务

**POST** `/api/v1/interviews/{sessionId}/generations/{generationId}/retry`

- 参数与约束　仅对可重试的失败任务开放，校验原回答仍为当前场次最后一次已接受的输入。不得再写 m2 或加 turn。
- 字段归属　增 generationId、expectedVersion、retryOf、version。议最大重试次数。
- 调用场景　生成失败后用户选择重试。服务端拒绝已结束或被替代的任务。
- 实现负责人　后端负责事务、队列与模型调用，队长负责前端适配及 Agent 决策。

```json
{
  "request": {
    "path": {"sessionId":"s1","generationId":"g1"},
    "body": {"expectedVersion":3},
    "headers": {"Idempotency-Key":"op-c5"}
  },
  "success": {
    "http": 202,
    "body": {"generationId":"g2","retryOf":"g1","version":4,"status":"pending"}
  },
  "error": {
    "http": 409,
    "body": {
      "code": "GENERATION_SUPERSEDED",
      "message": "当前问题已经变化",
      "requestId": "req-c5",
      "retryable": false
    }
  }
}
```

## 6. 音频与语音识别

**介质策略待确认。** 本轮 Chrome 实际产生 `audio/webm;codecs=opus`。探测接受 `audio/mp4`，未用其实际编码，Ogg/Opus 探测为 false。建议优先支持 WebM/Opus，兼容 MP4/AAC，评审是否接受 Ogg/Opus 及 WAV/PCM。前端按 [MediaRecorder 格式探测](https://developer.mozilla.org/en-US/docs/Web/API/MediaRecorder/isTypeSupported_static) 选择，取实际 Blob.type，不能用改扩展名代替转码。无法确定时以实际容器及解码结果为准。服务端检查体积、音轨数、时长、封装与编码组合，必要时转成识别引擎接受的单声道 PCM。16 kHz 仅为候选配置。限制建议 180 秒、10 MiB，须在前端提示和后端同时执行，当前本地录音没有这两个限制。

当前 `useVoiceCapture(transcribe?)` 仅能将 Blob 和 AbortSignal 交给可选回调，回调仅返回字符串。工作台未传入回调。**接入前需新增明确的上传同意步骤**，保留可取消的临时 Blob 或在录音前取得许可。扩展回调返回资源、任务与文本映射。切换文字、重录、离开、换题、结束时终止旧请求及轮询，按 sessionId、questionId、任务号和本地录音序号忽略迟到结果。取消客户端请求不代表服务器已清除文件。建议未绑定临时音频短期失效，确认后按约定删除原音并保留必要关联信息。留存周期、撤回方式以及错误日志脱敏需团队确认。

### V1 · 上传音频

**POST** `/api/v1/interviews/{sessionId}/audio`

- 参数与约束　multipart/form-data。file 为二进制文件，metadata 为 UTF-8 JSON 字段。示例 multipart.file 仅展示文件描述，线上发送实际 Blob，不传 base64、本地路径或 blob: 地址。
- 字段归属　现 mimeType、durationMs、turn。增 file、questionId、expectedVersion、服务端 id、expiresAt。议限制与留存。
- 调用场景　取得同意后上传本题录音。以服务端返回的 id 替换 local- 标识。
- 实现负责人　后端负责音频处理、识别服务与授权，队长负责采集、任务跟踪和确认界面。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "multipart": {
      "file": {"filename":"answer.webm","contentType":"audio/webm;codecs=opus","bytes":21548},
      "metadata": {
        "questionId": "q1",
        "turn": 0,
        "expectedVersion": 1,
        "mimeType": "audio/webm;codecs=opus",
        "durationMs": 1400
      }
    },
    "headers": {"Idempotency-Key":"op-v1"}
  },
  "success": {
    "http": 201,
    "body": {
      "id": "au1",
      "mimeType": "audio/webm;codecs=opus",
      "durationMs": 1400,
      "expiresAt": 1797117300000
    }
  },
  "error": {
    "http": 415,
    "body": {
      "code": "UNSUPPORTED_AUDIO",
      "message": "无法解码此音频，请重录或改用文字",
      "requestId": "req-v1",
      "retryable": false
    }
  }
}
```

浏览器使用 FormData 自动生成 [multipart 边界](https://developer.mozilla.org/en-US/docs/Web/API/XMLHttpRequest_API/Using_FormData_Objects)。建议按 [OWASP 上传指南](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html) 核验内容，不信任文件名、MIME 和客户端时长。413 AUDIO_TOO_LARGE 时提示缩短录音，禁止盲目重传。

### V2 · 启动识别任务

**POST** `/api/v1/interviews/{sessionId}/transcriptions`

- 参数与约束　audioId 取 V1 返回值并校验绑定的场次和问题。language 为可选语言标签。对已失败任务的主动重试使用新键并附 retryOf。
- 字段归属　现 pending 状态与 audio.id 语义。增 audioId、taskId、pollAfterMs。议 language、retryOf。
- 调用场景　上传成功后启动处理。原请求结果未知时使用原键重试，不并行启动两次。
- 实现负责人　后端负责音频处理、识别服务与授权，队长负责采集、任务跟踪和确认界面。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {"audioId":"au1","questionId":"q1","language":"zh-CN"},
    "headers": {"Idempotency-Key":"op-v2"}
  },
  "success": {
    "http": 202,
    "body": {"taskId":"as1","audioId":"au1","status":"pending","text":null,"pollAfterMs":1000}
  },
  "error": {
    "http": 410,
    "body": {
      "code": "AUDIO_EXPIRED",
      "message": "录音已失效，请重新录制",
      "requestId": "req-v2",
      "retryable": false
    }
  }
}
```

### V3 · 获取识别结果与失败原因

**GET** `/api/v1/interviews/{sessionId}/transcriptions/{taskId}`

- 参数与约束　taskId 为路径参数。pending 时 text 为 null，遵循 pollAfterMs。ready 返回非空原文，failed 返回错误。unavailable 是客户端未接入状态，不视为成功。
- 字段归属　现 status 和 text。增 taskId、audioId、revision、error。议识别超时、失败重试上限。
- 调用场景　转写完成后放入可编辑草稿。若用户已修改文字，先确认再覆盖。
- 实现负责人　后端负责音频处理、识别服务与授权，队长负责采集、任务跟踪和确认界面。

```json
{
  "request": {"path":{"sessionId":"s1","taskId":"as1"}},
  "success": {
    "http": 200,
    "body": {"taskId":"as1","audioId":"au1","status":"ready","text":"不能，键可以映射到空。","revision":1}
  },
  "error": {
    "http": 404,
    "body": {
      "code": "TASK_NOT_FOUND",
      "message": "转写任务不存在或不可访问",
      "requestId": "req-v3",
      "retryable": false
    }
  }
}
```

业务失败样例（HTTP 200）。可重试服务错误返回 retryable=true，重新调用 V2 并附原任务号。无声、编码不支持等应重新录制或手填为 text，保留用户草稿，不生成默认文本。

```json
{
  "taskId": "as1",
  "audioId": "au1",
  "status": "failed",
  "text": null,
  "error": {
    "code": "NO_SPEECH",
    "message": "未识别到语音，请重录或使用文字",
    "requestId": "req-as1",
    "retryable": false
  }
}
```

### V4 · 确认经编辑的转写结果

**POST** `/api/v1/interviews/{sessionId}/transcriptions/{taskId}/confirmations`

- 参数与约束　携带识别版本、当前题与最终文字。仅 ready 允许确认，确认回执绑定访客、场次、问题、音频和文本。与 C1 可由同一次用户点击顺序触发。
- 字段归属　现 finalText。增 revision、confirmationId、questionId、expectedVersion。议是否与 C1 原子合并。
- 调用场景　核对后确认。V4 不触发 Agent、不增加 turn 或面试 version；C1 才推进。再次编辑须更新确认，作废旧回执。
- 实现负责人　后端负责音频处理、识别服务与授权，队长负责采集、任务跟踪和确认界面。

```json
{
  "request": {
    "path": {"sessionId":"s1","taskId":"as1"},
    "body": {
      "questionId": "q1",
      "turn": 0,
      "expectedVersion": 1,
      "revision": 1,
      "finalText": "不能，键可以映射到 null。可用 containsKey 判断。"
    },
    "headers": {"Idempotency-Key":"op-v4"}
  },
  "success": {
    "http": 201,
    "body": {
      "confirmationId": "cf1",
      "audioId": "au1",
      "taskId": "as1",
      "revision": 1,
      "finalText": "不能，键可以映射到 null。可用 containsKey 判断。"
    }
  },
  "error": {
    "http": 409,
    "body": {
      "code": "TRANSCRIPT_CHANGED",
      "message": "识别结果已变化，请重新确认",
      "requestId": "req-v4",
      "retryable": false
    }
  }
}
```


## 7. SSE 与任务恢复

### E1 · 订阅面试事件

**GET** `/api/v1/interviews/{sessionId}/events`

- 参数与约束　afterEventId 为首次订阅的排他水位。浏览器原生重连请求优先使用 Last-Event-ID。GET 不带 body，按访客 Cookie 授权，Accept 为 text/event-stream。
- 字段归属　现 supportsStreaming、消息展示字段。增 eventId、generationId、chunkIndex、version。议心跳、窗口及鉴权。
- 调用场景　真实模式打开会话后订阅一个流。离开、换场、终态时关闭。未启用或恢复失败时改用 S2、C3、C4、R1 查询。
- 实现负责人　后端负责推送、重放及代理配置，队长负责监听、排重与 UI。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "query": {"afterEventId":1},
    "headers": {"Accept":"text/event-stream"}
  },
  "success": {
    "http": 200,
    "body": {
      "sessionId": "s1",
      "eventId": 5,
      "version": 3,
      "generationId": "g1",
      "decision": "follow_up",
      "message": {
        "messageId": "m3",
        "seq": 3,
        "role": "interviewer",
        "text": "换成 ConcurrentHashMap 时，对 null 的限制有什么变化？",
        "at": 1797116417000,
        "question": 0,
        "questionId": "q1f",
        "parentQuestionId": "q1",
        "followUp": true
      }
    }
  },
  "error": {
    "http": 410,
    "body": {
      "code": "EVENT_CURSOR_EXPIRED",
      "message": "历史事件已过期，请重新同步",
      "requestId": "req-e1",
      "retryable": false
    }
  }
}
```

上例 success.body 仅表示一条 reply.completed 的 data。成功响应实际为 `text/event-stream`，每条事件以空行终止；错误样例用于建流前。客户端不能将事件流交给默认 JSON 请求工具。使用原生 EventSource 时，连接失败回调通常拿不到错误正文，须通过 S2 确认凭据与最新水位。

|事件名称|data 除 sessionId、eventId、version 外的必需字段|消费规则|
|---|---|---|
|session.updated|status、turn、elapsedMs|版本落后则忽略。暂停或结束由快照校准|
|answer.accepted|messageId、seq、generationId|合并已确认回答，不能重复追加|
|reply.started|generationId|显示等待状态|
|reply.delta|generationId、chunkIndex、delta|chunkIndex 从 0 起，按序展示临时文字，不把片段写成独立历史|
|reply.completed|generationId、decision、message 或 null|本轮唯一成功终态。以完整消息覆盖片段，ready_to_end 时无新题|
|reply.failed|generationId、code、message、retryable、requestId|本轮失败终态。保留已答，按 C4 核实后再考虑 C5|
|asr.updated|taskId、status|只通知，取 V3 核对，未确认不自动提交|
|session.ended|endedAt、reportStatus|停止录音与生成界面，关流，转 R1 轮询|

下例为同一条成功分支，错误分支另列。消息与事件使用不同的序号空间。

```text
id: 2
event: answer.accepted
data: {"sessionId":"s1","eventId":2,"version":2,"generationId":"g1","messageId":"m2","seq":2}

id: 3
event: reply.started
data: {"sessionId":"s1","eventId":3,"version":2,"generationId":"g1"}

id: 4
event: reply.delta
data: {"sessionId":"s1","eventId":4,"version":2,"generationId":"g1","chunkIndex":0,"delta":"换成 ConcurrentHashMap"}

id: 5
event: reply.completed
data: {"sessionId":"s1","eventId":5,"version":3,"generationId":"g1","decision":"follow_up","message":{"messageId":"m3","seq":3,"role":"interviewer","text":"换成 ConcurrentHashMap 时，对 null 的限制有什么变化？","at":1797116417000,"question":0,"questionId":"q1f","parentQuestionId":"q1","followUp":true}}

```

已建流后的业务错误分支（与上例完成事件互斥）：

```text
id: 5
event: reply.failed
data: {"sessionId":"s1","eventId":5,"version":3,"generationId":"g1","code":"MODEL_TIMEOUT","message":"回复超时","retryable":true,"requestId":"req-g1"}

```

1. 建议每 15 秒发送注释心跳，禁用代理缓冲。续传语义参照 [WHATWG 事件流与 Last-Event-ID](https://html.spec.whatwg.org/multipage/server-sent-events.html#the-last-event-id-header)。按 sessionId + eventId 去重，同版本允许多个事件，不能仅以版本排重。
2. 缺号、过期、关闭后重开或连接长期失败时，关闭旧流，读 S2，使用 lastSeq 固定 C3 的上界并翻页，丢弃未完片段，按 generationId 查 C4，再以 lastEventId 重建连接。接口已接受而事件先到时也按消息 ID 合并。
3. 建议短请求超时 15 秒、上传和 ASR 等待各 60 秒、模型单轮预算 45 秒。先按 1、2、4 秒退避再限速轮询，达到预算提示用户主动查询。超时触发查状态，禁止静默重发回答。报告、识别任务有独立生命周期。所有阈值均待实测。
4. 若生成中执行结束，以服务端版本和终态为准。旧 generationId 的后到片段无权修改新题。SSE 是通知通道，不能代替写请求的授权和事务。

## 8. Agent 与 RAG 内部协作

以下请求均不从 Vue 发出。后端读取可信历史并组装输入，Agent 输出结构化决策，后端校验与提交一次，随后公开 C4/E1 的安全字段。内部检索来源、参考答案、评分细则和模型私有上下文不进入面试对话响应。

### I1 · 读取当前轮上下文

**GET** `/internal/v1/interviews/{sessionId}/context`

- 参数与约束　version 为已接受回答后的版本，throughSeq 为最后已提交消息。仅传所需历史与摘要，不能混入另一访客或后到轮次。
- 字段归属　现 jobId、turn、公开消息字段。增版本、摘要、追问计数、剩余预算、题库及量表版本。议历史截取上限。
- 调用场景　C1、C2 接受后由任务执行方读取，浏览器只读 C3。
- 实现负责人　后端负责会话读取与授权，队长定义上下文需求。

```json
{
  "request": {"path":{"sessionId":"s1"},"query":{"version":2,"throughSeq":2}},
  "success": {
    "http": 200,
    "body": {
      "sessionId": "s1",
      "version": 2,
      "jobId": "java-backend",
      "currentQuestionId": "q1",
      "turn": 1,
      "history": [
        {
          "messageId": "m1",
          "seq": 1,
          "role": "interviewer",
          "text": "HashMap.get 返回 null 能否断言键不存在？",
          "at": 1797116400000,
          "question": 0,
          "questionId": "q1",
          "followUp": false
        },
        {
          "messageId": "m2",
          "seq": 2,
          "role": "candidate",
          "text": "不能，键可以映射到 null。可用 containsKey 判断。",
          "at": 1797116415000,
          "question": 0,
          "questionId": "q1"
        }
      ],
      "summary": "",
      "mainIndex": 0,
      "followUpsUsed": 0,
      "remainingMs": 420000,
      "questionBankVersion": "demo-bank-example",
      "rubricVersion": "example-java-1"
    }
  },
  "error": {
    "http": 409,
    "body": {
      "code": "CONTEXT_STALE",
      "message": "会话已更新，放弃旧任务",
      "requestId": "req-i1",
      "retryable": false
    }
  }
}
```

### I2 · 接收已确认回答并决策

**POST** `/internal/v1/interviews/{sessionId}/decisions`

- 参数与约束　action 为 answer 或 skip。answer 引用已落库的候选消息并传已确认文本，skip 不传 answer。contextRef 按 I1 读取。后端校验 jobId、version 和任务归属，拒绝重复决策。
- 字段归属　现 jobId、turn、modality、finalText。增 action、generationId、contextRef、decision、triggerKeywords、nextQuestion、evidenceIds。议追问预算和降级。
- 调用场景　C1 或 C2 触发，I2 可调用 I3。前端仅接收归一化后的新题，不能替模型选择下一题。
- 实现负责人　队长负责 Agent 流程、Prompt、追问及评分逻辑，后端负责运行封装、模型调用、并发与消息落库。

```json
{
  "request": {
    "path": {"sessionId":"s1"},
    "body": {
      "generationId": "g1",
      "jobId": "java-backend",
      "turn": 1,
      "action": "answer",
      "contextRef": {"version":2,"throughSeq":2},
      "answer": {
        "messageId": "m2",
        "questionId": "q1",
        "modality": "text",
        "finalText": "不能，键可以映射到 null。可用 containsKey 判断。"
      },
      "maxFollowUps": 1
    }
  },
  "success": {
    "http": 200,
    "body": {
      "generationId": "g1",
      "expectedVersion": 2,
      "decision": "follow_up",
      "triggerKeywords": ["null","containsKey"],
      "nextQuestion": {
        "questionId": "q1f",
        "parentQuestionId": "q1",
        "mainIndex": 0,
        "text": "换成 ConcurrentHashMap 时，对 null 的限制有什么变化？",
        "dimensions": ["技术正确性","知识掌握深度"]
      },
      "evidenceIds": ["k1"],
      "retrieval": "ok"
    }
  },
  "error": {
    "http": 504,
    "body": {"code":"MODEL_TIMEOUT","message":"决策超时","requestId":"req-i2","retryable":true}
  }
}
```

建议候选规则：主问题回答中有可追问关键词、剩余时间充足、未达上限才追问。跳过、预算耗尽或已追问时选择下一主问题。没有下一题返回 ready_to_end。模型只提议，Agent 按岗位、预算和题目范围校验，落库前再校验版本。正常换题与末题决策样例分别为：

```json
{
  "generationId": "g-next",
  "expectedVersion": 4,
  "decision": "next_question",
  "triggerKeywords": [],
  "nextQuestion": {
    "questionId": "q2",
    "parentQuestionId": null,
    "mainIndex": 1,
    "text": "请说明你负责的一个后端接口。",
    "dimensions": ["岗位匹配度","沟通表达能力"]
  },
  "evidenceIds": [],
  "retrieval": "degraded"
}
```

```json
{
  "generationId": "g-end",
  "expectedVersion": 16,
  "decision": "ready_to_end",
  "triggerKeywords": [],
  "nextQuestion": null,
  "evidenceIds": [],
  "retrieval": "not_requested"
}
```

### I3 · 按岗位检索知识与证据

**POST** `/internal/v1/knowledge/search`

- 参数与约束　传入服务端校验的岗位、问题、知识版本与脱敏关键词。topK 建议 1–5。限制在对应岗位和已授权资料中检索。
- 字段归属　现 jobId。增 query、topK、knowledgeVersion、items、evidenceId、source、locator、score。议阈值、来源字段与授权。
- 调用场景　I2 和评估器按需检索。Vue 不传向量、密钥或整段录音。
- 实现负责人　后端负责文档处理、索引、检索和来源追溯，队长负责使用证据与降级策略。

```json
{
  "request": {
    "body": {
      "sessionId": "s1",
      "jobId": "java-backend",
      "questionId": "q1",
      "query": "HashMap null containsKey",
      "topK": 3,
      "knowledgeVersion": "kb-example-1"
    }
  },
  "success": {
    "http": 200,
    "body": {
      "knowledgeVersion": "kb-example-1",
      "items": [
        {
          "evidenceId": "k1",
          "excerpt": "示例片段：区分键不存在与值为空。",
          "source": {
            "documentId": "doc1",
            "title": "示例教材·集合",
            "locator": "第 2 节，片段 4",
            "revision": "v1"
          },
          "score": 0.83
        }
      ]
    }
  },
  "error": {
    "http": 503,
    "body": {
      "code": "RETRIEVAL_UNAVAILABLE",
      "message": "知识检索暂不可用",
      "requestId": "req-i3",
      "retryable": true
    }
  }
}
```

score 只用于检索排序，不能作面试分数。无匹配返回 200 和空数组。超时、低相关或无结果时标明 degraded，允许使用已审核题库继续基础提问；不伪造来源或答案，缺少事实支撑的评估标记证据不足。若连可用题目都没有，明确失败。


## 9. 五维评估与报告

S5 结束后，由服务端依据冻结的会话版本、题库和量表调度评估，避免面试官边问边显示内部评分。评分以用户最终确认文本为准。未取得或未授权使用原音时，不推断音色、音量、口音、情绪等特征。报告返回可追溯的简明理由，不提供模型内部推理。

### R1 · 查询报告状态

**GET** `/api/v1/interviews/{sessionId}/report/status`

- 参数与约束　路径 sessionId。pending 返回建议等待时间，ready 返回 reportId。failed 返回 code、message、requestId、retryable。insufficient_data 不出虚假成绩。
- 字段归属　现 getReportStatus 的 unsupported、pending、ready、failed。增 reportId、retryAfterMs、insufficient_data。议空答策略。
- 调用场景　S5 后或重进已结束会话时轮询。unsupported 属于适配能力，不调用真实报告接口。
- 实现负责人　后端负责服务和持久化，队长负责 Vue 调用与状态映射。

```json
{
  "request": {"path":{"sessionId":"s1"}},
  "success": {"http":200,"body":{"sessionId":"s1","status":"ready","reportId":"r1"}},
  "error": {
    "http": 409,
    "body": {"code":"SESSION_ACTIVE","message":"面试尚未结束","requestId":"req-r1","retryable":false}
  }
}
```

等待中的响应示例：

```json
{"sessionId":"s1","status":"pending","retryAfterMs":3000}
```

### R2 · 获取最终结构化报告

**GET** `/api/v1/interviews/{sessionId}/reports/{reportId}`

- 参数与约束　路径 sessionId、reportId 必须绑定同一访客和已结束版本。五维各出现一次。分数建议 0–100，证据不足用 null 并填理由。下例为刻意构造的单题部分评分样例，仅用于字段讨论。
- 字段归属　现 jobId、公开考察维度名称。增报告及维度对象、证据、建议。议评分尺度、岗位量表、综合分和空值处理。
- 调用场景　仅在 R1 返回 ready 后获取。报告缺项显示证据不足，不把 null 展示成 0。当前没有真实报告页或报告 HTTP 调用。
- 实现负责人　队长定义五维评估、岗位差异与建议结构，后端负责模型调用、存储和访问控制，前端仅呈现。

```json
{
  "request": {"path":{"sessionId":"s1","reportId":"r1"}},
  "success": {
    "http": 200,
    "body": {
      "reportId": "r1",
      "sessionId": "s1",
      "jobId": "java-backend",
      "sessionVersion": 4,
      "rubricVersion": "example-java-1",
      "generatedAt": 1797116460000,
      "status": "ready",
      "scale": 100,
      "overallScore": null,
      "summary": "只回答了一道集合题，尚不足以判断整体岗位匹配度。",
      "dimensions": [
        {
          "key": "technicalCorrectness",
          "label": "技术正确性",
          "score": 85,
          "rationale": "正确区分缺失键和空值。",
          "messageIds": ["m2"],
          "evidenceIds": ["k1"]
        },
        {
          "key": "knowledgeDepth",
          "label": "知识掌握深度",
          "score": 60,
          "rationale": "指出判断方法，尚无并发集合边界的回答。",
          "messageIds": ["m2"],
          "evidenceIds": ["k1"]
        },
        {
          "key": "logicalRigor",
          "label": "逻辑严谨性",
          "score": 80,
          "rationale": "先说明反例，再给出验证方式。",
          "messageIds": ["m2"],
          "evidenceIds": []
        },
        {
          "key": "roleFit",
          "label": "岗位匹配度",
          "score": null,
          "rationale": "缺少项目和场景样本。",
          "messageIds": [],
          "evidenceIds": []
        },
        {
          "key": "communication",
          "label": "沟通表达能力",
          "score": 75,
          "rationale": "文字表述简洁，未评估语音表现。",
          "messageIds": ["m2"],
          "evidenceIds": []
        }
      ],
      "strengths": ["能举出反例并说明如何验证。"],
      "weaknesses": ["并发集合的边界条件尚未展示。"],
      "suggestions": [
        {
          "dimension": "knowledgeDepth",
          "action": "比较两类 Map 对空值的处理。",
          "acceptance": "分别给出可复现的最小例子，再说明预期行为。"
        }
      ]
    }
  },
  "error": {
    "http": 409,
    "body": {
      "code": "REPORT_NOT_READY",
      "message": "报告尚未就绪",
      "requestId": "req-r2",
      "retryable": true,
      "retryAfterMs": 3000
    }
  }
}
```

建议 Java 量表覆盖集合、并发、事务和服务可靠性，Web 量表覆盖事件循环、组件设计、渲染与交互。相同维度用不同岗位的评分要点，不硬编码权重。messageIds 回指 C3，evidenceIds 回指 I3 的受控来源，仅授权可见的摘要能展示。未回答追问不能自动判作技术错误。所有分数与建议均为协议示例，实际模型和量表需另行校准。

## 10. 分工、变更边界与联合验收

|模块|唯一主改方|共同评审点|
|---|---|---|
|Vue 页面、组件、Pinia、主题、录音与播放、前端请求及真实适配器|队长以前端身份负责|后端提供示例和错误码，不在同一轮直接改 Vue 文件|
|访客、授权、会话数据库、API 路由、幂等、SSE、部署与本机服务|后端负责人，FastAPI 为候选|由后端维护服务端模型及 OpenAPI。前端依据商定版本映射，不复用数据库对象|
|音频接收、格式转换、ASR 任务、文件清理、RAG、模型凭据及调用基础设施|后端负责人|与队长确认上传时机、格式、证据和重试预算|
|Agent 编排、Prompt、关键词追问、结束条件、五维评分和报告业务逻辑|队长以 Agent 负责人身份负责|建议后端进程内独立模块。后端维护调用封装，双方先确认运行位置、输入输出和模块路径|
|题目、答案、评分要点及来源|成员 A|与 Agent 负责人核对岗位量表，后端协助导入|
|验收用例、过程记录和复测证据|成员 B|各模块负责人提供脱敏样例和变更记录|

**建议评审顺序**

1. 先确定身份与会话。确认同源 Cookie 还是令牌、过期与跨设备隔离、/api/v1 前缀、版本号和可用动作。未批准前沿用演示入口。
2. 选择语音确认方式。方案一按 V4 再 C1，便于审计和失败重试。方案二将 V4 合入 C1，减少一次请求，但须在事务中校验原文版本与确认文本。二选一，不允许同一动作推进两轮。
3. 确认回复方式。建议先用 C4 保证可恢复，再启用 E1。明确流重放时间、消息排序、暂停是否在首版开放及服务端计时规则。
4. 商定 I1–I3 是进程内函数还是私有 HTTP，并确定知识版本、评分尺度、空场和缺失证据规则。当前无任何模型、ASR、数据库或向量库选型承诺。
5. 后端出带版本的接口定义和测试响应，前端逐项对照，在本文登记差异、批准人和日期。合同冻结前不替换现有适配器，不把协议示例当作生产数据。

**双方签字前建议执行的合同测试（未执行）**

|用例|预期结果|
|---|---|
|两个访客互换 sessionId、audioId、taskId、reportId 与流地址|拒绝访问，不泄露另一人的存在、内容或事件|
|同一条 C1 重放两次，随后用同版本并发 C2|相同回执，一条回答，一个生成任务；落败写入为 409|
|回答已接受但页面超时，恢复时收到重复片段|经 S2、C3、C4 收敛为一条完整回答及一条回复|
|Chrome WebM、其他容器、空音频、超限、重录后旧结果晚到|支持格式可识别，不支持时明确失败，旧结果不能覆盖新草稿|
|识别原文被编辑后确认|保留原文和确认版本，Agent 只消费最终文本；拒绝未确认任务|
|跳题、暂停、恢复、生成中结束或访客过期|时钟、版本与终态一致，无重复提问或越权报告|
|同一主问题提交两份关键词不同的回答|能追溯不同的追问依据，达到预算能停止。不能用固定脚本证明|
|检索无结果、模型超时、空场及两个岗位正常结束|有明确降级或可恢复错误，真实报告有五维依据，空场不伪造分数|

关联需求见 [赛题追踪矩阵](REQUIREMENTS_TRACEABILITY.md) 的 F02–F12、T01–T08。本草案仅供评审，现阶段不据此提升这些需求的实现状态。
