<script setup lang="ts">
import { computed } from 'vue'
import { Microphone, RefreshRight, VideoPause, VideoPlay } from '@element-plus/icons-vue'
import type { VoiceCapture } from '../../composables/useVoiceCapture'

const props = defineProps<{ capture: VoiceCapture; live?: boolean }>()
defineEmits<{ start: []; preview: []; fallback: []; discard: [] }>()
const playing = computed(() => ['starting', 'playing'].includes(props.capture.preview))
const status = {
  unavailable: '语音转写尚未接入。请试听后手动填写回答。',
  pending: '正在转写，请稍候…',
  failed: '转写失败，请手动填写回答。',
  ready: '转写完成，请核对并编辑下方文字。',
}
</script>

<template>
  <div class="voice">
    <div v-if="capture.active" class="row">
      <template v-if="capture.state === 'recording'">
        <span class="live">录音中 {{ capture.duration }}</span>
        <div v-if="capture.level != null" class="meter" role="meter" aria-label="麦克风输入音量"
          :aria-valuenow="capture.level" aria-valuemin="0" aria-valuemax="100">
          <i v-for="n in 15" :key="n" :style="{ height: (3 + capture.level * (1 - Math.abs(n - 8) / 10) * .23) + 'px' }"></i>
        </div>
        <span v-else>音量不可用</span>
        <button type="button" class="action" @click="capture.stop">停止录音</button>
      </template>
      <span v-else role="status">{{ capture.state === 'requesting' ? '等待麦克风授权…' : '正在准备试听…' }}</span>
      <button type="button" @click="capture.cancel">取消录音</button>
    </div>
    <template v-else-if="capture.state === 'ready'">
      <div class="row">
        <button type="button" @click="$emit('preview')">
          <VideoPause v-if="playing" /><VideoPlay v-else />
          {{ playing ? '暂停试听' : '试听录音' }}
        </button>
        <span>{{ capture.duration }}</span>
        <button type="button" @click="$emit('start')"><RefreshRight />重新录制</button>
        <button type="button" @click="capture.cancel(); $emit('discard')">取消录音</button>
      </div>
      <p v-if="capture.preview === 'error'" role="alert">试听失败，请重新录制或使用文字。</p>
      <p role="status">{{ live ? '可先试听，再决定是否上传转写。' : status[capture.transcription.status] + '仅提交确认后的文字。' }}</p>
    </template>
    <template v-else>
      <p v-if="capture.error" role="alert">{{ capture.error }}</p>
      <p v-else>{{ live ? '录音保留在本机，点「上传并转写」后才会发送。每段最多 120 秒。' : '录音仅供本地试听，不上传。语音转写尚未接入。' }}</p>
      <div class="row">
        <button type="button" class="action" @click="$emit('start')">
          <Microphone aria-hidden="true" />{{ capture.error ? '重试录音' : '开始录音' }}
        </button>
        <button v-if="capture.error" type="button" @click="$emit('fallback')">改用文字回答</button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.voice { font-size: 13px; color: var(--secondary); padding-block: 10px; }
.row, button, .meter { display: flex; align-items: center; justify-content: center; }
.row { gap: 4px 14px; flex-wrap: wrap; font-variant-numeric: tabular-nums; }
button { min-height: 40px; gap: 5px; font-size: 14px; font-weight: 550; }
button:hover { color: var(--accent-hover); }
svg { width: 17px; }
.action { padding-inline: 16px; border-radius: var(--pill); color: var(--accent); background: var(--brand-soft); }
.live { color: var(--text); font-weight: 600; }
.live::before { content: ''; display: inline-block; width: 8px; height: 8px; margin-right: 6px; border-radius: 50%; background: var(--accent); }
.meter { height: 28px; gap: 3px; }
i { width: 3px; background: var(--accent); border-radius: 3px; transition: height 100ms linear; }
p + .row { margin-top: 10px; }
.row + p { margin: 6px 0; }
@media (max-width: 600px) {
  .row { gap: 4px 10px; }
  .meter { gap: 2px; }
  i { width: 2px; }
  .action { padding-inline: 12px; }
  button { min-height: 44px; font-size: 13px; }
}
</style>
