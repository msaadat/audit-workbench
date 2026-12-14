import { inject, provide, ref } from 'vue'
import type { Directive, InjectionKey, Ref } from 'vue'

const memoryKey: InjectionKey<Map<string, unknown>> = Symbol('workspace-page-memory')

// Kept only for the lifetime of this engagement shell. Editors, subscriptions
// and timers still unmount when the auditor leaves a page.
export function providePageMemory() {
  provide(memoryKey, new Map())
}

export function usePageValue<T>(key: string, initial: T): Ref<T> {
  const memory = inject(memoryKey, null)
  if (memory?.has(key)) return memory.get(key) as Ref<T>
  const value = ref(initial) as Ref<T>
  memory?.set(key, value)
  return value
}

export function useScrollMemory(): Directive<HTMLElement, string | undefined> {
  const positions = usePageValue('scroll', new Map<string, [number, number]>()).value
  const observers = new WeakMap<HTMLElement, MutationObserver>()
  function restore(el: HTMLElement, key: string) {
    const saved = positions.get(key)
    if (!saved) return
    const [top, left] = saved
    const apply = () => {
      el.scrollTop = top
      el.scrollLeft = left
      return el.scrollTop >= top && el.scrollLeft >= left
    }
    if (apply()) return
    // An async tab or grid may not have mounted yet. Stop on first user
    // interaction, even if the new result is shorter than the previous one.
    const stop = () => {
      observer.disconnect()
      el.removeEventListener('pointerdown', stop)
      el.removeEventListener('wheel', stop)
      el.removeEventListener('keydown', stop)
    }
    const observer = new MutationObserver(() => { if (apply()) stop() })
    observers.set(el, observer)
    observer.observe(el, { childList: true, subtree: true })
    el.addEventListener('pointerdown', stop)
    el.addEventListener('wheel', stop, { passive: true })
    el.addEventListener('keydown', stop)
  }
  return {
    mounted(el, { value }) { if (value) restore(el, value) },
    beforeUnmount(el, { value }) {
      observers.get(el)?.disconnect()
      if (value) positions.set(value, [el.scrollTop, el.scrollLeft])
    },
  }
}
