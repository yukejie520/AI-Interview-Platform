<script setup lang="ts">
import { computed, nextTick } from 'vue'
import { Check, Monitor, Moon, Sunny } from '@element-plus/icons-vue'
import { useDisclosure } from '../composables/useDisclosure'
import { useTheme, type ThemeMode } from '../composables/useTheme'

const options = {
  system: { label: '跟随系统', icon: Monitor },
  light: { label: '浅色模式', icon: Sunny },
  dark: { label: '深色模式', icon: Moon },
} satisfies Record<ThemeMode, { label: string; icon: typeof Monitor }>

const { open, trigger, panel } = useDisclosure()
const { mode, selectMode } = useTheme()
const title = computed(() => '外观设置，当前' + options[mode.value].label)

async function toggle() {
  open.value = !open.value
  if (!open.value) return
  await nextTick()
  panel.value?.querySelector<HTMLInputElement>('input:checked')?.focus()
}

function choose(key: ThemeMode, event: MouseEvent) {
  selectMode(key)
  // 方向键切换时保留单选组焦点，方便连续预览。
  if (event.detail > 0) close()
}

function close() {
  open.value = false
  trigger.value?.focus({ preventScroll: true })
}
</script>

<template>
  <div class="appearance">
    <button ref="trigger" type="button" class="toggle" :title="title" :aria-label="title"
      aria-controls="appearance-options" :aria-expanded="open" @click="toggle">
      <component :is="options[mode].icon" aria-hidden="true" />
    </button>
    <fieldset v-if="open" id="appearance-options" ref="panel" @keydown.enter.prevent="close">
      <legend class="sr-only">选择外观</legend>
      <label v-for="(option, key) in options" :key="key">
        <input type="radio" name="appearance" :value="key" :checked="mode === key"
          @click="choose(key, $event)" />
        <span>
          <component :is="option.icon" aria-hidden="true" />
          {{ option.label }}
          <Check v-if="mode === key" aria-hidden="true" />
        </span>
      </label>
    </fieldset>
  </div>
</template>

<style scoped>
.appearance { position: relative; }
.toggle {
  width: 44px; height: 44px; display: grid; place-items: center;
  border-radius: var(--r-control); color: var(--secondary);
}
.toggle:hover, .toggle[aria-expanded="true"], label:hover span { color: var(--text); background: var(--hover); }
.toggle svg { width: 21px; }
fieldset {
  position: absolute; top: calc(100% + 6px); right: 0; width: 176px;
  padding: var(--s2); border: 1px solid var(--border); border-radius: 16px;
  background: var(--elevated); box-shadow: var(--shadow-popup);
}
label { display: block; position: relative; }
input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
span {
  display: flex; align-items: center; gap: var(--s3); padding-inline: var(--s3);
  min-height: 44px; font-size: var(--small); border-radius: 9px;
}
span svg { width: 18px; }
span svg + svg { margin-left: auto; }
input:checked + span { background: var(--brand-soft); color: var(--accent); font-weight: 600; }
input:focus-visible + span { outline: 2px solid var(--accent); outline-offset: -2px; }
@media (max-width: 767px) {
  fieldset { right: -40px; }
}
</style>
