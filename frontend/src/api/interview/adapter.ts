import type {
  GenerationResult,
  InterviewActionContext,
  InterviewActionResult,
  InterviewAnswer,
  InterviewCapabilities,
  InterviewEventSubscription,
  InterviewMessage,
  InterviewSnapshot,
  PublishedReport,
  ReportStatusDetail,
  ReportStatusValue,
} from '../../types/interview'
import type { JobId } from '../../types/job'

// 前端交互边界，独立于后端数据合同。每次操作都必须对应当前轮次。
export interface InterviewAdapter {
  readonly capabilities: InterviewCapabilities
  initialize?(): Promise<void>
  createSession(jobId: JobId): Promise<string>
  getSnapshot(id: string): Promise<InterviewSnapshot>
  getMessages(id: string): Promise<InterviewMessage[]>
  submitAnswer(
    id: string,
    turn: number,
    answer: InterviewAnswer,
    context?: InterviewActionContext,
  ): Promise<InterviewActionResult | void>
  skipQuestion(id: string, turn: number, context?: InterviewActionContext): Promise<InterviewActionResult | void>
  pause?(id: string, expectedVersion?: number, idempotencyKey?: string): Promise<InterviewActionResult | void>
  resume?(id: string, expectedVersion?: number, idempotencyKey?: string): Promise<InterviewActionResult | void>
  endSession(id: string, turn: number, context?: InterviewActionContext): Promise<InterviewActionResult | void>
  getReportStatus(id: string): Promise<ReportStatusValue>
  getReportStatusDetail?(id: string): Promise<ReportStatusDetail>
  getReport?(id: string, reportId: string): Promise<PublishedReport>
  getGeneration?(id: string, generationId: string, signal?: AbortSignal): Promise<GenerationResult>
  retryGeneration?(
    id: string,
    generationId: string,
    expectedVersion: number,
    idempotencyKey?: string,
  ): Promise<InterviewActionResult | void>
  subscribeEvents?(id: string, options: InterviewEventSubscription): () => void
}
