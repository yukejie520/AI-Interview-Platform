import { requestJson } from './client'

export const historyStatuses = ['ready', 'partial', 'pending', 'unavailable', 'not_requested'] as const
export type HistoryStatus = typeof historyStatuses[number]
export interface InterviewHistoryItem {
  sessionId: string
  jobId: string
  questionTypes: string[]
  endedAt: number | null
  endedEarly: boolean | null
  teachingStatus: HistoryStatus
  formalReportStatus: string | null
}
export interface InterviewHistoryPage {
  items: InterviewHistoryItem[]
  hasMore: boolean
  nextOffset: number | null
}

function isItem(input: unknown): input is InterviewHistoryItem {
  if (typeof input !== 'object' || !input) return false
  const item = input as Record<string, unknown>
  return typeof item.sessionId === 'string' && /^[A-Za-z0-9_-]{1,80}$/.test(item.sessionId)
    && typeof item.jobId === 'string'
    && Array.isArray(item.questionTypes) && item.questionTypes.every(type => typeof type === 'string')
    && (item.endedAt === null || typeof item.endedAt === 'number' && Number.isSafeInteger(item.endedAt)
      && item.endedAt > 0 && Number.isFinite(new Date(item.endedAt).getTime()))
    && (item.endedEarly === null || typeof item.endedEarly === 'boolean')
    && historyStatuses.some(status => status === item.teachingStatus)
    && (item.formalReportStatus === null || typeof item.formalReportStatus === 'string')
}

export async function readInterviewHistory(offset = 0, signal?: AbortSignal): Promise<InterviewHistoryPage> {
  const response = await requestJson<unknown>('interviews?limit=10&offset=' + encodeURIComponent(String(offset)), {
    method: 'GET', signal,
  })
  if (typeof response !== 'object' || !response) throw new Error('无法识别面试记录。')
  const page = response as Record<string, unknown>
  if (!Array.isArray(page.items) || page.items.length > 10 || !page.items.every(isItem)
    || new Set(page.items.map(item => item.sessionId)).size !== page.items.length
    || typeof page.hasMore !== 'boolean'
    || (page.hasMore
      ? (typeof page.nextOffset !== 'number' || !Number.isSafeInteger(page.nextOffset) || page.nextOffset <= offset)
      : page.nextOffset !== null)) throw new Error('无法识别面试记录。')
  const items = page.items.map(({sessionId, jobId, questionTypes, endedAt, endedEarly, teachingStatus, formalReportStatus}) =>
    ({sessionId, jobId, questionTypes, endedAt, endedEarly, teachingStatus, formalReportStatus}))
  return {items, hasMore:page.hasMore, nextOffset:page.nextOffset as number | null}
}
