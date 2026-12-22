<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ values: number[]; maximum: number }>()
const angles = Array.from({ length: 5 }, (_, i) => (i * Math.PI * 2 / 5 - Math.PI / 2))
function point(fraction: number, index: number) {
  const angle = angles[index]!
  return [145 + 78 * fraction * Math.cos(angle), 112 + 78 * fraction * Math.sin(angle)]
}
function ring(fraction: number) { return angles.map((_, i) => point(fraction, i).join(',')).join(' ') }
const polygon = computed(() => props.values.map((value, i) => point(value / props.maximum, i).join(',')).join(' '))
</script>

<template>
  <svg class="dimension-radar" data-radar viewBox="0 0 290 225" aria-hidden="true">
    <polygon v-for="ratio in [.25, .5, .75, 1]" :key="ratio" :points="ring(ratio)" class="grid" />
    <line v-for="(_, i) in angles" :key="i" x1="145" y1="112" :x2="point(1, i)[0]" :y2="point(1, i)[1]" />
    <polygon :points="polygon" class="shape" />
    <circle v-for="(value, i) in values" :key="i" :cx="point(value / maximum, i)[0]" :cy="point(value / maximum, i)[1]" r="3" />
    <text x="145" y="21">技术正确性</text><text x="259" y="86">知识掌握深度</text>
    <text x="215" y="199">逻辑严谨性</text><text x="75" y="199">岗位匹配度</text>
    <text x="31" y="86">沟通表达能力</text>
  </svg>
</template>
<style scoped>
.dimension-radar { width: 100%; max-width: 320px; height: auto; margin-inline: auto; }
.grid, line { stroke: var(--silver); fill: none; }
.shape { stroke: var(--accent); stroke-width: 2; fill: var(--accent); fill-opacity: .17; }
circle { fill: var(--accent); }
text { fill: var(--secondary); font-size: 10px; text-anchor: middle; }
</style>