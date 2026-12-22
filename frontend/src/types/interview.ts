import type { JobId } from './job'

export type Outcome = 'answered' | 'skipped'
export type InterviewMode = 'demo' | 'live'
export type SubmissionState = 'idle' | 'submitting' | 'uncertain' | 'recoverable' | 'blocked'

// 仅限前端的媒体与回答模型。录音和识别任务不进入演示进度存储。
export type RecordingState = 'idle' | 'requesting' | 'recording' | 'stopping' | 'ready' | 'error'
export type PlaybackState = 'idle' | 'starting' | 'playing' | 'paused' | 'ended' | 'error'
export type GenerationState = 'idle' | 'generating' | 'failed'
export type GenerationStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
export type ReportStatusValue =
  | 'unsupported'
  | 'pending'
  | 'ready'
  | 'failed'
  | 'review_required'
  | 'insufficient_data'
export type Transcription =
  | { status: 'unavailable' | 'pending' | 'failed'; text: null }
  | { status: 'ready'; text: string }

export interface AudioResource {
  id: string
  mimeType: string
  durationMs: number
}

export type InterviewAnswer = {
  originalText: string
  finalText: string
} & (
  | { modality: 'text' }
  | { modality: 'voice'; audio: AudioResource; transcription: Transcription; voiceProof?: {taskId:string;revision:number;sessionId:string;questionId:string;turn:number;expectedVersion:number} }
)

export interface InterviewCapabilities {
  mode: InterviewMode
  supportsSkip: boolean
  supportsPause: boolean
  supportsStreaming: boolean
  supportsReport: boolean
  supportsAsr?: boolean
}

export interface InterviewStep {
  stage: string
  outcome?: Outcome
  followUp?: Outcome | 'current'
  index?: number
  status?: string
  questionType?: string
  followUpDone?: boolean
}

export interface InterviewMessage {
  role: 'interviewer' | 'candidate' | 'system'
  text: string
  at: number
  question?: number
  followUp?: boolean
  answer?: InterviewAnswer
  questionAudio?: AudioResource
  messageId?: string
  seq?: number
  questionId?: string | null
  parentQuestionId?: string | null
  modality?: 'text' | 'voice'
  answerRevision?: number
  finalTextSha256?: string
}

export interface InterviewSnapshot {
  id: string
  jobId: JobId
  startedAt: number
  endedAt?: number
  steps: InterviewStep[]
  current: number
  dimensions: string[]
  turn: number
  answered: number
  skipped: number
  version?: number
  status?: string
  currentQuestionId?: string | null
  currentQuestion?: string | null
  currentIsFollowUp?: boolean
  followUpsUsed?: number
  generationId?: string | null
  elapsedMs?: number
  serverTime?: number
  lastEventId?: number
  lastSeq?: number
  reportStatus?: string | null
  reportId?: string | null
  rubricVersion?: string
  capabilities?: InterviewCapabilities
}

export interface BackendErrorInfo {
  code: string
  message: string
  requestId?: string
  retryable?: boolean
}

export interface ReportStatusDetail {
  sessionId: string
  status: Exclude<ReportStatusValue, 'unsupported'>
  reportId?: string
  retryAfterMs?: number
  error?: BackendErrorInfo
}

export interface GenerationResult {
  generationId: string
  status: GenerationStatus
  version: number
  decision?: string
  message?: InterviewMessage
  error?: BackendErrorInfo
}

export interface InterviewActionResult {
  id?: string
  messageId?: string
  seq?: number
  turn?: number
  version?: number
  status?: string
  generationId?: string
  retryOf?: string
  skipped?: number
  endedAt?: number
  answered?: number
  reportStatus?: string | null
  reportId?: string | null
  snapshotId?: string
  reportTaskId?: string | null
  sessionVersion?: number
  throughSeq?: number
  currentQuestionId?: string
  elapsedMs?: number
  serverTime?: number
}

export interface InterviewActionContext {
  questionId?: string
  expectedVersion?: number
  idempotencyKey?: string
  reason?: 'user' | 'completed'
  confirmForTeaching?: true
}

export interface InterviewEventData {
  eventId: number
  version: number
  sessionId?: string
  [key: string]: unknown
}

export interface InterviewEvent {
  event: string
  data: InterviewEventData
}

export interface InterviewEventSubscription {
  lastEventId?: number
  onEvent: (event: InterviewEvent) => void
  onError?: (error: unknown) => void
}

export interface ReportDimension {
  key: string
  label: string
  score: number | null
  rationale: string
  messageIds: string[]
  evidenceIds: string[]
}

export interface ReportSuggestion {
  dimension: string
  action: string
  acceptance: string
}

export interface PublishedReport {
  reportId: string
  sessionId: string
  jobId: JobId
  sessionVersion: number | null
  rubricVersion: string
  generatedAt: number
  status: string
  scale: number
  overallScore: number | null
  summary: string
  dimensions: ReportDimension[]
  strengths: string[]
  weaknesses: string[]
  suggestions: ReportSuggestion[]
}
