<script setup lang="ts">
import { ElDialog } from 'element-plus'

defineProps<{ title: string }>()
const visible = defineModel<boolean>({ required: true })
</script>

<template>
  <ElDialog v-model="visible" :title="title" width="min(440px, calc(100% - 32px))"
    align-center append-to-body :show-close="false" class="notice-dialog">
    <slot />
    <template #footer>
      <button type="button" class="btn primary" @click="visible = false">知道了</button>
    </template>
  </ElDialog>
</template>
