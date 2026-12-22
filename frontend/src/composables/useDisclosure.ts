import { onMounted, onUnmounted, ref, useTemplateRef } from 'vue'

// 折叠菜单关闭后，按 Esc 的用户可以从触发按钮继续键盘导航。
export function useDisclosure() {
  const open = ref(false)
  const trigger = useTemplateRef<HTMLButtonElement>('trigger')
  const panel = useTemplateRef<HTMLElement>('panel')

  function dismissOutside(event: Event) {
    if (!open.value || !(event.target instanceof Node)) return
    if (!panel.value?.contains(event.target) && !trigger.value?.contains(event.target)) open.value = false
  }
  function closeOnEscape(event: KeyboardEvent) {
    if (!open.value || event.key !== 'Escape') return
    open.value = false
    trigger.value?.focus()
  }
  onMounted(() => {
    document.addEventListener('pointerdown', dismissOutside)
    document.addEventListener('focusin', dismissOutside)
    document.addEventListener('keydown', closeOnEscape)
  })
  onUnmounted(() => {
    document.removeEventListener('pointerdown', dismissOutside)
    document.removeEventListener('focusin', dismissOutside)
    document.removeEventListener('keydown', closeOnEscape)
  })
  return { open, trigger, panel }
}
