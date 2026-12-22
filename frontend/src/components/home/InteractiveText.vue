<script setup lang="ts">
import { computed } from 'vue'
const p = withDefaults(defineProps<{text:string; lines?:string[]; emphasis?:string; strength?:number; neighbors?:0|1|2; duration?:number}>(), {strength:4,neighbors:1,duration:200})
const groups = computed(() => (p.lines?.join('') === p.text ? p.lines : [p.text]).map(line => ({
  chars:[...new Intl.Segmenter().segment(line)].map(x=>x.segment),
  accent:!!p.emphasis && line.includes(p.emphasis),
  start:p.emphasis ? line.indexOf(p.emphasis) : -1,
})))
</script>
<template>
  <span class="interactive-text" :data-neighbors="neighbors" :style="{'--lift': strength+'px','--glyph-duration':duration+'ms'}"><span
    v-for="(group,i) in groups" :key="i" class="glyph-line" :class="{'forced-line':groups.length>1}"><span
      v-for="(char,j) in group.chars" :key="j" class="glyph-slot" :class="{'is-space':/^\s+$/u.test(char),'is-emphasized':group.accent && j>=group.start && j<group.start+(emphasis?.length??0)}"><span class="glyph">{{ char }}</span></span></span></span>
</template>
<style scoped>
.forced-line {display:block;white-space:nowrap}
.glyph-slot,.glyph {display:inline-block}
.glyph {pointer-events:none}
.is-space {white-space:pre}
.is-emphasized {color:var(--accent)}
@media (hover:hover) and (pointer:fine) and (prefers-reduced-motion:no-preference) {
  .glyph {transition:transform var(--glyph-duration) cubic-bezier(.22,.61,.36,1),color var(--glyph-duration) ease-out}
  .glyph-slot:not(.is-space):hover > .glyph {transform:translateY(calc(-1 * var(--lift)));color:var(--accent-hover);text-shadow:0 4px 14px var(--brand-glow)}
  .interactive-text:not([data-neighbors="0"]) :is(.glyph-slot:has(+ .glyph-slot:not(.is-space):hover),.glyph-slot:not(.is-space):hover + .glyph-slot):not(.is-space) > .glyph {transform:translateY(calc(-.4 * var(--lift)))}
  .interactive-text[data-neighbors="2"] :is(.glyph-slot:has(+ .glyph-slot + .glyph-slot:not(.is-space):hover),.glyph-slot:not(.is-space):hover + .glyph-slot + .glyph-slot):not(.is-space) > .glyph {transform:translateY(calc(-.2 * var(--lift)))}
}
</style>