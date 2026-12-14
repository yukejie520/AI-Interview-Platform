<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowDown, Close, Expand, User } from '@element-plus/icons-vue'
import BaseDialog from '../components/BaseDialog.vue'
import AppearanceMenu from '../components/AppearanceMenu.vue'
import { useDisclosure } from '../composables/useDisclosure'

const route = useRoute()
const links = [
  { label: '首页', path: '/' },
  { label: '岗位选择', path: '/jobs' },
  { label: '面试记录', path: '/#history' },
]
const current = computed(() => route.path === '/' && route.hash === '#history' ? '/#history' : route.path)
const { open } = useDisclosure()
const guestInfo = ref(false)

watch(() => route.fullPath, async () => {
  open.value = false
  await nextTick()
  const target = current.value === '/#history' ? '#history' : 'main'
  document.querySelector<HTMLElement>(target)?.focus({ preventScroll: true })
})
</script>

<template>
  <a href="#main" class="skip">跳到主要内容</a>
  <header class="site-header">
    <div class="container bar">
      <RouterLink class="brand" to="/" aria-label="知面 首页">
        <span class="mark" aria-hidden="true"></span>知面
      </RouterLink>
      <button ref="trigger" type="button" class="menu" :aria-expanded="open"
        aria-controls="navigation" :aria-label="open ? '收起导航' : '展开导航'" @click="open = !open">
        <Close v-if="open" /><Expand v-else />
      </button>
      <nav id="navigation" ref="panel" aria-label="主导航" :class="{ expanded: open }">
        <RouterLink v-for="link in links" :key="link.path" :to="link.path" custom v-slot="{ href, navigate }">
          <a :href="href" :aria-current="current === link.path ? 'page' : undefined"
            @click="open = false; navigate($event)">{{ link.label }}</a>
        </RouterLink>
      </nav>
      <div class="tools">
        <AppearanceMenu />
        <button class="guest" type="button" aria-haspopup="dialog" @click="guestInfo = true">
          <span><User /></span>访客<ArrowDown />
        </button>
      </div>
    </div>
  </header>
  <main id="main" class="container" tabindex="-1"><slot /></main>
  <BaseDialog v-model="guestInfo" title="访客模式">
    你可以选择岗位、查看面试准备信息。准备页链接会保留岗位，当前尚未接入访客会话服务。
  </BaseDialog>
</template>

<style scoped>
.site-header {
  position: sticky;
  top: 0;
  z-index: 10;
  background: var(--content);
  border-bottom: 1px solid var(--border);
}
@media (prefers-reduced-transparency: no-preference) {
  .site-header { background: color-mix(in srgb, var(--content) 96%, transparent); backdrop-filter: blur(12px); }
}
.bar { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; min-height: 72px; }
.brand, .guest, nav, nav a { display: flex; align-items: center; }
.brand { gap: 10px; width: fit-content; font-size: 21px; font-weight: 700; letter-spacing: -.6px; }
.mark {
  width: 34px; aspect-ratio: 1; background: var(--accent);
  mask: url('../assets/voice.svg') center / contain no-repeat;
}
.tools { display: flex; align-items: center; justify-self: end; gap: var(--s4); }
nav { gap: 44px; }
nav a { color: var(--secondary); font-size: 15px; min-height: 48px; position: relative; }
nav a:hover, .guest:hover { color: var(--accent-hover); }
nav a[aria-current] { font-weight: 600; color: var(--text); }
nav a[aria-current]::after {
  content: ''; position: absolute; bottom: 0; left: 50%; transform: translateX(-50%);
  width: 20px; height: 3px; background: var(--accent); border-radius: var(--pill);
}
.guest { min-height: 44px; gap: 10px; font-size: 14px; }
.guest > svg { width: 14px; }
.guest span { display: grid; place-items: center; background: var(--bg); border-radius: 50%; width: 34px; height: 34px; }
.guest span svg { width: 18px; }
.menu { display: none; }
.skip { position: fixed; top: -120px; left: 16px; background: var(--elevated); padding: 12px; z-index: 12; }
.skip:focus { top: 12px; }
@media (max-width: 767px) {
  .bar { grid-template-columns: 1fr auto auto; min-height: 62px; }
  .brand { font-size: 18px; gap: 7px; }
  .mark { width: 29px; }
  .menu { display: grid; place-items: center; grid-column: 3; grid-row: 1; width: 44px; height: 44px; margin-right: -9px; }
  .menu svg { width: 22px; }
  .tools { grid-column: 2; grid-row: 1; margin-right: 12px; gap: 6px; }
  .guest { gap: 6px; }
  .guest > svg { display: none; }
  .guest span { width: 29px; height: 29px; }
  nav {
    display: none; position: absolute; top: 100%; left: 0; right: 0;
    background: var(--elevated); padding: 8px var(--gutter) 16px; box-shadow: var(--shadow-popup);
  }
  nav.expanded { display: block; }
  nav a[aria-current]::after { width: 3px; height: 18px; left: -10px; bottom: 15px; }
}
</style>
