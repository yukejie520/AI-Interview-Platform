import { afterEach, expect, it, vi } from 'vitest'
import { createLiveAdapter } from '../src/api/interview/live'
import type { InterviewAnswer } from '../src/types/interview'

const ans: InterviewAnswer = {modality:'voice', audio:{id:'a',mimeType:'audio/wav',durationMs:1200},
  transcription:{status:'ready',text:'原转写'}, voiceProof:{taskId:'asr_id',revision:1,sessionId:'s',questionId:'WEB_001',turn:0,expectedVersion:1},
  originalText:'原转写', finalText:'修改后的回答'}
const ctx={questionId:'WEB_001',expectedVersion:1,idempotencyKey:'fixed-c1'}
const receipt={confirmationId:'cf',taskId:'asr_id',audioId:'a',revision:1,finalText:'修改后的回答'}
const json=(v:unknown)=>new Response(JSON.stringify(v),{status:200,headers:{'content-type':'application/json'}})
afterEach(()=>vi.unstubAllGlobals())

it('unknown C1 result can replay same V4 and C1 keys/body, never downgrade to text', async ()=>{
  const calls:{url:string;key:string|null;body:string}[]=[]
  vi.stubGlobal('fetch',async(url:string,opts:RequestInit)=>{
    calls.push({url,key:new Headers(opts.headers).get('Idempotency-Key'),body:String(opts.body)})
    if(url.endsWith('/confirmations'))return json(receipt)
    if(calls.length===2)throw new TypeError('simulated lost response')
    return json({messageId:'m',generationId:'g'})
  })
  const api=createLiveAdapter()
  await expect(api.submitAnswer('s',0,ans,ctx)).rejects.toThrow()
  await api.submitAnswer('s',0,ans,ctx)
  expect(calls).toHaveLength(4);expect(calls[0]).toEqual(calls[2]);expect(calls[1]).toEqual(calls[3])
  expect(calls[0]!.key).not.toBe(calls[1]!.key)
  expect(JSON.parse(calls[1]!.body)).toMatchObject({modality:'voice',finalText:'修改后的回答',confirmationId:'cf'})
})
it('stale scope cannot start confirmation or C1',async()=>{
  const f=vi.fn();vi.stubGlobal('fetch',f)
  await expect(createLiveAdapter().submitAnswer('s',1,ans,ctx)).rejects.toThrow('会话版本')
  expect(f).not.toHaveBeenCalled()
})
it('mismatched V4 receipt prevents C1 submission',async()=>{
  const f=vi.fn(async()=>json({...receipt,taskId:'different'}));vi.stubGlobal('fetch',f)
  await expect(createLiveAdapter().submitAnswer('s',0,ans,ctx)).rejects.toThrow('回执不匹配')
  expect(f).toHaveBeenCalledTimes(1)
})
