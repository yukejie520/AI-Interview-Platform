<script setup lang="ts">
import { CoffeeCup, Monitor } from '@element-plus/icons-vue'
import type { JobId } from '../types/job'
defineProps<{ id: JobId }>()
</script>

<template>
  <span class="job-icon" aria-hidden="true">
    <CoffeeCup v-if="id === 'java-backend'" />
    <template v-else>
      <Monitor /><b>&lt;/&gt;</b>
    </template>
  </span>
</template>

<style scoped>
.job-icon {
  position: relative;
  display: grid;
  place-items: center;
  background: var(--icon-fill);
  width: 60px;
  aspect-ratio: 1;
  border-radius: var(--r-control);
  border: 1px solid var(--border);
  box-shadow: var(--icon-shadow);
  color: var(--icon-text);
}
svg { width: 57%; }
b { position: absolute; top: 40%; transform: translateY(-50%); font: 700 10px/1 monospace; }
@media (max-width: 767px) {
  .job-icon { width: 48px; }
  b { font-size: 8px; }
}
</style>
