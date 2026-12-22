import { newIdempotencyKey, requestJson } from './client'

export const PRACTICE_RUBRIC_VERSION = 'practice-model-v1'
export const PRACTICE_SCORE_PROTOCOL = 'axis-map-v1'
export const PRACTICE_QUESTION_TYPES = ['technical', 'project', 'scenario', 'behavior'] as const
export type PracticeQuestionType = typeof PRACTICE_QUESTION_TYPES[number]

export function createPractice(jobId: string, questionTypes: readonly PracticeQuestionType[], idempotencyKey: string) {
  return requestJson<{id: string}>('assessment/practice', {
    method: 'POST', body: { jobId, allowProvider: true, allowTeaching: true, teachingPartsConsent: true, practiceScoreProtocol: PRACTICE_SCORE_PROTOCOL, practiceMaterialsVersion: 'role-rag-v1', questionTypes }, idempotencyKey,
  })
}

export type ReceiptAction = 'acknowledge' | 'confirm' | 'revoke' | 'close' | 'path'
export interface ReceiptWorkbench {
  sessionVersion: number
  allowProvider: boolean
  ended: boolean
  notice: {
    noticeDigest: string; question: string; questionId: string; rootQuestionId: string; additionalPrompt: string
    acknowledged: boolean; pathStatus: string | null; branch: 'LOCK' | 'NONLOCK' | null
  } | null
  roots: { rootId: string; index: number; closed: boolean; canClose: boolean }[]
  answers: { messageId: string; text: string; sha256: string; confirmed: boolean; revoked: boolean; rootIndex: number }[]
}
export function createPilot(jobId: string, allowProvider: boolean, idempotencyKey: string) {
  return requestJson<{id: string}>('assessment/pilot', { method: 'POST', body: { jobId, allowProvider, allowTeaching: allowProvider }, idempotencyKey })
}
export function assessmentPath(sessionId: string) {
  return `interviews/${encodeURIComponent(sessionId)}/assessment/receipts`
}
export function readAssessment(sessionId: string, signal?: AbortSignal) {
  return requestJson<ReceiptWorkbench>(assessmentPath(sessionId), { signal })
}
export function writeAssessment(sessionId: string, body: { action: ReceiptAction; expectedVersion: number; reference: string; digest?: string; statement?: string }, idempotencyKey = newIdempotencyKey()) {
  return requestJson<{receiptId: number}>(assessmentPath(sessionId), { method: 'POST', body, idempotencyKey })
}

