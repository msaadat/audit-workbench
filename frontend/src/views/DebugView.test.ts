import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'

import DebugView from './DebugView.vue'
import { resetShell } from '../composables/useShell'

const toastAdd = vi.fn()
const confirmRequire = vi.fn()
const routerReplace = vi.fn().mockResolvedValue(undefined)
const routeState = reactive<{ query: Record<string, string> }>({ query: {} })

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ replace: routerReplace }),
}))
vi.mock('primevue/usetoast', () => ({
  useToast: () => ({ add: toastAdd }),
}))
vi.mock('primevue/useconfirm', () => ({
  useConfirm: () => ({ require: confirmRequire }),
}))

const apiGet = vi.fn()
const apiPost = vi.fn()
const apiDel = vi.fn()
vi.mock('../api', () => ({
  api: {
    get: (...args: unknown[]) => apiGet(...args),
    post: (...args: unknown[]) => apiPost(...args),
    del: (...args: unknown[]) => apiDel(...args),
  },
}))

class FakeEventSource {
  static instances: FakeEventSource[] = []
  url: string
  closed = false
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  listeners = new Map<string, Set<() => void>>()
  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }
  addEventListener(name: string, fn: () => void) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set())
    this.listeners.get(name)!.add(fn)
  }
  emit(name: string) {
    for (const fn of this.listeners.get(name) ?? []) fn()
  }
  close() {
    this.closed = true
  }
}

function defaultResponses(wsId = 'WS-1') {
  return {
    [`/api/workspaces/${wsId}/debug/overview`]: {
      workspace: { name: `Workspace ${wsId}` },
      counts: { runs: 1, calls: 1, transitions: 1, failed_calls: 0 },
      recent_calls: [{ id: 'CALL-1', status: 'completed', provider: 'openai', model: 'gpt', duration_ms: 120 }],
      recent_transitions: [{ id: 'TR-1', trigger: 'commit', at: '2026-11-28T00:00:00Z', changed_paths: ['$.a'] }],
    },
    [`/api/workspaces/${wsId}/debug/runs?limit=250`]: { items: [{ id: 'RUN-1', status: 'completed' }] },
    [`/api/workspaces/${wsId}/debug/calls?limit=250`]: {
      items: [{ id: 'CALL-1', status: 'completed', attempt_count: 1, provider: 'openai', model: 'gpt', duration_ms: 120, correlation: { run_id: 'RUN-1', stage: 'plan' } }],
    },
    [`/api/workspaces/${wsId}/debug/events?limit=250`]: { items: [] },
    [`/api/workspaces/${wsId}/debug/steps`]: { steps: [], checkpointing_enabled: true, rollback_count: 0, step_count: 0, usage: { blob_bytes: 0 } },
    [`/api/workspaces/${wsId}/debug/runs/RUN-1`]: {
      run: { id: 'RUN-1', actions: [] },
      metrics: { parallelism_factor: 1 },
      calls: [],
      state_transitions: [{ id: 'TR-1', trigger: 'commit', at: '2026-11-28T00:00:00Z', changed_paths: ['$.a'] }],
    },
    [`/api/workspaces/${wsId}/debug/calls/CALL-1`]: { id: 'CALL-1', status: 'completed', request: { prompt: 'hello' } },
    [`/api/workspaces/${wsId}/debug/transitions/TR-1`]: {
      id: 'TR-1',
      trigger: 'commit',
      kind: 'write',
      changes: [{ path: '$.a', change: 'updated' }],
      before_ref: { sha1: 'B1' },
      after_ref: { sha1: 'A1' },
    },
    [`/api/workspaces/${wsId}/debug/snapshots/B1`]: { payload: { a: 1 } },
    [`/api/workspaces/${wsId}/debug/snapshots/A1`]: { payload: { a: 2 } },
  } as Record<string, unknown>
}

const stubs = {
  Button: { props: ['label'], emits: ['click'], template: '<button @click="$emit(\'click\', $event)">{{ label }}</button>' },
  InputText: {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template: '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  Select: {
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    template: '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>',
  },
  Tag: { props: ['value'], template: '<span class="tag">{{ value }}</span>' },
}

function mountView(id = 'WS-1') {
  return mount(DebugView, {
    props: { id },
    global: {
      stubs,
      directives: { tooltip: () => {} },
    },
  })
}

describe('DebugView', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    resetShell()
    toastAdd.mockReset()
    confirmRequire.mockReset()
    routerReplace.mockClear()
    routeState.query = {}
    apiGet.mockReset()
    apiPost.mockReset()
    apiDel.mockReset()
    FakeEventSource.instances = []
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('loads a single run detail without duplicate fetch or wiping deep-linked call', async () => {
    routeState.query = { view: 'calls', call: 'CALL-1' }
    const responses = defaultResponses('WS-1')
    apiGet.mockImplementation((url: string) => Promise.resolve(responses[url]))

    const wrapper = mountView('WS-1')
    await flushPromises()

    const runCalls = apiGet.mock.calls.filter(([url]) => url === '/api/workspaces/WS-1/debug/runs/RUN-1')
    expect(runCalls).toHaveLength(1)
    expect(wrapper.find('.json-inspector h3').text()).toBe('CALL-1')
    wrapper.unmount()
  })

  it('keeps <main> mounted during SSE quiet refreshes without flickering loading state', async () => {
    const responses = defaultResponses('WS-1')
    let resolveOverview: ((v: unknown) => void) | null = null
    let overviewCalls = 0
    apiGet.mockImplementation((url: string) => {
      if (url === '/api/workspaces/WS-1/debug/overview') {
        overviewCalls += 1
        if (overviewCalls === 2) {
          return new Promise(resolve => { resolveOverview = resolve })
        }
      }
      return Promise.resolve(responses[url])
    })

    const wrapper = mountView('WS-1')
    await flushPromises()

    const mainEl = wrapper.find('main').element
    expect(wrapper.find('main.loading').exists()).toBe(false)

    // Trigger SSE refresh and advance past 250ms debounce while 2nd fetch is still in flight
    FakeEventSource.instances[0].emit('llm_call_started')
    vi.advanceTimersByTime(250)
    await flushPromises()

    expect(wrapper.find('main.loading').exists()).toBe(false)
    expect(wrapper.find('main').element).toBe(mainEl)

    resolveOverview!(responses['/api/workspaces/WS-1/debug/overview'])
    await flushPromises()
    expect(wrapper.find('main').element).toBe(mainEl)
    wrapper.unmount()
  })

  it('closes the old EventSource and reloads when props.id changes', async () => {
    const r1 = defaultResponses('WS-1')
    const r2 = defaultResponses('WS-2')
    apiGet.mockImplementation((url: string) => Promise.resolve(r1[url] ?? r2[url]))

    const wrapper = mountView('WS-1')
    await flushPromises()
    expect(FakeEventSource.instances).toHaveLength(1)
    expect(FakeEventSource.instances[0].url).toBe('/api/workspaces/WS-1/debug/events/stream')
    expect(FakeEventSource.instances[0].closed).toBe(false)

    await wrapper.setProps({ id: 'WS-2' })
    await flushPromises()

    expect(FakeEventSource.instances[0].closed).toBe(true)
    expect(FakeEventSource.instances).toHaveLength(2)
    expect(FakeEventSource.instances[1].url).toBe('/api/workspaces/WS-2/debug/events/stream')
    wrapper.unmount()
    expect(FakeEventSource.instances[1].closed).toBe(true)
  })

  it('clears transition and snapshot state on clearTelemetry and catches errors', async () => {
    routeState.query = { view: 'state', transition: 'TR-1' }
    const responses = defaultResponses('WS-1')
    apiGet.mockImplementation((url: string) => Promise.resolve(responses[url]))
    apiDel.mockResolvedValue({})

    const wrapper = mountView('WS-1')
    await flushPromises()
    expect(wrapper.text()).toContain('Before snapshot')

    // Click Clear and invoke confirm accept callback
    await wrapper.find('.page-head button').trigger('click')
    expect(confirmRequire).toHaveBeenCalledTimes(1)
    const { accept } = confirmRequire.mock.calls[0][0]
    routeState.query = { view: 'state' }
    await accept()
    await flushPromises()

    expect(wrapper.text()).not.toContain('Before snapshot')
    expect(wrapper.text()).toContain('Select a transition to inspect')
    wrapper.unmount()
  })

  it('ignores out-of-order inspectCall responses and toasts on failure', async () => {
    const responses = defaultResponses('WS-1')
    let resolveFirst: ((v: unknown) => void) | null = null
    apiGet.mockImplementation((url: string) => {
      if (url === '/api/workspaces/WS-1/debug/calls/CALL-1') {
        return new Promise(resolve => { resolveFirst = resolve })
      }
      if (url === '/api/workspaces/WS-1/debug/calls/CALL-2') {
        return Promise.resolve({ id: 'CALL-2', status: 'completed' })
      }
      if (url === '/api/workspaces/WS-1/debug/calls/CALL-ERR') {
        return Promise.reject(new Error('boom'))
      }
      return Promise.resolve(responses[url])
    })
    ;(responses['/api/workspaces/WS-1/debug/calls?limit=250'] as { items: unknown[] }).items = [
      { id: 'CALL-1', status: 'completed', attempt_count: 1, provider: 'openai', model: 'gpt', duration_ms: 100, correlation: { run_id: 'RUN-1' } },
      { id: 'CALL-2', status: 'completed', attempt_count: 1, provider: 'openai', model: 'gpt', duration_ms: 50, correlation: { run_id: 'RUN-1' } },
      { id: 'CALL-ERR', status: 'failed', attempt_count: 1, provider: 'openai', model: 'gpt', duration_ms: 10, correlation: { run_id: 'RUN-1' } },
    ]
    routeState.query = { view: 'calls' }

    const wrapper = mountView('WS-1')
    await flushPromises()

    const cards = wrapper.findAll('.call-card')
    await cards[0].trigger('click') // starts slow CALL-1
    await cards[1].trigger('click') // resolves fast CALL-2
    await flushPromises()
    expect(wrapper.find('.json-inspector h3').text()).toBe('CALL-2')

    // Slow CALL-1 resolves late — must NOT overwrite CALL-2
    resolveFirst!({ id: 'CALL-1', status: 'completed' })
    await flushPromises()
    expect(wrapper.find('.json-inspector h3').text()).toBe('CALL-2')

    // Failing call shows error toast instead of unhandled rejection
    await cards[2].trigger('click')
    await flushPromises()
    expect(toastAdd).toHaveBeenCalledWith(expect.objectContaining({ severity: 'error', summary: 'Call record unavailable' }))
    wrapper.unmount()
  })
})
