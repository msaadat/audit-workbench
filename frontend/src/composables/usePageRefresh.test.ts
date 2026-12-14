import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, ref } from 'vue'
import { expect, it, vi } from 'vitest'
import { usePageRefresh } from './usePageRefresh'
import { workspaceContextKey } from './useWorkspaceContext'

it('coalesces changes while covered, editing or waiting on an earlier refresh', async () => {
  const covered = ref(true)
  const editing = ref(true)
  let invalidate!: () => void
  const unsubscribe = vi.fn()
  const agent = { onWorkspaceInvalidated(fn: () => void) { invalidate = fn; return unsubscribe } }
  let complete!: () => void
  const load = vi.fn(() => new Promise<void>(resolve => { complete = resolve }))
  const wrapper = mount(defineComponent({
    setup() { usePageRefresh(agent, load, [], () => editing.value); return () => null },
  }), { global: { provide: { [workspaceContextKey as symbol]: { covered } } } })
  invalidate()
  invalidate()
  covered.value = false
  await flushPromises()
  expect(load).not.toHaveBeenCalled()
  editing.value = false
  await flushPromises()
  expect(load).toHaveBeenCalledTimes(1)
  invalidate()
  invalidate()
  complete()
  await flushPromises()
  expect(load).toHaveBeenCalledTimes(2)
  invalidate()
  wrapper.unmount()
  complete()
  await flushPromises()
  expect(load).toHaveBeenCalledTimes(2)
  expect(unsubscribe).toHaveBeenCalledOnce()
})
