import { afterEach, expect, it, vi } from 'vitest'
import { createPractice, PRACTICE_QUESTION_TYPES, PRACTICE_RUBRIC_VERSION } from '../src/api/assessment'
import { createLiveAdapter, mapSnapshot } from '../src/api/interview/live'

const json = (value: unknown) => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}})
afterEach(() => vi.unstubAllGlobals())

it('creates the selected question types via the consent-bound practice endpoint', async () => {
  const fetch = vi.fn(async () => json({id:'session'}))
  vi.stubGlobal('fetch', fetch)
  await createPractice('web-frontend', ['project', 'scenario'], 'same-intent')
  expect(fetch).toHaveBeenCalledTimes(1)
  const [url, opts] = fetch.mock.calls[0] as unknown as [string, RequestInit]
  expect(url).toBe('/api/v1/assessment/practice')
  expect(new Headers(opts.headers).get('Idempotency-Key')).toBe('same-intent')
  expect(JSON.parse(String(opts.body))).toEqual({
    jobId:'web-frontend',allowProvider:true,allowTeaching:true,teachingPartsConsent:true,practiceScoreProtocol:'axis-map-v1',practiceMaterialsVersion:'role-rag-v1',questionTypes:['project','scenario'],
  })
  expect(PRACTICE_QUESTION_TYPES).toEqual(['technical','project','scenario','behavior'])
})

it('reads the session mode only from server rubric version, not the route hint', () => {
  expect(mapSnapshot({id:'s',jobId:'java-backend',startedAt:1,rubricVersion:PRACTICE_RUBRIC_VERSION}).rubricVersion).toBe('practice-model-v1')
  expect(mapSnapshot({id:'s',jobId:'java-backend',startedAt:1,rubricVersion:'v1.2.1'}).rubricVersion).toBe('v1.2.1')
  expect(mapSnapshot({id:'s',jobId:'java-backend',startedAt:1}).rubricVersion).toBeUndefined()
})

it('confirms in the same C1 payload and keeps the key and confirmation on uncertain replay', async () => {
  const sent:{url:string;key:string|null;body:string}[]=[]
  vi.stubGlobal('fetch',async(url:string,opts:RequestInit)=>{
    sent.push({url,key:new Headers(opts.headers).get('Idempotency-Key'),body:String(opts.body)})
    if(sent.length===1)throw new TypeError('lost response')
    return json({messageId:'msg',generationId:'gen'})
  })
  const adapter=createLiveAdapter()
  const answer={modality:'text' as const,originalText:'my actual draft',finalText:'my actual draft'}
  const ctx={questionId:'WEB_008',expectedVersion:7,idempotencyKey:'same-C1',confirmForTeaching:true as const}
  await expect(adapter.submitAnswer('s',3,answer,ctx)).rejects.toThrow()
  await adapter.submitAnswer('s',3,answer,ctx)
  expect(sent).toHaveLength(2)
  expect(sent[0]).toEqual(sent[1])
  expect(sent[0]!.url).toBe('/api/v1/interviews/s/answers')
  expect(JSON.parse(sent[0]!.body)).toMatchObject({turn:3,questionId:'WEB_008',expectedVersion:7,confirmForTeaching:true})
  await adapter.submitAnswer('historic',3,answer,{questionId:'WEB_001',expectedVersion:7,idempotencyKey:'historic'})
  expect(JSON.parse(sent[2]!.body)).not.toHaveProperty('confirmForTeaching')
})
