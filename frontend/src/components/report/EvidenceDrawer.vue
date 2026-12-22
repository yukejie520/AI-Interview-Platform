<script setup lang="ts">
import { ElDialog } from 'element-plus'
import type { PublicSource } from './presentation'
const open = defineModel<boolean>({ required: true })
defineProps<{ source?: PublicSource }>()
</script>
<template>
  <ElDialog v-model="open" title="可展示的知识来源" width="min(510px, calc(100% - 32px))" class="notice-dialog" append-to-body destroy-on-close>
    <template v-if="source?.visibility === 'public'">
      <h3>{{ source.title }}</h3>
      <p>{{ source.location }}</p>
      <blockquote>{{ source.excerpt }}</blockquote>
    </template>
    <p v-else>此条知识来源不可展示。</p>
    <template #footer><button class="btn" type="button" @click="open = false">关闭来源</button></template>
  </ElDialog>
</template>
<style scoped>
blockquote { margin: 12px 0 0; border-inline-start: 2px solid var(--accent); padding-inline-start: 12px; overflow-wrap: anywhere; }
</style>