import type { InterviewAnswer, InterviewMessage, InterviewSnapshot } from '../../types/interview'
import type { JobId } from '../../types/job'

// 前端交互边界，独立于后端待定的数据合同。每次操作都必须对应当前轮次。
export interface InterviewAdapter {
  readonly capabilities: {
    mode: 'demo' | 'live'
    supportsSkip: boolean
    supportsPause: boolean
    supportsStreaming: boolean
    supportsReport: boolean
  }
  createSession(jobId: JobId): Promise<string>
  getSnapshot(id: string): Promise<InterviewSnapshot>
  getMessages(id: string): Promise<InterviewMessage[]>
  submitAnswer(id: string, turn: number, answer: InterviewAnswer): Promise<void>
  skipQuestion(id: string, turn: number): Promise<void>
  pause?(id: string): Promise<void>
  resume?(id: string): Promise<void>
  endSession(id: string, turn: number): Promise<void>
  getReportStatus(id: string): Promise<'unsupported' | 'pending' | 'ready' | 'failed'>
}
