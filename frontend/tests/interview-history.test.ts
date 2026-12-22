import { afterEach, expect, it, vi } from 'vitest'
import { readInterviewHistory } from '../src/api/history'

const item = {sessionId:'sess_hist_123',jobId:'java-backend',questionTypes:['project'], endedAt:1730000000000,
  endedEarly:true, teachingStatus:'partial', formalReportStatus:null}
const json = (data: unknown, status=200) => new Response(JSON.stringify(data), {status, headers:{'Content-Type':'application/json'}})
afterEach(()=>vi.unstubAllGlobals())

it('requests only summary history through a read with existing cookies and numeric pagination', async()=>{
  const fetch=vi.fn(async (_url:string,_init:RequestInit)=>json({items:[{...item, answer:'must not survive', score:99}],hasMore:true,nextOffset:20}))
  vi.stubGlobal('fetch',fetch)
  const page=await readInterviewHistory(10)
  expect(fetch).toHaveBeenCalledOnce()
  const [url, opts]=fetch.mock.calls[0]!
  expect(url).toBe('/api/v1/interviews?limit=10&offset=10')
  expect(opts).toMatchObject({method:'GET',credentials:'include'})
  expect(opts.body).toBeUndefined()
  expect(page.items).toEqual([item])
  expect(page.nextOffset).toBe(20)
})

it('does not create a new visitor after an authentication failure',async()=>{
  const fetch=vi.fn(async()=>json({code:'UNAUTHORIZED'},401))
  vi.stubGlobal('fetch',fetch)
  await expect(readInterviewHistory()).rejects.toMatchObject({status:401})
  expect(fetch).toHaveBeenCalledOnce()
})

it('keeps an unrecorded ending time explicitly unknown',async()=>{
  vi.stubGlobal('fetch',async()=>json({items:[{...item, endedAt:null}],hasMore:false,nextOffset:null}))
  expect((await readInterviewHistory()).items[0]?.endedAt).toBeNull()
})

it('rejects untrusted session IDs, duplicate rows, and circular pagination',async()=>{
  for (const result of [
    {items:[{...item,sessionId:'https://example.com'}],hasMore:false,nextOffset:null},
    {items:[item,item],hasMore:false,nextOffset:null},
    {items:[item],hasMore:true,nextOffset:10},
  ]) {
    vi.stubGlobal('fetch',async()=>json(result))
    await expect(readInterviewHistory(10)).rejects.toThrow()
  }
})
