import { newIdempotencyKey, request, requestJson } from '../client'

export type TurnRef = { id: string; questionId: string; turn: number; expectedVersion: number }
export type VoiceJob = { audioId?: string; taskId?: string; uploadKey: string; taskKey: string }
type TranscriptionReply={taskId:string;audioId:string;status:string;revision:number;text?:string;error?:{message?:string}}
export type ReadyTranscript = { taskId: string; audioId: string; text: string; revision: number }

const prefix = (s: TurnRef) => 'interviews/' + encodeURIComponent(s.id)
export const jobKey = (s: TurnRef) => 'zhimian.voice.v1.' + JSON.stringify([s.id,s.questionId,s.turn,s.expectedVersion])

// Retain only opaque IDs, scoped to this tab and turn. Never persist audio, original or edited text.
export function resumeJob(s: TurnRef): VoiceJob {
  try {
    const j = JSON.parse(sessionStorage.getItem(jobKey(s)) || 'null') as VoiceJob | null
    if (j && typeof j.audioId === 'string' && j.audioId && typeof j.taskKey === 'string' &&
        typeof j.uploadKey === 'string' && (j.taskId === undefined || typeof j.taskId === 'string')) return j
  } catch { /* Storage disabled, still support the in-memory flow. */ }
  return { uploadKey: newIdempotencyKey(), taskKey: newIdempotencyKey() }
}
export function forgetJob(s: TurnRef) { try { sessionStorage.removeItem(jobKey(s)) } catch { /* optional */ } }
function save(s: TurnRef, j: VoiceJob) { try { sessionStorage.setItem(jobKey(s), JSON.stringify(j)) } catch { /* optional */ } }

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const done = () => { signal.removeEventListener('abort', abort); resolve() }
    const abort = () => { clearTimeout(t); reject(new DOMException('已取消', 'AbortError')) }
    const t = setTimeout(done, ms)
    if (signal.aborted) abort()
    else signal.addEventListener('abort', abort, {once:true})
  })
}
export async function runTranscription(s: TurnRef, job: VoiceJob, blob: Blob | undefined, durationMs: number,
  signal: AbortSignal, phase: (label: string) => void): Promise<ReadyTranscript> {
  const base = prefix(s)
  if (!job.audioId) {
    if (!blob || !blob.size || durationMs < 1) throw new Error('请先录制一段回答。')
    if (blob.size > 10 * 1024 * 1024 || durationMs > 180000) throw new Error('请将录音控制在 180 秒、10 MiB 以内。')
    phase('正在上传录音…')
    const form = new FormData()
    const mime = blob.type.split(';')[0] ?? ''
    const ext = ({'audio/mp4':'mp4','audio/ogg':'ogg','audio/webm':'webm','audio/wav':'wav'} as Record<string,string>)[mime] || 'audio'
    form.append('file', blob, 'answer.' + ext)
    form.append('metadata', JSON.stringify({questionId:s.questionId,turn:s.turn,expectedVersion:s.expectedVersion,mimeType:mime,durationMs}))
    const up = await request<{id:string}>(base+'/audio', {method:'POST',body:form,idempotencyKey:job.uploadKey,signal})
    if (!up.id) throw new Error('未收到录音回执，请重试原操作。')
    job.audioId = up.id
    save(s,job)
  }
  if (!job.taskId) {
    phase('正在发起转写…')
    const start = await requestJson<{taskId:string; audioId:string}>(base+'/transcriptions',{method:'POST',
      body:{audioId:job.audioId,questionId:s.questionId,language:'zh'},idempotencyKey:job.taskKey,signal})
    if (!start.taskId || start.audioId !== job.audioId) throw new Error('语音任务回执不匹配，已停止。')
    job.taskId = start.taskId
    save(s,job)
  }
  phase('正在识别，请稍候…')
  const until = Date.now() + 90000
  while (Date.now() < until) {
    const t: TranscriptionReply = await requestJson<TranscriptionReply>(
      base+'/transcriptions/'+encodeURIComponent(job.taskId),{signal})
    if (t.taskId !== job.taskId || t.audioId !== job.audioId) throw new Error('识别结果不属于这段录音，已停止。')
    if (t.status === 'ready' && t.text?.trim() && Number.isInteger(t.revision) && t.revision > 0) {
      return {taskId:t.taskId,audioId:t.audioId,revision:t.revision,text:t.text}
    }
    if (!['pending','running'].includes(t.status)) throw new Error(t.error?.message || '转写未完成，请重新录制或使用文字回答。')
    await wait(600,signal)
  }
  throw new Error('识别仍未就绪。可重新查询原任务，不会重复上传。')
}
