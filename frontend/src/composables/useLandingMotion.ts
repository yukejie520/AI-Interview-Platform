import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
export function useLandingMotion(root: Ref<HTMLElement | undefined>) {
  const current = ref('practice')
  let observer: IntersectionObserver | undefined
  let frame = 0
  let media: MediaQueryList | undefined
  let sections: HTMLElement[] = []
  function update() {
    frame = 0
    let active = sections[0]?.id
    for (const section of sections) {
      const y = section.getBoundingClientRect().top
      if (y <= innerHeight * .48) active = section.id
      const offset = media?.matches ? 0 : Math.min(1, Math.max(0, (y / innerHeight - .25) * 1.65))
      section.style.setProperty('--progress', String(offset))
    }
    if (active) current.value = active
  }
  function queue() { if (!frame) frame = requestAnimationFrame(update) }
  onMounted(() => {
    if (!root.value) return
    media = matchMedia('(prefers-reduced-motion: reduce)')
    sections = [...root.value.querySelectorAll<HTMLElement>('[data-chapter]')]
    if (typeof IntersectionObserver === 'function') {
      observer = new IntersectionObserver(entries => {
        for (const { isIntersecting, target } of entries) if (isIntersecting) {
          target.classList.add('entered')
          observer?.unobserve(target)
        }
      }, { threshold: .08 })
      sections.forEach(section => observer?.observe(section))
    }
    window.addEventListener('scroll', queue, { passive: true })
    window.addEventListener('resize', queue)
    media.addEventListener('change', queue)
    update()
  })
  onBeforeUnmount(() => {
    observer?.disconnect()
    cancelAnimationFrame(frame)
    window.removeEventListener('scroll', queue)
    window.removeEventListener('resize', queue)
    media?.removeEventListener('change', queue)
  })
  return { current }
}