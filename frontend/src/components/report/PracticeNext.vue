<script setup lang="ts">
import type { Practice } from './presentation'
defineProps<{ practice: Practice }>()
</script>
<template>
  <section class="panel report-section" data-practice>
    <p class="report-kicker">NEXT PRACTICE</p>
    <h2>下一练</h2><h3>{{ practice.action }}</h3><p>{{ practice.rationale }}</p>
    <p class="check"><strong>练习验收：</strong>{{ practice.check }}</p>
  </section>
</template>
<style scoped>
h3 { font-size: 17px; margin: 12px 0 4px; }
.check { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 12px; }
</style>