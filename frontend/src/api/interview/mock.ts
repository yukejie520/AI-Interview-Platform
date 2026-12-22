import type { InterviewAdapter } from './adapter'
import type { InterviewAnswer, InterviewMessage, InterviewSnapshot, InterviewStep, Outcome } from '../../types/interview'
import type { JobId } from '../../types/job'
import { scriptFor } from './scripts'

interface Progress {
  jobId: JobId
  startedAt: number
  endedAt?: number
  actions: { outcome: Outcome; at: number }[]
}

const key = (id: string) => 'zhimian.demo.v1.' + id
const validTime = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value > 0

function read(id: string): Progress {
  if (!/^demo-[a-f0-9]{32}$/.test(id)) throw new Error('无效演示链接')
  const data: Progress | null = JSON.parse(sessionStorage.getItem(key(id)) ?? 'null')
  if (!data || !['java-backend', 'web-frontend'].includes(data.jobId)
    || !validTime(data.startedAt) || (data.endedAt !== undefined && !validTime(data.endedAt))
    || !Array.isArray(data.actions) || data.actions.length > 8
    || data.actions.some(a => !a || !validTime(a.at) || !['answered', 'skipped'].includes(a.outcome))) {
    throw new Error('无效演示进度')
  }
  return data
}

// 回放固定脚本。存储中只有岗位、时间和操作结果，正文仅属于当前适配器实例。
export function createDemoAdapter(): InterviewAdapter {
  const answers = new Map<string, InterviewAnswer>()

  function replay(id: string) {
    const data = read(id)
    const script = scriptFor(data.jobId)
    const steps: InterviewStep[] = script.map(({ stage }) => ({ stage }))
    const messages: InterviewMessage[] = []
    let current = 0
    let followUp = false
    let at = data.startedAt
    for (let turn = 0; turn <= data.actions.length; turn++) {
      const prompt = script[current]
      const step = steps[current]
      const action = data.actions[turn]
      if (!prompt || !step) {
        if (action) throw new Error('演示进度超出范围')
        break
      }
      if (followUp) step.followUp = 'current'
      messages.push({
        role: 'interviewer', question: current, followUp, at,
        text: followUp ? prompt.followUp! : prompt.text,
      })
      if (!action) break
      at = action.at
      const skipped = action.outcome === 'skipped'
      const answer = answers.get(id + ':' + turn)
      if (!skipped && answer) messages.push({ role: 'candidate', text: answer.finalText, answer, at })
      else messages.push({
        role: 'system', at,
        text: skipped ? (followUp ? '已跳过追问' : '已跳过本题') : '已回答 · 重新进入后不保留回答正文',
      })
      if (followUp) step.followUp = action.outcome
      else step.outcome = action.outcome
      followUp = !followUp && !skipped && !!prompt.followUp
      if (!followUp) current++
    }
    const turn = data.actions.length
    const answered = data.actions.filter(a => a.outcome === 'answered').length
    const snapshot: InterviewSnapshot = {
      id, jobId: data.jobId, startedAt: data.startedAt, endedAt: data.endedAt,
      current, steps, dimensions: script[current]?.dimensions ?? [],
      turn, answered, skipped: turn - answered,
    }
    if (data.endedAt) {
      messages.push({ role: 'system', text: '演示已结束，不生成评分或报告。', at: data.endedAt })
    } else if (!script[current]) {
      messages.push({ role: 'system', text: '已完成所有预设问题，可以结束面试。', at })
    }
    return { snapshot, messages, data }
  }

  function commit(id: string, turn: number, command: Outcome | 'end', answer?: InterviewAnswer) {
    const { snapshot, data } = replay(id)
    if (snapshot.endedAt || snapshot.turn !== turn) throw new Error('会话状态已变化')
    if (command === 'end') data.endedAt = Date.now()
    else {
      if (!snapshot.steps[snapshot.current] || (command === 'answered' && !answer?.finalText.trim())) {
        throw new Error('无效操作')
      }
      data.actions.push({ at: Date.now(), outcome: command })
    }
    sessionStorage.setItem(key(id), JSON.stringify(data))
    if (answer) answers.set(id + ':' + turn, answer)
  }

  return {
    capabilities: {
      mode: 'demo', supportsPause: false, supportsSkip: true,
      supportsStreaming: false, supportsReport: false,
    },
    async createSession(jobId) {
      const bytes = crypto.getRandomValues(new Uint8Array(16))
      const id = 'demo-' + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
      sessionStorage.setItem(key(id), JSON.stringify({ jobId, startedAt: Date.now(), actions: [] }))
      return id
    },
    async getSnapshot(id) { return replay(id).snapshot },
    async getMessages(id) { return replay(id).messages },
    async submitAnswer(id, turn, answer) { commit(id, turn, 'answered', answer) },
    async skipQuestion(id, turn) { commit(id, turn, 'skipped') },
    async endSession(id, turn) { commit(id, turn, 'end') },
    async getReportStatus() { return 'unsupported' },
  }
}
