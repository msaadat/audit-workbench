import { flushPromises, shallowMount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { WorkspaceSummary } from '../types'
import DataTab from './DataTab.vue'

vi.mock('primevue/usetoast', () => ({ useToast: () => ({ add: vi.fn() }) }))
vi.mock('primevue/useconfirm', () => ({ useConfirm: () => ({ require: vi.fn() }) }))
vi.mock('../composables/useWorkspaceNavigation', () => ({ useWorkspaceNav: () => ({ push: vi.fn() }) }))

afterEach(() => vi.restoreAllMocks())

it('prioritizes the selected table, limits background concurrency and fetches coverage once', async () => {
  const workspace = {
    id: 'engagement', revision: 1,
    tables: Array.from({ length: 21 }, (_, i) => ({
      name: 't' + i, kind: 'file', source: 't' + i + '.csv', rows: 1, columns: 1, error: null,
    })),
  } as WorkspaceSummary
  const releases: Array<() => void> = []
  const calls: URLSearchParams[] = []
  const get = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
    if (url.includes('/table-facts?')) {
      calls.push(new URL(url, 'http://localhost').searchParams)
      await new Promise<void>(resolve => releases.push(resolve))
      return { profiles: {}, coverage: {} }
    }
    if (url.endsWith('/rulesets')) return { rulesets: [] }
    return { rows: 1, columns: 1, column_profiles: [], duplicate_rows: 0 }
  })
  const wrapper = shallowMount(DataTab, {
    props: { workspace, initialTable: 't17' },
    global: { directives: { tooltip: () => {} } },
  })
  await flushPromises()
  expect(get.mock.calls[0][0]).toMatch(/\/tables\/t17\/profile$/)
  expect(calls).toHaveLength(2)
  releases.shift()!()
  await flushPromises()
  expect(calls.map(params => params.get('coverage'))).toEqual(['true', 'false', 'false'])
  const names = calls.flatMap(params => params.getAll('table'))
  expect(new Set(names).size).toBe(20)
  expect(names).not.toContain('t17')
  releases.forEach(release => release())
  await flushPromises()
  await wrapper.setProps({ active: false })
  await wrapper.setProps({ workspace: { ...workspace, revision: 2 } })
  expect(get).toHaveBeenCalledTimes(5)
  wrapper.unmount()
})
