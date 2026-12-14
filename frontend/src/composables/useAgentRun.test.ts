import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { AgentRun } from '../types'

const get = vi.fn()
const post = vi.fn()

vi.mock('../api', () => ({
  api: {
    get: (...args: unknown[]) => get(...(args as [])),
    post: (...args: unknown[]) => post(...(args as [])),
  },
}))

class FakeEventSource {
  static instances: FakeEventSource[] = []
  url: string
  listeners = new Map<string, Set<(e: MessageEvent) => void>>()
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  readyState = 1

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    let set = this.listeners.get(type)
    if (!set) {
      set = new Set()
      this.listeners.set(type, set)
    }
    set.add(fn)
  }

  emit(type: string, data: unknown = {}, lastEventId = "") {
    for (const fn of this.listeners.get(type) ?? []) {
      fn({ data: JSON.stringify(data), lastEventId } as MessageEvent)
    }
  }

  close() {
    this.closed = true
  }
}

function makeRun(id: string, status: AgentRun['status'] = 'completed'): AgentRun {
  return {
    id,
    engine: 'workflow',
    workspace_id: 'WS-1',
    parent_run_id: null,
    kind: 'audit',
    mode: 'auto',
    context: {},
    status,
    created: '2026-11-04T07:00:00Z',
    started: '2026-11-04T07:00:01Z',
    finished: null,
    usage: { llm_turns: 0, tool_calls: 0 },
    plan: { stages: [] },
    approvals: [],
    messages: [],
    artifacts: [],
    findings: [],
    summary_markdown: null,
    warnings: [],
    error: null,
  }
}

describe('useAgentRun fetchRun cache and context_read SSE', () => {
  const originalEventSource = globalThis.EventSource

  beforeEach(() => {
    vi.useFakeTimers()
    get.mockReset()
    post.mockReset()
    FakeEventSource.instances = []
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource
  })

  afterEach(async () => {
    const { resetAgentState } = await import('./useAgentRun')
    resetAgentState()
    vi.useRealTimers()
    globalThis.EventSource = originalEventSource
  })

  it('skips unrelated changes but never skips a mixed burst or a bare revision', async () => {
    const { useAgentRun } = await import('./useAgentRun')
    const run = makeRun('R1', 'executing')
    get.mockImplementation(async (url: string) => url.endsWith('/runs?compact=true') ? { runs: [run] } : run)
    const agent = useAgentRun('WS-1')
    const release = agent.acquire()
    await agent.init()
    const source = FakeEventSource.instances[0]
    const listener = vi.fn()
    const unsubscribe = agent.onWorkspaceInvalidated(listener, ['report'])
    const emit = (kind: string) => source.emit('workspace_changed', { data: { kind, id: 'a', action: 'updated' } })
    emit('report')
    await vi.advanceTimersByTimeAsync(200)
    expect(listener).not.toHaveBeenCalled()
    emit('finding')
    emit('report')
    await vi.advanceTimersByTimeAsync(200)
    expect(listener).toHaveBeenCalledOnce()
    source.emit('workspace_revision')
    emit('report')
    await vi.advanceTimersByTimeAsync(200)
    expect(listener).toHaveBeenCalledTimes(2)
    unsubscribe()
    release()
  })

  it('shares a connection, retains its cursor and ignores late events from a closed stream', async () => {
    const { useAgentRun } = await import('./useAgentRun')
    const run = makeRun('R1', 'executing')
    get.mockImplementation(async (url: string) => url.endsWith('/runs?compact=true') ? { runs: [run] } : run)
    const agent = useAgentRun('WS-1')
    const leave = agent.acquire()
    const other = useAgentRun('WS-1').acquire()
    await Promise.all([agent.init(), agent.init()])
    expect(get).toHaveBeenCalledTimes(3)
    const source = FakeEventSource.instances[0]
    source.emit('model_stream', { data: { call_id: 'call', text: 'hello' } }, '37')
    await agent.openRun('R1')
    expect(agent.state.stream?.reply).toBe('hello')
    expect(FakeEventSource.instances).toHaveLength(1)
    leave()
    expect(source.closed).toBe(false)
    source.emit('workspace_revision', {}, '38')
    other()
    expect(source.closed).toBe(true)
    await vi.advanceTimersByTimeAsync(300)
    expect(get).toHaveBeenCalledTimes(4)
    const release = agent.acquire()
    await agent.init()
    expect(FakeEventSource.instances.at(-1)?.url).toContain('cursor=38')
    source.emit('stream_end')
    expect(FakeEventSource.instances.at(-1)?.closed).toBe(false)
    release()
  })

  it('retries a failed final read even with no more events', async () => {
    const { useAgentRun } = await import('./useAgentRun')
    const agent = useAgentRun('WS-1')
    get.mockResolvedValueOnce(makeRun('R1', 'executing'))
    await agent.openRun('R1')
    get.mockResolvedValueOnce({ runs: [] }).mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(makeRun('R1'))
    FakeEventSource.instances[0].emit('stream_end')
    await vi.advanceTimersByTimeAsync(1000)
    expect(agent.state.run?.status).toBe('completed')
    expect(agent.state.retryRunId).toBeNull()
  })

  it('can reconnect a permanently closed stream without starting new work', async () => {
    const { useAgentRun } = await import('./useAgentRun')
    const agent = useAgentRun('WS-1')
    get.mockResolvedValue(makeRun('R1', 'executing'))
    await agent.openRun('R1')
    const source = FakeEventSource.instances[0]
    source.emit('task_update', {}, '12')
    source.readyState = 2
    source.onerror?.()
    expect(agent.state.retryRunId).toBe('R1')
    await agent.openRun('R1')
    expect(FakeEventSource.instances[1].url).toContain('cursor=12')
    expect(agent.state.retryRunId).toBeNull()
    expect(post).not.toHaveBeenCalled()
  })

  it('does not let a late run open replace a newer selection or reconnect after exit', async () => {
    const { useAgentRun } = await import('./useAgentRun')
    const agent = useAgentRun('WS-1')
    let resolve!: (run: AgentRun) => void
    get.mockImplementationOnce(() => new Promise<AgentRun>(done => { resolve = done }))
    const older = agent.openRun('old')
    get.mockResolvedValueOnce(makeRun('new', 'completed'))
    await agent.openRun('new')
    resolve(makeRun('old', 'executing'))
    await older
    expect(agent.state.run?.id).toBe('new')
    expect(FakeEventSource.instances).toHaveLength(0)
  })

  it('deduplicates concurrent fetchRun calls and caches by cacheKey', async () => {
    const { useAgentRun, resetAgentState } = await import('./useAgentRun')
    resetAgentState()

    let resolveFetch!: (run: AgentRun) => void
    get.mockImplementationOnce(() => new Promise<AgentRun>(resolve => { resolveFetch = resolve }))

    const agent = useAgentRun('WS-1')
    const p1 = agent.fetchRun('R1', 'R1:completed:1')
    const p2 = agent.fetchRun('R1', 'R1:completed:1')
    expect(get).toHaveBeenCalledTimes(1)

    const run1 = makeRun('R1', 'completed')
    resolveFetch(run1)
    const [r1, r2] = await Promise.all([p1, p2])
    expect(r1).toBe(run1)
    expect(r2).toBe(run1)

    // Subsequent call with the same cacheKey hits cache without another GET
    const r3 = await agent.fetchRun('R1', 'R1:completed:1')
    expect(r3).toBe(run1)
    expect(get).toHaveBeenCalledTimes(1)

    // A changed cacheKey refetches
    const run2 = makeRun('R1', 'completed')
    get.mockResolvedValueOnce(run2)
    const r4 = await agent.fetchRun('R1', 'R1:completed:2')
    expect(r4).toBe(run2)
    expect(get).toHaveBeenCalledTimes(2)
  })

  it('refetches the active run when a context_read SSE event arrives', async () => {
    const { useAgentRun, resetAgentState } = await import('./useAgentRun')
    resetAgentState()

    const initial = makeRun('R-live', 'executing')
    const updated: AgentRun = {
      ...makeRun('R-live', 'executing'),
      context_reads: [{
        at: '2026-11-04T07:00:02Z', stage_title: 'Planning', documents: [], artifacts: [],
        withheld: [], supporting: [], unavailable: [], sentence: 'Read 1 doc',
      }],
    }
    get.mockResolvedValueOnce(initial).mockResolvedValueOnce(updated)

    const agent = useAgentRun('WS-1')
    await agent.openRun('R-live')

    expect(FakeEventSource.instances).toHaveLength(1)
    const source = FakeEventSource.instances[0]
    expect(source.listeners.has('context_read')).toBe(true)

    source.emit('context_read', { data: { stage: 'planning' } })
    await vi.advanceTimersByTimeAsync(200)

    expect(get).toHaveBeenCalledTimes(2)
    expect(agent.state.run?.context_reads).toHaveLength(1)
  })
})
