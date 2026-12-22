// Frontend presentation only. This is not an HTTP DTO or an Agent return type.
export const dimensions = ['技术正确性', '知识掌握深度', '逻辑严谨性', '岗位匹配度', '沟通表达能力'] as const
export type DimensionName = typeof dimensions[number]
export type ReportState = 'pending' | 'failed' | 'ready' | 'partial' | 'insufficient' | 'ended'
export type Assessment = { state: 'supported' | 'pending' | 'insufficient'; rationale: string; answerRef?: string }
export type Dimension = Assessment & { name: DimensionName; value?: number; comparison?: string }
export type Answer = { ref: string; text: string }
export type PublicSource = { visibility: 'public'; title: string; location: string; excerpt: string }
export type Review = {
  ref: string
  question: string
  outcome: 'answered' | 'skipped' | 'unanswered'
  answer?: Answer
  followUps: { question: string; answer?: Answer }[]
  evaluation?: Assessment
  reference?: { label: string; source?: PublicSource }
}
export type Insight = Assessment & { tag: 'strength' | 'gap' }
export type Practice = Assessment & { action: string; check: string }
export interface ReportPresentation {
  state: ReportState
  role: string
  occurred: string
  coverage: string
  maximum: number
  comparison: string
  dimensions: Dimension[]
  reviews: Review[]
  insights: Insight[]
  practice?: Practice
}
export function publicAnswers(reviews: Review[]) {
  const answers = new Map<string, Answer>()
  const duplicates = new Set<string>()
  for (const review of reviews) {
    if (review.outcome !== 'answered') continue
    for (const answer of [review.answer, ...review.followUps.map(f => f.answer)]) {
      if (!answer?.ref.trim() || !answer.text.trim()) continue
      if (answers.has(answer.ref)) duplicates.add(answer.ref)
      answers.set(answer.ref, answer)
    }
  }
  duplicates.forEach(ref => answers.delete(ref))
  return answers
}
export function supported(item: Assessment, answers: Map<string, Answer>) {
  return item.state === 'supported' && !!item.answerRef && answers.has(item.answerRef) && !!item.rationale.trim()
}
export function comparableValue(item: Dimension, data: Pick<ReportPresentation, 'maximum' | 'comparison'>, answers: Map<string, Answer>) {
  const score = item.value
  return supported(item, answers) && !!data.comparison && item.comparison === data.comparison
    && Number.isFinite(data.maximum) && data.maximum > 0 && typeof score === 'number'
    && Number.isFinite(score) && score >= 0 && score <= data.maximum ? score : undefined
}

// Global insufficiency is authoritative; even technically linked local data cannot override it.
export function reportForDisplay(report: ReportPresentation): ReportPresentation {
  if (report.state !== 'insufficient') return report
  return {
    ...report,
    dimensions: [],
    insights: [],
    practice: undefined,
    reviews: report.reviews.map(review => ({ ...review, evaluation: undefined, reference: undefined })),
  }
}