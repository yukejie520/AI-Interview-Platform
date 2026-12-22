import { describe, expect, it } from 'vitest'
import { checkedTeaching, teachingAxes, teachingInProgress, teachingKeys } from '../src/components/report/teaching'

const q = {questionId:'WEB_001',messageId:'answer-1',question:'示例问题',answer:'已确认回答',explanation:'针对回答的点评',referenceApproach:'参考方法',nextStep:'下次给一个反例'}
const raw = () => ({status:'ready',dimensions:teachingKeys.map((key,i)=>({key,score:i*18})),questions:[q]})
describe('教学反馈不是正式评价', () => {
  it('使用实际返回值，并保留真实的零', () => {expect(teachingAxes(checkedTeaching(raw())!).map(x=>x.score)).toEqual([0,18,36,54,72])})
  it('缺失、越界或重复维度不能按零分或满分展示', () => {
    const v=raw();v.dimensions.splice(0,1);v.dimensions[0]!.score=104;v.dimensions.push(v.dimensions[1]!)
    expect(teachingAxes(checkedTeaching(v)!).map(x=>x.score)).toEqual([null,null,null,54,72])
  })
  it('空作答、重复原话ID或缺少参考方法的响应不显示为成功',()=>{
    for (const qs of [[],[q,q],[{...q,referenceApproach:''}]]) expect(checkedTeaching({...raw(),questions:qs})?.status).toBe('unavailable')
  })
  it('不授权/生成中忽略夹带的教师分和假评价，除非服务端允许，不呈现重试',()=>{
    for (const status of ['pending','unavailable']) {
      const t=checkedTeaching({...raw(),status,reason:'NOT_AUTHORIZED'})!
      expect(t.dimensions).toEqual([]);expect(t.questions).toEqual([]);expect(t.canRetry).toBe(false)
    }
  })
})

describe('incremental feedback', () => {
  const q2 = {...q,messageId:'answer-2'}
  const parts = {phase:'running',dimensions:'pending',questions:[
    {messageId:'answer-1',status:'ready'},{messageId:'answer-2',status:'pending'},
  ],retryUsed:false,failedCount:0,maxCallsPerPhase:3}
  it('displays independently completed answers and keeps polling even when status is ready',()=>{
    const t=checkedTeaching({...raw(),parts,questions:[q,q2],canRetry:true})!
    expect(t.status).toBe('ready')
    expect(t.questions).toEqual([q])
    expect(t.dimensions).toEqual([])
    expect(teachingInProgress(t)).toBe(true)
    expect(t.canRetry).toBe(false)
  })
  it('retains valid completed output when one question fails and the user can retry',()=>{
    const t=checkedTeaching({...raw(),canRetry:true,questions:[q,q2],parts:{...parts,phase:'finished',dimensions:'partial',
      questions:[parts.questions[0],{messageId:'answer-2',status:'failed'}],failedCount:1},
      dimensions:[{key:teachingKeys[0],score:78},{key:teachingKeys[3],score:50}]})!
    expect(t.questions).toEqual([q])
    expect(teachingAxes(t).map(axis=>axis.score)).toEqual([78,null,null,50,null])
    expect(teachingInProgress(t)).toBe(false)
    expect(t.canRetry).toBe(true)
  })
  it('retains successful per-question feedback on manual retry but hides a consumed reattempt',()=>{
    const t=checkedTeaching({...raw(),canRetry:true,parts:{...parts,retryUsed:true,phase:'finished',dimensions:'ready'}})!
    expect(t.questions).toEqual([q])
    expect(teachingAxes(t).map(axis=>axis.score)).toEqual([0,18,36,54,72])
    expect(t.canRetry).toBe(false)
  })
  it('does not show revoked data or accept fabricated duplicate parts',()=>{
    const denied=checkedTeaching({...raw(),reason:'AUTHORITY_CHANGED',parts,canRetry:true})!
    expect(denied.questions).toEqual([])
    expect(denied.canRetry).toBe(false)
    const duplicate=checkedTeaching({...raw(),parts:{...parts,dimensions:'partial'},questions:[q,{...q,referenceApproach:''}]})!
    expect(duplicate.questions).toEqual([])
  })
})

it('keeps a real zero distinct from unknown axes before and after missing-axis repair',()=>{
  const partial={phase:'finished',dimensions:'partial',questions:[{messageId:q.messageId,status:'ready'}],
    retryUsed:false,failedCount:1,maxCallsPerPhase:2,scoreProtocol:'axis-map-v1',retryScope:'dimensions',
    missingDimensionKeys:[teachingKeys[1],teachingKeys[3],teachingKeys[4]]}
  const initial=checkedTeaching({status:'ready',parts:partial,canRetry:true,questions:[q],
    dimensions:[{key:teachingKeys[0],score:0},{key:teachingKeys[1],score:98},{key:teachingKeys[2],score:62}]})!
  expect(teachingAxes(initial).map(axis=>axis.score)).toEqual([0,null,62,null,null])
  expect(initial.canRetry).toBe(true)
  expect(initial.parts?.retryScope).toBe('dimensions')
  const repaired=checkedTeaching({status:'ready',parts:{...partial,dimensions:'ready',retryUsed:true,failedCount:0,missingDimensionKeys:[],retryScope:null},
    questions:[q],dimensions:teachingKeys.map((key,i)=>({key,score:[0,70,62,80,72][i]}))})!
  expect(teachingAxes(repaired).map(axis=>axis.score)).toEqual([0,70,62,80,72])
  expect(repaired.canRetry).toBe(false)
})
