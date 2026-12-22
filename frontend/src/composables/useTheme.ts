import { onUnmounted, ref, watchEffect } from 'vue'

export type ThemeMode = 'system' | 'light' | 'dark'

export function useTheme() {
  const root = document.documentElement
  const initial = root.dataset.themeMode
  const mode = ref<ThemeMode>(initial === 'light' || initial === 'dark' ? initial : 'system')
  const system = window.matchMedia('(prefers-color-scheme: dark)')
  const systemDark = ref(system.matches)
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')

  // 首屏的临时样式交还给 tokens.css 管理。
  root.style.removeProperty('background-color')
  root.style.removeProperty('color-scheme')
  watchEffect(() => {
    root.dataset.themeMode = mode.value
    root.dataset.theme = mode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : mode.value
    if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim()
  })

  function syncSystem(event: MediaQueryListEvent) {
    systemDark.value = event.matches
  }
  system.addEventListener('change', syncSystem)
  onUnmounted(() => system.removeEventListener('change', syncSystem))

  function selectMode(next: ThemeMode) {
    mode.value = next
    try {
      localStorage.setItem('zhimian.theme', next)
    } catch {
      // 浏览器禁用存储时，手动选择仅在当前页面有效。
    }
  }
  return { mode, selectMode }
}
