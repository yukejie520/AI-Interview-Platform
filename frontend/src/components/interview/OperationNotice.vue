<script setup lang="ts">
defineProps<{ busy?: boolean; accepted?: boolean; error?: string; fixture?: boolean }>()
defineEmits<{ retry: [] }>()
</script>
<template>
  <div v-if="busy || error || accepted" class="operation">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="fixture" role="status">测试替身 · 等待问答结果，不重复提交…</p>
    <p v-else-if="accepted" role="status">操作已接受，正在同步演示进度…</p>
    <p v-else role="status">正在处理演示操作…</p>
    <button v-if="accepted && error" class="text-link" type="button" :disabled="busy" @click="$emit('retry')">
      {{ fixture ? '重试等待状态样例' : '重试同步' }}
    </button>
  </div>
</template>
<style scoped>
.operation { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:4px 12px; padding:4px 0; font-size:13px; text-align:start; }
.operation button { color:var(--accent); }
</style>