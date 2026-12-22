export type JobId = 'java-backend' | 'web-frontend'

export interface Job {
  id: JobId
  name: string
  summary: string
  stack: string[]
  focus: string[]
}
