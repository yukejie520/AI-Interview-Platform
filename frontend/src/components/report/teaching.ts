import { dimensions } from './presentation'
import { PRACTICE_SCORE_PROTOCOL } from '../../api/assessment'

export const teachingKeys = ['technicalCorrectness','knowledgeDepth','logicalRigor','roleFit','communication'] as const
export type TeachingQuestion = { questionId: string; messageId: string; question: string; answer: string; explanation: string; referenceApproach: string; nextStep: string }
type Axis = { key: string; score: number | null }
type UnitState = 'pending' | 'ready' | 'failed'
export type TeachingParts = {
  phase: 'running' | 'finished'
  dimensions: UnitState | 'partial'
  questions: { messageId: string; status: UnitState }[]
  retryUsed: boolean
  failedCount: number
  maxCallsPerPhase: number
  scoreProtocol?: typeof PRACTICE_SCORE_PROTOCOL
  missingDimensionKeys?: string[]
  retryScope?: 'dimensions' | 'failedQuestions' | null
}
export type TeachingFeedback = {
  status: 'ready' | 'pending' | 'unavailable'; reason?: string; canRetry?: boolean
  dimensions: Axis[]; questions: TeachingQuestion[]; parts?: TeachingParts
}
export function teachingInProgress(value?: TeachingFeedback) {
  return !!value && (value.parts ? value.parts.phase === 'running' : value.status === 'pending')
}

export function teachingAxes(value: TeachingFeedback) {
  return teachingKeys.map((key, i) => {
    const found = value.dimensions.filter(item => item.key === key)
    const n = found.length === 1 ? found[0]?.score : undefined
    return { key, label: dimensions[i]!, score: typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 100 ? n : null }
  })
}
function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}
function question(value: unknown): value is TeachingQuestion {
  return record(value) && ['questionId','messageId','question','answer','explanation','referenceApproach','nextStep']
    .every(key => typeof value[key] === 'string' && value[key].trim().length > 0)
}
function axis(value: unknown): value is Axis {
  return record(value) && typeof value.key === 'string' && teachingKeys.some(key => key === value.key)
    && (value.score === null || typeof value.score === 'number' && Number.isFinite(value.score) && value.score >= 0 && value.score <= 100)
}
function unit(value: unknown): value is TeachingParts['questions'][number] {
  return record(value) && typeof value.messageId === 'string' && value.messageId.length > 0
    && (value.status === 'pending' || value.status === 'ready' || value.status === 'failed')
}
function unique<T>(values: T[], key: (value: T) => string) {
  const duplicate = new Set<string>(), seen = new Set<string>()
  for (const value of values) { const id = key(value); if (seen.has(id)) duplicate.add(id); seen.add(id) }
  return values.filter(value => !duplicate.has(key(value)))
}
function partsOf(value: unknown): TeachingParts | undefined {
  if (!record(value) || (value.phase !== 'running' && value.phase !== 'finished')
    || !['pending','ready','partial','failed'].includes(String(value.dimensions))
    || !Array.isArray(value.questions) || value.questions.length > 32 || !value.questions.every(unit)
    || new Set(value.questions.map(item => item.messageId)).size !== value.questions.length
    || typeof value.retryUsed !== 'boolean'
    || typeof value.failedCount !== 'number' || !Number.isInteger(value.failedCount)
    || value.failedCount < 0 || value.failedCount > value.questions.length + 1
    || typeof value.maxCallsPerPhase !== 'number' || !Number.isInteger(value.maxCallsPerPhase)
    || value.maxCallsPerPhase < 1 || value.maxCallsPerPhase > 33) return undefined
  return {
    phase: value.phase, dimensions: value.dimensions as TeachingParts['dimensions'], questions: value.questions,
    retryUsed: value.retryUsed, failedCount: value.failedCount, maxCallsPerPhase: value.maxCallsPerPhase,
    ...(value.scoreProtocol === PRACTICE_SCORE_PROTOCOL && {
      scoreProtocol: PRACTICE_SCORE_PROTOCOL,
      missingDimensionKeys: Array.isArray(value.missingDimensionKeys)
        ? teachingKeys.filter(key => (value.missingDimensionKeys as unknown[]).includes(key)) : undefined,
      retryScope: value.retryScope === 'dimensions' || value.retryScope === 'failedQuestions' ? value.retryScope : null,
    }),
  }
}

export function checkedTeaching(input: unknown): TeachingFeedback | undefined {
  if (!record(input) || (input.status !== 'ready' && input.status !== 'pending' && input.status !== 'unavailable')) return undefined
  const parts = partsOf(input.parts)
  const reason = typeof input.reason === 'string' ? input.reason : undefined
  if (reason === 'NOT_AUTHORIZED' || reason === 'AUTHORITY_CHANGED')
    return { status: 'unavailable', reason, canRetry: false, dimensions: [], questions: [] }
  const canRetry = input.canRetry === true && (!parts || parts.phase === 'finished' && !parts.retryUsed)
  const validKey = (rows: unknown, field: string) => Array.isArray(rows)
    ? unique(rows.filter(record).filter(item => typeof item[field] === 'string'), item => String(item[field]))
    : []
  const questions = validKey(input.questions, 'messageId').filter(question)
  const dimensions = validKey(input.dimensions, 'key').filter(axis)
  if (!parts) {
    // Historical report semantics: only a completed legacy response carries feedback.
    if (input.status !== 'ready') return { status: input.status, reason, canRetry, dimensions: [], questions: [] }
    if (!questions.length || questions.length !== (input.questions as unknown[]).length
      || !Array.isArray(input.dimensions)
      || !input.dimensions.every(item => record(item) && typeof item.key === 'string'))
      return { status: 'unavailable', reason: 'MODEL_INCOMPLETE', dimensions: [], questions: [] }
    // Duplicate legacy axis identifiers never become a score.
    return { status: 'ready', reason, canRetry, dimensions, questions }
  }
  const readyIds = new Set(parts.questions.filter(item => item.status === 'ready').map(item => item.messageId))
  const goodQuestions = input.status === 'unavailable' ? [] : questions.filter(item => readyIds.has(item.messageId))
  const goodDimensions = input.status !== 'unavailable' && (parts.dimensions === 'ready' || parts.dimensions === 'partial')
    ? dimensions.filter(item => !parts.missingDimensionKeys?.includes(item.key)) : []
  const hasFeedback = goodQuestions.length > 0 || goodDimensions.some(item => item.score !== null)
  const status = hasFeedback ? 'ready' : parts.phase === 'running' && input.status !== 'unavailable' ? 'pending' : 'unavailable'
  return { status, reason, canRetry, questions: goodQuestions, dimensions: goodDimensions, parts }
}
