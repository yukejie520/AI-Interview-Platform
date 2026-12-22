<script setup lang="ts">
import { ref } from 'vue'
import { ArrowDown, Right } from '@element-plus/icons-vue'
import InteractiveText from '../components/home/InteractiveText.vue'
import PointerFrame from '../components/home/PointerFrame.vue'
import WorkspacePreview from '../components/home/WorkspacePreview.vue'
import { useLandingMotion } from '../composables/useLandingMotion'
import { jobs } from '../stores/jobs'

const root = ref<HTMLElement>()
const { current } = useLandingMotion(root)
const title = '面试，不止于回答。'

const chapters = [
  { id: 'practice', label: '模拟问答' },
  { id: 'follow-up', label: '原话追问' },
  { id: 'evidence', label: '评估依据' },
  { id: 'growth', label: '成长建议' },
]
const dimensions = ['技术正确性', '知识掌握深度', '逻辑严谨性', '岗位匹配度', '沟通表达能力']
</script>

<template>
  <div ref="root" class="landing">
    <section class="hero" aria-labelledby="hero-title">
      <div class="hero-copy">
        <p class="eyebrow">ZHIMIAN <span></span> 知面</p>
        <h1 id="hero-title" :aria-label="title"><InteractiveText :text="title" :lines="['面试，', '不止于回答。']" emphasis="不止于回答。" :strength="5" /></h1>
        <p class="tagline"><span class="quiet-text">让能力被看见，让成长有依据。</span></p>
        <p class="summary">从一道岗位题出发，练习如何讲清思路，再看看下一步可以怎么改进。</p>
        <div class="actions">
          <RouterLink to="/jobs" class="btn primary">选择练习岗位 <Right aria-hidden="true" /></RouterLink>
          <a href="#practice" class="btn">看一次问答 <ArrowDown aria-hidden="true" /></a>
        </div>
      </div>
      <a class="explore text-link" href="#practice">向下探索 <ArrowDown aria-hidden="true" /></a>
      <div class="hero-demo"><WorkspacePreview id="hero-preview" /></div>
    </section>

    <nav class="chapters" aria-label="首页章节">
      <a v-for="step in chapters" :key="step.id" :href="'#' + step.id"
        :aria-current="current === step.id ? 'location' : undefined">{{ step.label }}</a>
    </nav>

    <section id="practice" class="story" data-chapter tabindex="-1" aria-labelledby="practice-heading">
      <header class="copy">
        <p class="eyebrow">01 / 模拟问答</p>
        <h2 id="practice-heading" aria-label="从一道岗位题开始。"><InteractiveText text="从一道岗位题开始。" /></h2>
        <p>搜索框快速输入时，旧请求却最后返回。你会怎样避免把过期结果显示给用户？</p>
      </header>
      <PointerFrame>
        <div class="panel visual practice-card">
          <p class="sample">作答示例</p>
          <h3>先把你的解决思路说完整。</h3>
          <blockquote>我会给每次请求编号，只渲染最新一次的结果。</blockquote>
          <p>正式面试支持文字作答；开通语音后，录音可转写并在确认前编辑。</p>
        </div>
      </PointerFrame>
    </section>

    <section id="follow-up" class="story" data-chapter tabindex="-1" aria-labelledby="follow-heading">
      <header class="copy">
        <p class="eyebrow">02 / 原话追问</p>
        <h2 id="follow-heading" aria-label="沿着你的回答，问深一步。"><InteractiveText text="沿着你的回答，问深一步。" /></h2>
        <p>追问设计从回答中引用具体说法，让下一问有明确的来处。</p>
      </header>
      <PointerFrame>
        <div class="panel visual">
          <p class="sample">动态追问 · 设计示意</p>
          <blockquote>你提到「<mark>给每次请求编号</mark>」。如果用户清空输入框，旧编号怎样失效？</blockquote>
          <p>这是一段追问示例。实际追问以你提交的回答和模型核验结果为准。</p>
        </div>
      </PointerFrame>
    </section>

    <section id="evidence" class="story" data-chapter tabindex="-1" aria-labelledby="evidence-heading">
      <header class="copy">
        <p class="eyebrow">03 / 评估依据</p>
        <h2 id="evidence-heading" aria-label="先看回答依据，再看能力维度。"><InteractiveText text="先看回答依据，再看能力维度。" /></h2>
        <p>这个回答说明了如何筛掉旧结果，但还没有交代清空输入时如何让旧请求失效。</p>
      </header>
      <PointerFrame>
        <div class="panel visual">
          <p class="sample">五维评估 · 设计示意</p>
          <ul class="dimensions">
            <li v-for="(name, i) in dimensions" :key="name" :class="{ relevant: i === 0 || i === 2 }">
              {{ name }}<span v-if="i === 0 || i === 2">与本题相关</span>
            </li>
          </ul>
          <p>仅标示本题关联维度，不生成评分或报告。</p>
        </div>
      </PointerFrame>
    </section>

    <section id="growth" class="story" data-chapter tabindex="-1" aria-labelledby="growth-heading">
      <header class="copy">
        <p class="eyebrow">04 / 成长建议</p>
        <h2 id="growth-heading" aria-label="把不足变成下一次练习。"><InteractiveText text="把不足变成下一次练习。" /></h2>
        <p>改进建议应该能照着做，也能亲手验证。</p>
      </header>
      <PointerFrame>
        <div class="panel visual">
          <p class="sample">示例建议 · 非个性化报告</p>
          <ol class="advice">
            <li>清空输入时也递增编号，同时清空结果列表。</li>
            <li>模拟一个旧请求延迟返回，验证空列表不会被覆盖。</li>
          </ol>
        </div>
      </PointerFrame>
    </section>

    <footer class="closing panel">
      <p class="eyebrow">下一步</p>
      <h2 aria-label="选择你的练习方向。"><InteractiveText text="选择你的练习方向。" /></h2>
      <div class="actions">
        <RouterLink to="/jobs" class="btn primary">选择练习岗位 <Right aria-hidden="true" /></RouterLink>
        <div class="roles" role="group" aria-labelledby="roles-heading"><h2 id="roles-heading" aria-label="练习岗位"><InteractiveText text="练习岗位" /></h2><div class="role-links"><RouterLink v-for="job in jobs" :key="job.id" class="text-link" :to="{ name: 'prepare', params: { jobId: job.id } }">
          <span class="quiet-text">{{ job.name }}</span> <Right aria-hidden="true" />
        </RouterLink></div></div>
      </div>
      <p>面试结束后，可从 <RouterLink class="text-link" :to="{ name: 'interview-history' }">面试记录</RouterLink> 查看本场复盘。</p>
      <p>知面 · ZHIMIAN ｜ 智能模拟面试与能力提升平台</p>
    </footer>
  </div>
</template>

<style scoped>
.hero { position: relative; isolation: isolate; min-height: min(680px, calc(100svh - 72px)); padding-block: clamp(52px, 8vw, 116px) 28px; display: grid; grid-template-columns: minmax(0, 44fr) minmax(0, 56fr); gap: 28px; align-items: center; }
.hero-demo { grid-column: 2; grid-row: 1; }
.hero::before { content: ''; position: absolute; inset: 0 -2%; z-index: -1; pointer-events: none; background: radial-gradient(ellipse at 67% 44%, var(--brand-glow), transparent 65%); }
.eyebrow { color: var(--accent); font-size: 12px; font-weight: 700; letter-spacing: .14em; }
.eyebrow span { display: inline-block; width: 14px; height: 1px; background: currentColor; margin: 0 6px 4px; }
h1 { margin-block: 16px; font-size: clamp(44px, 5.2vw, 76px); font-weight: 700; line-height: 1.08; letter-spacing: -.045em; }
.tagline { color: var(--text); font-size: clamp(17px,1.55vw,22px); font-weight: 620; }
.summary { margin-top: 12px; max-width: 27em; }
.actions { display:flex; flex-wrap:wrap; align-items:center; gap: 10px; margin-top: 22px; }
.explore { grid-column: 1 / -1; justify-self: center; color: var(--accent); }
.chapters { display: flex; justify-content: center; gap: clamp(8px, 3vw, 48px); border-block: 1px solid var(--border); }
.chapters a { position:relative; padding: 14px 6px; color: var(--secondary); font-size: clamp(12px,2vw,15px); transition: color var(--ease); }
.chapters a::after { content:''; position:absolute; inset:auto 6px -1px; height:2px; background:var(--accent); transform:scaleX(0); transition:transform var(--card-ease); }
.chapters a:is(:hover,:focus-visible,[aria-current]) { color: var(--accent); }
.chapters a[aria-current]::after { transform:scaleX(1); }
.story { scroll-margin-top: 96px; min-height: clamp(340px,56vh,520px); display: grid; grid-template-columns: minmax(0,2fr) minmax(0,3fr); gap: clamp(24px, 6vw, 80px); align-items: center; padding-block: 48px; border-bottom: 1px solid var(--border); }
.story h2,.closing h2 { font-size: clamp(26px,3.2vw,46px); margin-block: 10px 14px; text-wrap: balance; }
.copy > p:last-child { max-width: 27em; }
.visual { padding: clamp(18px,3vw,34px); }
.visual > p:last-child { margin-top: 12px; font-size: 14px; }
.sample { color: var(--accent); font-weight: 650; font-size: 13px; margin-bottom: 12px; }
blockquote { border-inline-start: 2px solid var(--accent); margin: 16px 0; padding-left: 16px; color: var(--text); font-size: clamp(17px,2vw,23px); }
blockquote mark { background: var(--brand-soft); color: var(--accent); }
.dimensions { display: grid; gap: 8px; padding: 0; list-style: none; }
.dimensions li { display:flex; flex-wrap:wrap; justify-content:space-between; gap: 6px; padding: 7px 10px; border: 1px solid var(--border); border-radius: var(--r-control); }
.dimensions .relevant { background: var(--brand-soft); color: var(--accent); }
.dimensions span { font-size: 12px; align-self:center; }
.advice { padding-inline-start: 21px; }
.advice li + li { margin-top: 12px; }
.closing { margin-top: var(--s7); text-align:center; padding: clamp(18px,5vw,50px); }
.closing .actions { justify-content:center; margin-bottom: 22px; }
.closing > p:not(.eyebrow) { font-size: 13px; }
.roles { display:flex; gap:8px 12px; align-items:center; flex-wrap:wrap; justify-content:center; }
.roles h2 { font-size:15px; margin:0; }
.role-links { display:inline-flex; flex-wrap:wrap; gap:16px; }
@media (hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference) {
  .quiet-text, blockquote mark { transition:color var(--ease), text-shadow var(--ease); }
  .quiet-text:hover, blockquote mark:hover { color:var(--accent-hover); text-shadow:0 3px 10px var(--brand-glow); }
}
@media (prefers-reduced-motion: no-preference) {
  .hero-copy,.hero-demo { animation: enter var(--reveal) both; }
  .hero-demo { animation-delay: 80ms; }
  .story.entered .copy { animation: enter var(--reveal) both; }
  .story.entered .visual { animation: enter var(--reveal) 60ms both; }
  .visual { transform: translateY(calc(6px * var(--progress, 0))); }
  @keyframes enter { from { opacity: .25; translate: 0 9px; } to { opacity: 1; translate: 0 0; } }

  :global(html:has(.landing)) { scroll-behavior: smooth; }
}
@media(max-width:1023px) { h1 { font-size: clamp(35px,5.6vw,58px); } .hero { gap: 18px; } }
@media(max-width:767px) {
  .hero,.story { grid-template-columns:1fr; min-height:initial; }
  .hero { padding-top: 36px; }
  .hero-demo { grid-column: 1; grid-row: 3; }
  .explore { grid-row: 2; justify-self: start; min-height: 30px; }
  h1 { font-size: clamp(40px,10vw,64px); }
  .story { gap:18px; padding-block:34px; scroll-margin-top: 76px; }
  .actions .btn { padding-inline: 15px; }
}
</style>