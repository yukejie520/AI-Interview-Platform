import type { JobId } from './job'

export type Outcome = 'answered' | 'skipped'

// 仅限前端的媒体与回答模型。录音和识别任务不进入演示进度存储。
export type RecordingState = 'idle' | 'requesting' | 'recording' | 'stopping' | 'ready' | 'error'
export type PlaybackState = 'idle' | 'starting' | 'playing' | 'paused' | 'ended' | 'error'
export type GenerationState = 'idle' | 'generating' | 'failed'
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
  | { modality: 'voice'; audio: AudioResource; transcription: Transcription }
)

export interface InterviewStep {
  stage: string
  outcome?: Outcome
  followUp?: Outcome | 'current'
}

export interface InterviewMessage {
  role: 'interviewer' | 'candidate' | 'system'
  text: string
  at: number
  question?: number
  followUp?: boolean
  answer?: InterviewAnswer
  questionAudio?: AudioResource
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
}
