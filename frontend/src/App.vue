<script setup lang="ts">
import MainLayout from './layouts/MainLayout.vue'
</script>

<template>
  <RouterView v-if="$route.meta.workspace" :key="$route.path" />
  <MainLayout v-else>
    <RouterView />
  </MainLayout>
</template>
