<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useInterviewStore } from '../../stores/interview'
import type { VoiceCapture } from '../../composables/useVoiceCapture'
import VoiceControls from './VoiceControls.vue'
import { forgetJob, resumeJob, runTranscription, type TurnRef, type ReadyTranscript } from '../../api/interview/liveVoice'
import { toPcmWave } from '../../api/interview/pcmWave'

const props=defineProps<{capture:VoiceCapture; locked:boolean; practice?:boolean}>()
const emit=defineEmits<{fallback:[]; silence:[]}>()
const store=useInterviewStore()
const scope=computed<TurnRef | null>(()=>{const s=store.snapshot
  return s && s.currentQuestionId && s.version!==undefined && !s.endedAt
    ? {id:s.id,questionId:s.currentQuestionId,turn:s.turn,expectedVersion:s.version}:null})
const ready=ref<ReadyTranscript>(), busy=ref(false), phase=ref(''), error=ref(''), resumable=ref(false)
let ctrl:AbortController|undefined, job:ReturnType<typeof resumeJob>|undefined, localId='', wave:Blob|undefined
watch(()=>JSON.stringify(scope.value),()=>{ctrl?.abort();ctrl=undefined;busy.value=false;wave=undefined;localId=''
  ready.value=undefined;error.value='';phase.value='';job=scope.value?resumeJob(scope.value):undefined;resumable.value=!!job?.audioId
},{immediate:true})
onBeforeUnmount(()=>ctrl?.abort())
function record(){if(!scope.value || props.locked || busy.value)return
  if ((resumable.value || ready.value) && !window.confirm('重新录制会放弃这次转写。继续吗？'))return
  forgetJob(scope.value);job=resumeJob(scope.value);resumable.value=false;ready.value=undefined;error.value='';phase.value=''
  wave=undefined;localId='';emit('silence');void props.capture.start()
}
function discard(){if(scope.value)forgetJob(scope.value)
  job=scope.value?resumeJob(scope.value):undefined;resumable.value=false;ready.value=undefined;error.value='';phase.value='';wave=undefined;localId=''}
async function transcribe(){const s=scope.value
  if(!s || busy.value || props.locked || !store.capabilities.supportsAsr)return
  if(!job?.audioId && !props.capture.getRecording())return
  if(!job?.audioId && !window.confirm('将本段录音发送给已配置的语音识别服务？识别完成后仍需你核对并提交。'))return
  const a=new AbortController();ctrl?.abort();ctrl=a;busy.value=true;error.value=''
  try{
    job ??= resumeJob(s)
    if(!job.audioId && (!wave || localId!==props.capture.audio?.id)){
      phase.value='正在准备录音…';wave=await toPcmWave(props.capture.getRecording()!);localId=props.capture.audio!.id
    }
    if(a.signal.aborted)return
    const result=await runTranscription(s,job,wave,props.capture.audio?.durationMs ?? 0,a.signal,t=>phase.value=t)
    if(a.signal.aborted)return
    ready.value=result
    if(!store.draft.trim() || window.confirm('用识别结果替换当前文字草稿吗？'))store.draft=result.text
    phase.value='转写完成，核对或编辑文字后再提交。'
  }catch(e){if(!a.signal.aborted){error.value=e instanceof Error?e.message:'识别失败';phase.value=''}}
  finally{if(ctrl===a){resumable.value=!!job?.audioId;busy.value=false}}
}
async function submit(){const s=scope.value,t=ready.value
  if (!s || !t || props.locked || busy.value || !store.draft.trim())return
  await store.act('answer',{modality:'voice',audio:{id:t.audioId,mimeType:'audio/wav',durationMs:props.capture.audio?.durationMs??0},
    transcription:{status:'ready',text:t.text},voiceProof:{taskId:t.taskId,revision:t.revision,sessionId:s.id,questionId:s.questionId,turn:s.turn,expectedVersion:s.expectedVersion},
    originalText:t.text,finalText:store.draft.trim()})
  if(store.pendingSync || store.snapshot?.turn!==s.turn || store.snapshot?.endedAt)forgetJob(s)
}
</script>
<template>
  <div class="live-voice">
    <fieldset :disabled="locked || busy"><VoiceControls :capture="capture" live @discard="discard" @start="record" @preview="emit('silence');capture.listen()" @fallback="emit('fallback')" /></fieldset>
    <button v-if="!ready && (capture.audio || resumable)" type="button" class="btn" :disabled="busy || locked" @click="transcribe">
      {{ resumable ? '查询本题转写' : '上传并转写' }}
    </button>
    <p role="status" aria-live="polite">{{ phase }}</p>
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="emit('fallback')">改用文字回答</button></p>
    <template v-if="ready"><label>核对回答<textarea v-model="store.draft" :readonly="locked" rows="3" aria-label="核对并编辑语音回答" /></label>
      <button class="btn primary" type="button" :data-testid="practice ? 'practice-voice-submit' : undefined" :disabled="locked || busy || !store.draft.trim()" @click="submit">{{ practice ? '提交并确认回答' : '确认并提交语音回答' }}</button>
    </template>
  </div>
</template>
<style scoped>
.live-voice{padding:.4rem 0;color:var(--text)}fieldset{padding:0;border:0;min-width:0}p,label{font-size:.85rem}
textarea{display:block;width:100%;resize:vertical;background:var(--surface);color:var(--text);border:1px solid var(--silver);border-radius:.6rem;padding:.55rem;margin:.3rem 0}
</style>
