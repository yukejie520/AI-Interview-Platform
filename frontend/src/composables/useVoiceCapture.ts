import { computed, reactive, ref, shallowRef } from 'vue'
import type { AudioResource, PlaybackState, RecordingState, Transcription } from '../types/interview'

const formats = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/webm']
const failures: Record<string, string> = {
  NotAllowedError: '麦克风权限未获允许，请在浏览器的网站设置中允许访问。',
  NotFoundError: '没有找到可用的麦克风。',
  NotReadableError: '麦克风无法读取，请检查设备连接或占用情况。',
  NotSupportedError: '此浏览器不支持当前录音格式。',
}

// 只接受可选的识别函数。当前演示不提供实现，不上传录音。
export function useVoiceCapture(transcribe?: (blob: Blob, signal: AbortSignal) => Promise<string>) {
  const state = ref<RecordingState>('idle')
  const preview = ref<PlaybackState>('idle')
  const transcription = shallowRef<Transcription>({ status: 'unavailable', text: null })
  const audio = shallowRef<AudioResource>()
  const elapsed = ref(0)
  const level = ref<number>()
  const error = ref('')
  const active = computed(() => ['requesting', 'recording', 'stopping'].includes(state.value))
  const duration = computed(() => {
    const seconds = Math.floor(elapsed.value / 1000)
    return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':')
  })
  let sequence = 0
  let stream: MediaStream | undefined
  let recorder: MediaRecorder | undefined
  let context: AudioContext | undefined
  let timer: number | undefined
  let player: HTMLAudioElement | undefined
  let task: AbortController | undefined
  let started = 0
  let recordingBlob: Blob | undefined

  function releaseInput() {
    window.clearInterval(timer)
    level.value = undefined
    if (recorder?.state === 'recording') recorder.stop()
    recorder = undefined
    stream?.getTracks().forEach(track => track.stop())
    stream = undefined
    void context?.close().catch(() => {})
    context = undefined
  }

  function pausePreview() {
    player?.pause()
  }

  function cancel() {
    sequence++
    task?.abort()
    task = undefined
    releaseInput()
    if (player) {
      const url = player.src
      player.pause()
      player.removeAttribute('src')
      player.load()
      URL.revokeObjectURL(url)
      player = undefined
    }
    recordingBlob = undefined
    audio.value = undefined
    transcription.value = { status: 'unavailable', text: null }
    state.value = 'idle'
    preview.value = 'idle'
    elapsed.value = 0
    error.value = ''
  }

  function fail(reason: string) {
    cancel()
    state.value = 'error'
    error.value = reason
  }

  function monitor(input: MediaStream) {
    // 分析器不连接扬声器，避免回授。计时独立于音量采样。
    let sample: (() => number | undefined) | undefined
    try {
      const ctx = new AudioContext()
      context = ctx
      void ctx.resume().catch(() => {})
      const analyser = ctx.createAnalyser()
      ctx.createMediaStreamSource(input).connect(analyser)
      const values = new Float32Array(analyser.fftSize)
      sample = () => {
        if (ctx.state !== 'running') return
        analyser.getFloatTimeDomainData(values)
        const rms = Math.sqrt(values.reduce((sum, v) => sum + v * v, 0) / values.length)
        return Math.min(100, Math.round(rms * 400))
      }
    } catch {
      // 即使没有 Web Audio，仍可使用 MediaRecorder。
    }
    timer = window.setInterval(() => {
      elapsed.value = performance.now() - started
      level.value = sample?.()
    }, 100)
  }

  async function prepare(blob: Blob, token: number) {
    if (!blob.size) return fail('没有采集到音频，请重新录制。')
    recordingBlob = blob
    audio.value = { id: 'local-' + Date.now() + '-' + token, mimeType: blob.type, durationMs: Math.round(elapsed.value) }
    const sound = new Audio()
    player = sound
    const update = (next: PlaybackState) => {
      if (token === sequence) preview.value = next
    }
    sound.onplaying = () => update('playing')
    sound.onpause = () => update(sound.ended ? 'ended' : 'paused')
    sound.onended = () => update('ended')
    sound.onerror = () => update('error')
    sound.src = URL.createObjectURL(blob)
    state.value = 'ready'
    if (!transcribe) return
    task = new AbortController()
    transcription.value = { status: 'pending', text: null }
    try {
      const text = await transcribe(blob, task.signal)
      if (token === sequence) transcription.value = text.trim()
        ? { status: 'ready', text } : { status: 'failed', text: null }
    } catch {
      if (token === sequence) transcription.value = { status: 'failed', text: null }
    }
  }

  async function listen() {
    const sound = player
    if (!sound) return
    if (!sound.paused) return pausePreview()
    preview.value = 'starting'
    try {
      await sound.play()
    } catch {
      if (sound === player) preview.value = 'error'
    }
  }

  async function start() {
    if (active.value) return
    cancel()
    if (!window.isSecureContext) return fail('麦克风需要 HTTPS 或本机访问。')
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      return fail('当前浏览器不支持录音。')
    }
    state.value = 'requesting'
    const token = sequence
    try {
      const input = await navigator.mediaDevices.getUserMedia({ audio: true })
      // 用户可能在浏览器权限框仍打开时取消、换题或离开。
      if (token !== sequence) {
        input.getTracks().forEach(track => track.stop())
        return
      }
      stream = input
      const mimeType = formats.find(type => MediaRecorder.isTypeSupported?.(type))
      const rec = new MediaRecorder(input, mimeType ? { mimeType } : undefined)
      recorder = rec
      const chunks: Blob[] = []
      rec.ondataavailable = event => {
        if (event.data.size && token === sequence) chunks.push(event.data)
      }
      rec.onerror = () => {
        if (token === sequence) fail('录音中断，请检查设备并重试。')
      }
      rec.onstop = () => {
        if (token !== sequence) return
        if (state.value !== 'stopping') return fail('录音意外停止，请重新录制。')
        const blob = new Blob(chunks, { type: chunks[0]?.type || rec.mimeType })
        void prepare(blob, token)
      }
      input.getAudioTracks().forEach(track => {
        track.onended = () => {
          if (token === sequence && state.value === 'recording') fail('麦克风已断开。')
        }
      })
      rec.start()
      started = performance.now()
      state.value = 'recording'
      monitor(input)
    } catch (e) {
      if (token === sequence) fail(failures[e instanceof Error ? e.name : ''] ?? '无法开始录音，请检查浏览器和设备。')
    }
  }

  function stop() {
    if (state.value !== 'recording') return
    elapsed.value = performance.now() - started
    state.value = 'stopping'
    releaseInput()
  }

  return reactive({ state, active, error, preview, transcription, audio, duration, level,
    getRecording: () => recordingBlob, start, stop, cancel, listen, pausePreview })
}

export type VoiceCapture = ReturnType<typeof useVoiceCapture>
