import { dimensions } from '../components/report/presentation'
import type { Assessment, ReportPresentation, ReportState, Review } from '../components/report/presentation'

export const scenarios: { value: ReportState; label: string }[] = [
  { value: 'ready', label: '完整样例' }, { value: 'partial', label: '部分待核验' },
  { value: 'pending', label: '报告生成中' }, { value: 'failed', label: '报告生成失败' },
  { value: 'insufficient', label: '证据不足' }, { value: 'ended', label: '提前结束（无证据）' },
]
const scale = 'fictional-comparison'
export function fixture(state: ReportState, web: boolean): ReportPresentation {
  const noEvidence = state === 'ended' || state === 'insufficient'
  const main = web
    ? { question: '搜索框连续输入时，较早的请求最后返回。如何避免显示过期结果？', text: '我会给每次请求编号，只渲染最新一次的结果。', follow: '用户清空输入框时，怎样防止旧响应回写？', followText: '我会递增请求编号，让之前的编号失效。', guidance: '清空输入时也递增编号，并覆盖旧请求返回这一边界。', source: '虚构知识示例 · 前端请求一致性', check: '模拟请求慢返回，验证清空后的结果仍为空。' }
    : { question: '写入订单成功、扣减库存失败。怎样在同一 InnoDB 数据库内保持一致？', text: '把订单写入和库存更新放到同一个事务，扣减失败则回滚。', follow: '如何证明失败分支没有留下已写入的订单？', followText: '模拟库存更新失败，再查询订单表，确认这笔订单不存在。', guidance: '用同一事务并验证回滚，区分数据库原子性和应用层重试。', source: '虚构知识示例 · 数据库事务', check: '注入扣库存失败，检查订单和库存都恢复到操作前的状态。' }
  const assess: Assessment = { state: 'supported', answerRef: 'confirmed-follow', rationale: web ? '回答提出清空时使旧编号失效。' : '回答提出故意触发失败并复查订单表。' }
  const review: Review = {
    ref: 'question-one', question: main.question, outcome: noEvidence ? 'unanswered' : 'answered',
    answer: noEvidence ? undefined : { ref: 'confirmed-main', text: main.text },
    followUps: noEvidence ? [] : [{ question: main.follow, answer: { ref: 'confirmed-follow', text: main.followText } }],
    evaluation: assess,
    reference: { label: main.guidance, source: { visibility: 'public', title: main.source, location: '虚构教材 · 第 2 节', excerpt: main.guidance } },
  }
  return {
    state, role: web ? 'Web 前端' : 'Java 后端', occurred: '示例练习 · 2026-12-17',
    coverage: noEvidence ? '没有确认回答' : '1 道主问题、1 次追问、1 道跳题', maximum: 100, comparison: scale,
    dimensions: dimensions.map((name, i) => ({
      name, comparison: scale, value: [85, 62, 78, 70, 72][i], ...assess,
      state: state === 'partial' && [1, 3].includes(i) ? 'pending' : 'supported',
    })),
    reviews: [review, { ref: 'question-two', question: '说一次接口协作中的分歧与解决过程。', outcome: 'skipped', followUps: [] }],
    // In unsupported scenarios these sample claims deliberately remain present without a valid answer ref:
    // The display must fail closed rather than leak the default fixture content.
    insights: [{ ...assess, tag: 'strength' }, { ...assess, tag: 'gap', rationale: web ? '还没验证慢响应回写和加载状态。' : '还没验证异常回滚后的库存状态。' }],
    practice: { ...assess, action: main.guidance, check: main.check },
  }
}