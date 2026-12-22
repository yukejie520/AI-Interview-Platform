import { reactive, ref } from 'vue'
import type { PlaybackState } from '../types/interview'

export function useQuestionSpeech() {
  const state = ref<PlaybackState>('idle')
  const muted = ref(false)
  const error = ref('')
  const synth = window.speechSynthesis
  let utterance: SpeechSynthesisUtterance | undefined
  let timeout: number | undefined

  function stop() {
    window.clearTimeout(timeout)
    if (utterance) {
      utterance = undefined
      synth.cancel()
    }
    state.value = 'idle'
    error.value = ''
  }

  function fail(reason: string) {
    stop()
    error.value = reason
    state.value = 'error'
  }

  function play(question: string) {
    stop()
    if (!question || muted.value) return
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return fail('浏览器不支持播报，请阅读题目。')
    // 仅使用设备本地的中文语音，不调用外部语音服务。
    const voice = synth.getVoices().find(v => v.localService && /^zh[-_]CN/i.test(v.lang))
    if (!voice) return fail('本机中文语音暂不可用，请稍后重试或阅读题目。')
    const message = new SpeechSynthesisUtterance(question.replace(/```[\s\S]*?```/g, '代码请见屏幕。'))
    utterance = message
    message.lang = voice.lang
    message.voice = voice
    message.onstart = () => {
      if (utterance !== message) return
      window.clearTimeout(timeout)
      state.value = 'playing'
    }
    message.onpause = () => {
      if (utterance === message) state.value = 'paused'
    }
    message.onresume = () => {
      if (utterance === message) state.value = 'playing'
    }
    message.onend = () => {
      if (utterance !== message) return
      window.clearTimeout(timeout)
      state.value = 'ended'
      utterance = undefined
    }
    message.onerror = () => {
      if (utterance === message) fail('播报失败，请重试或阅读题目。')
    }
    state.value = 'starting'
    timeout = window.setTimeout(() => fail('播报启动超时，请重试。'), 6000)
    try {
      if (synth.paused) synth.resume()
      synth.speak(message)
    } catch {
      fail('播报失败，请阅读题目。')
    }
  }

  function togglePause() {
    if (!utterance) return
    // 暂停和恢复以原生事件为准，调用后同步读取 paused 可能仍是旧值。
    if (state.value === 'playing') synth.pause()
    else if (state.value === 'paused') synth.resume()
  }

  function toggleMute() {
    stop()
    muted.value = !muted.value
  }

  synth?.getVoices()
  return reactive({ state, muted, error, stop, play, togglePause, toggleMute })
}

export type QuestionSpeech = ReturnType<typeof useQuestionSpeech>
