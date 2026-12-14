import { flushPromises, shallowMount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import Select from 'primevue/select'

import { api } from '../api'
import type { WorkspaceSummary } from '../types'
import QueryTab from './QueryTab.vue'

vi.mock('primevue/usetoast', () => ({ useToast: () => ({ add: vi.fn() }) }))

const workspace = {
  id: 'engagement', revision: 1, tables: [{ name: 'payments' }, { name: 'orders' }],
} as WorkspaceSummary
const result = { columns: ['value'], dtypes: ['Int64'], rows: [[1]], total_rows: 1, filtered_rows: 1 }

function render() {
  vi.spyOn(api, 'get').mockImplementation(async (url: string) => url.endsWith('/schema')
    ? { columns: [{ name: 'value', dtype: 'Int64', kind: 'numeric' }] } : { filter_ops: [] })
  return shallowMount(QueryTab, {
    props: { workspace }, global: { directives: { tooltip: () => {} }, stubs: { DataTable: { inheritAttrs: false, template: '<div />' } } },
  })
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('issues one initial query and defers work on hidden revisions until the tab returns', async () => {
  vi.useFakeTimers()
  const post = vi.spyOn(api, 'post').mockResolvedValue(result)
  const wrapper = render()
  await flushPromises()
  await vi.advanceTimersByTimeAsync(500)
  expect(post).toHaveBeenCalledTimes(1)
  await wrapper.setProps({ active: false })
  await wrapper.setProps({ active: true })
  expect(post).toHaveBeenCalledTimes(1)
  await wrapper.setProps({ active: false })
  await wrapper.setProps({ workspace: { ...workspace, revision: 2 } })
  expect(post).toHaveBeenCalledTimes(1)
  await wrapper.setProps({ active: true })
  await flushPromises()
  expect(post).toHaveBeenCalledTimes(2)
  wrapper.unmount()
})

it('cancels a superseded query and ignores its late response', async () => {
  let finish!: (value: unknown) => void
  const post = vi.spyOn(api, 'post')
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValue(result)
  const wrapper = render()
  await flushPromises()
  wrapper.findComponent(Select).vm.$emit('update:modelValue', 'orders')
  await flushPromises()
  expect(post.mock.calls[0][2]?.signal?.aborted).toBe(true)
  expect(post.mock.calls[1][0]).toContain('/orders/query')
  finish({ ...result, total_rows: 42 })
  await flushPromises()
  expect(wrapper.text()).toContain('1 of 1 rows')
  wrapper.unmount()
})
