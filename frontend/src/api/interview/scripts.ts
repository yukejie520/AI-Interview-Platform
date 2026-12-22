import type { JobId } from '../../types/job'

// 仅用于走通交互，独立于正式题库。两个岗位共享阶段，不共享题目。
const stages = [
  { stage: '技术基础', dimensions: ['技术正确性', '知识掌握深度'] },
  { stage: '项目深挖', dimensions: ['岗位匹配度', '沟通表达能力'] },
  { stage: '场景分析', dimensions: ['逻辑严谨性', '技术正确性'] },
  { stage: '技术应用', dimensions: ['知识掌握深度', '岗位匹配度'] },
  { stage: '行为沟通', dimensions: ['沟通表达能力', '逻辑严谨性'] },
]

interface Prompt {
  text: string
  followUp?: string
}

const prompts: Record<JobId, Prompt[]> = {
  'java-backend': [
    {
      text: '我们从 Java 集合开始。请看下面这段代码。\n```java\nMap<String, Integer> scores = new HashMap<>();\nscores.put("Alice", null);\nInteger score = scores.get("Alice");\n```\n如果 score 为 null，能否说明这个键不存在？你会如何判断？',
      followUp: '如果把 HashMap 换成 ConcurrentHashMap，这段代码还能正常运行吗？请解释原因。',
    },
    {
      text: '请介绍一个你负责过的后端接口。一次请求从到达控制器到写入数据库，经过了哪些步骤？',
      followUp: '如果同一个请求被重复提交，你会在哪一层处理？为什么？',
    },
    {
      text: '商品详情接口在晚高峰突然变慢。你会先看哪些指标，如何缩小排查范围？',
      followUp: '如果定位到一条慢查询，你会如何验证新增索引的效果？',
    },
    { text: '库存数据同时保存在 MySQL 和 Redis 中。更新库存后，你会如何降低读到旧值的概率？' },
    { text: '回忆一次接口联调中出现的分歧。你如何与前端同学确认问题并达成一致？' },
  ],
  'web-frontend': [
    {
      text: '我们从浏览器的事件循环开始。请看下面这段代码。\n```js\nsetTimeout(() => console.log("A"), 0);\nPromise.resolve().then(() => console.log("B"));\nconsole.log("C");\n```\n控制台会按什么顺序输出？请结合任务队列解释原因。',
      followUp: '如果在 Promise 的回调中再加入一个微任务，它会在定时器之前还是之后执行？为什么？',
    },
    {
      text: '请介绍一个你参与开发的 Vue 页面。你是如何划分组件、管理共享状态的？',
      followUp: '如果多个页面都需要编辑同一份数据，你会如何避免状态不一致？',
    },
    {
      text: '搜索框快速输入时，较早的请求反而最后返回。你会如何避免展示过期结果？',
      followUp: '如果用户在请求期间清空了输入框，你还需要处理哪些状态？',
    },
    { text: '一个列表需要展示上万条记录。你会怎样优化滚动体验，并验证优化效果？' },
    { text: '请讲一次你和设计同学对交互方案有不同意见的经历。你们如何确定最终方案？' },
  ],
}

export function scriptFor(jobId: JobId) {
  return stages.map((stage, index) => ({ ...stage, ...prompts[jobId][index]! }))
}
