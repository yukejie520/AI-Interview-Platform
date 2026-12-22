<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { RefreshRight } from '@element-plus/icons-vue'
const props = defineProps<{ id: string }>()
const stage = ref(4)
const root = ref<HTMLElement>()
let reduced: MediaQueryList | undefined
let timers: number[] = []
let frame = 0
function clear() { timers.forEach(window.clearTimeout); timers = [] }
function replay() {
  clear()
  stage.value = reduced?.matches ? 4 : 0
  if (!stage.value) for (const [i, ms] of [30, 660, 1260, 1850].entries()) {
    timers.push(window.setTimeout(() => { stage.value = i + 1 }, ms))
  }
}
function settle() { if (reduced?.matches) { clear(); stage.value = 4; reset() } }
function reset() {
  cancelAnimationFrame(frame)
  root.value?.style.removeProperty('--px')
  root.value?.style.removeProperty('--py')
}
function move(event: PointerEvent) {
  if (event.pointerType !== 'mouse' || reduced?.matches) return
  cancelAnimationFrame(frame)
  frame = requestAnimationFrame(() => {
    const host = root.value
    if (!host) return
    const b = host.getBoundingClientRect()
    host.style.setProperty('--px', ((event.clientX - b.left) / b.width * 6 - 3) + 'px')
    host.style.setProperty('--py', ((event.clientY - b.top) / b.height * 6 - 3) + 'px')
  })
}
onMounted(() => {
  reduced = matchMedia('(prefers-reduced-motion: reduce)')
  reduced.addEventListener('change', settle)
  replay()
})
onBeforeUnmount(() => { clear(); reset(); reduced?.removeEventListener('change', settle) })
</script>

<template>
  <figure ref="root" class="preview" :aria-labelledby="props.id" @pointermove="move" @pointerleave="reset">
    <div class="panel shell">
      <header class="top">
        <div><span class="dot" aria-hidden="true"></span><strong :id="props.id">Web 前端 · 模拟面试</strong></div>
        <span class="sample">流程示例</span>
      </header>
      <div class="window">
        <aside aria-label="示例面试进度"><p>第 03 题</p><strong>场景分析</strong><span>项目深挖</span><span>技术应用</span></aside>
        <div class="log">
          <div class="item" :class="{ pending: stage < 1 }">
            <span>面试官 · 场景分析</span>
            <p>搜索框快速输入时，较早的请求最后返回。如何避免显示过期结果？</p>
          </div>
          <div class="item answer" :class="{ pending: stage < 2 }">
            <span>示例回答</span><p>我会<mark :class="{ marked: stage >= 3 }">给每次请求编号</mark>，只渲染最新一次的结果。</p>
          </div>
          <div class="item" :class="{ pending: stage < 4 }">
            <span>预设追问</span><p>如果用户在请求期间清空了输入框，你还需要处理哪些状态？</p>
          </div>
        </div>
        <aside class="criteria" aria-label="示例考察重点"><p>本题考察</p><strong>技术正确性</strong><strong>逻辑严谨性</strong></aside>
      </div>
      <figcaption><span>预设内容，不分析回答</span><button class="text-link" type="button" @click="replay"><RefreshRight aria-hidden="true" />重播示例</button></figcaption>
    </div>
  </figure>
</template>
<style scoped>
.preview { margin: 0; min-width: 0; }
.shell { transform: translate(var(--px, 0),var(--py, 0)); transition: transform var(--ease); box-shadow: var(--preview-shadow); }
.top, figcaption { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding-inline: clamp(12px,2vw,22px); }
.top { min-height: 58px; border-bottom: 1px solid var(--border); font-size: 14px; }
.top > div { display: flex; align-items: center; gap: 9px; }
.dot { height: 8px; width: 8px; border-radius: 50%; background: var(--accent); }
.sample { color: var(--accent); background: var(--brand-soft); padding: 2px 8px; border-radius: var(--pill); white-space: nowrap; font-size: 12px; }
.window { display: grid; grid-template-columns: 76px minmax(0,1fr) 84px; }
aside { display: grid; align-content: start; gap: 8px; padding: 16px 9px; font-size: 11px; }
aside span { color: var(--secondary); }
.log { min-width: 0; padding: 12px; background: var(--bg); border-inline: 1px solid var(--border); display: grid; gap: 10px; }
.item { transition: transform var(--reveal),opacity var(--reveal); padding: 9px 11px; border-radius: var(--r-control); border: 1px solid var(--border); background: var(--surface); font-size: 13px; }
.item span { color: var(--accent); font-size: 11px; font-weight: 650; }
.item p { color: var(--text); margin-top: 2px; }
.item.pending { opacity: 0; transform: translateY(6px); }
.answer { width: 91%; margin-left: auto; }
mark { background: transparent; color: inherit; transition: color var(--ease), background-color var(--ease); }
.marked { background: var(--brand-soft); color: var(--accent); border-radius: 3px; }
figcaption { color: var(--secondary); font-size: 12px; border-top: 1px solid var(--border); }
figcaption button { font-size: 12px; }
@media(max-width:1050px) { .window { grid-template-columns: 64px minmax(0,1fr); } .criteria { display: none; } .log { border-right: 0; } }
@media(max-width:767px) { .window { display: block; } aside { display:none; } .log { border: 0; } }
@media(prefers-reduced-motion:reduce) { .shell,.item { transform: none; } .item.pending { opacity: 1; } }
</style>