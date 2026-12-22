<script setup lang="ts">
import { computed } from 'vue'
import { Bell, Headset, MuteNotification, RefreshRight, VideoPause, VideoPlay } from '@element-plus/icons-vue'
import type { QuestionSpeech } from '../../composables/useQuestionSpeech'

const props = defineProps<{ speech: QuestionSpeech; locked: boolean }>()
defineEmits<{ play: [] }>()
const active = computed(() => ['playing', 'paused', 'starting'].includes(props.speech.state))
const labels = {
  idle: '播报题目', starting: '正在启动', playing: '正在播报',
  paused: '已暂停', ended: '播报完毕', error: '重试播报',
}
</script>

<template>
  <div class="playback" role="group" aria-label="本机语音播报预设问题">
    <span v-if="active" role="status">{{ labels[speech.state] }}</span>
    <button v-else type="button" :disabled="locked || speech.muted" title="使用本机中文语音朗读当前预设题目"
      @click="$emit('play')">
      <Headset aria-hidden="true" />
      {{ speech.muted ? '已静音' : speech.state === 'ended' ? '重新播放' : labels[speech.state] }}
    </button>
    <template v-if="active">
      <button v-if="speech.state !== 'starting'" type="button" :title="speech.state === 'paused' ? '继续播放' : '暂停播放'"
        :aria-label="speech.state === 'paused' ? '继续播放' : '暂停播放'" @click="speech.togglePause">
        <VideoPlay v-if="speech.state === 'paused'" /><VideoPause v-else />
      </button>
      <button type="button" aria-label="停止播放" title="停止播放" @click="speech.stop"><span class="square"></span></button>
      <button type="button" aria-label="重新播放" title="重新播放" @click="$emit('play')"><RefreshRight /></button>
    </template>
    <button type="button" :aria-label="speech.muted ? '取消静音' : '静音播报'"
      :title="speech.muted ? '取消静音' : '静音播报'" @click="speech.toggleMute">
      <MuteNotification v-if="speech.muted" /><Bell v-else />
    </button>
    <span v-if="speech.error" role="status">{{ speech.error }}</span>
  </div>
</template>

<style scoped>
.playback, button { display: flex; align-items: center; justify-content: center; }
.playback { gap: 3px; color: var(--secondary); font-size: 13px; flex-wrap: wrap; }
button { gap: 6px; min-width: 34px; min-height: 36px; padding: 0 6px; border-radius: 10px; }
button:hover:enabled { color: var(--text); background: var(--hover); }
svg { width: 17px; }
.square { width: 11px; height: 11px; background: currentColor; border-radius: 2px; }
@media (pointer: coarse) { button { min-height: 42px; min-width: 42px; } }
</style>
