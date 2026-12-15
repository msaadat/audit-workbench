import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PrimeVue from 'primevue/config'

import type { AgentRun, AssistantContextProjection, AssistantRunProjection } from '../../types'
import type { ChatTurn } from './chatTurns'
import TurnActivity from './TurnActivity.vue'

const post = vi.fn(async () => ({ id: 'R2' }))
const fetchRun = vi.fn(async (_runId: string, _cacheKey?: string): Promise<AgentRun> => ({
  id: 'R1',
  engine: 'agent',
  workspace_id: 'WS-1',
  parent_run_id: null,
  kind: 'audit',
  mode: 'auto',
  context: {},
  status: 'completed',
  created: '2026-11-04T07:00:00Z',
  started: '2026-11-04T07:00:01Z',
  finished: '2026-11-04T07:00:10Z',
  usage: { llm_turns: 1, tool_calls: 0 },
  plan: { stages: [] },
  approvals: [],
  messages: [],
  artifacts: [],
  findings: [],
  summary_markdown: null,
  warnings: [],
  error: null,
  execution_plan: {
    source: 'agent',
    summary: 'Draft the plan',
    reused: [],
    reused_summary: '',
    steps: [
      { id: 's1', title: 'Review policy', status: 'done' },
      { id: 's2', title: 'Draft memo', status: 'done' },
    ],
  },
}))
const openRun = vi.fn(async () => {})
const mockState: { run: AgentRun | null } = { run: null }

vi.mock('../../api', () => ({
  api: {
    get: vi.fn(async () => ({ approvals: [], interactions: [] })),
    post: (...args: unknown[]) => post(...(args as [])),
  },
}))

vi.mock('../../composables/useAgentRun', () => ({
  TERMINAL_STATUSES: ['completed', 'completed_with_open_items', 'completed_with_issues', 'completed_with_failures', 'failed', 'cancelled'],
  useAgentRun: () => ({
    state: mockState,
    fetchRun,
    openRun,
  }),
}))

function makeRun(overrides: Partial<AssistantRunProjection> = {}): AssistantRunProjection {
  return {
    id: 'run:R1',
    type: 'run',
    derived: true,
    run_id: 'R1',
    engine: 'agent',
    workspace_id: 'WS-1',
    parent_run_id: null,
    kind: 'audit',
    mode: 'auto',
    status: 'completed',
    created: '2026-11-04T07:00:00Z',
    created_at: '2026-11-04T07:00:00Z',
    started: '2026-11-04T07:00:01Z',
    finished: '2026-11-04T07:00:10Z',
    duration_ms: 9000,
    error: null,
    has_summary: true,
    task_counts: { total: 2, completed: 2, failed: 0 },
    title: 'Draft the plan',
    current_activity: 'Drafting memo',
    pending_attention: false,
    summary_line: '',
    status_label: 'Completed',
    plan_line: '',
    narration: [{ at: '2026-11-04T07:00:02Z', kind: 'progress', text: 'Drafting memo', stage_id: null, unit_id: null }],
    blockers: [],
    plan_steps: { source: 'agent', count: 2 },
    ...overrides,
  }
}

function makeContext(
  id: string,
  documents: Array<{ document_id?: string; name: string }>,
  artifacts: Array<{ ref?: string; name: string }> = [],
): AssistantContextProjection {
  return {
    id,
    type: 'context',
    derived: true,
    run_id: 'R1',
    created_at: '2026-11-04T07:00:02Z',
    context: {
      at: '2026-11-04T07:00:02Z',
      stage_title: 'Planning context',
      documents: documents.map(d => ({
        document_id: d.document_id ?? d.name,
        name: d.name,
        category: 'policy',
        pages: 4,
      })),
      withheld: [],
      artifacts: artifacts.map(a => ({
        ref: a.ref ?? a.name,
        name: a.name,
        badge: 'RCM',
        destination: 'rcm',
      })),
      supporting: [],
      unavailable: [],
      sentence: '',
    },
  }
}

function makeTurn(overrides: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id: 'm1',
    message: null,
    runs: [makeRun()],
    activity: [],
    answers: [],
    attention: [],
    receipts: [],
    milestones: [],
    ...overrides,
  }
}

function mountActivity(turn: ChatTurn, working: AssistantRunProjection | null = null) {
  return mount(TurnActivity, {
    props: { workspaceId: 'WS-1', turn, working },
    global: {
      plugins: [PrimeVue],
      stubs: {
        AgentNarration: { template: '<div class="stub-narration" />' },
        AgentContextCard: true,
        AgentThinking: true,
        MarkdownView: true,
      },
    },
  })
}

describe('TurnActivity polish', () => {
  beforeEach(() => {
    post.mockClear()
    fetchRun.mockClear()
    openRun.mockClear()
    mockState.run = null
  })

  it('counts distinct documents and work products in "sources read" rather than context cards', () => {
    const turn = makeTurn({
      activity: [
        makeContext(
          'ctx-1',
          [{ document_id: 'd1', name: 'Policy A' }, { document_id: 'd2', name: 'Policy B' }],
          [{ ref: 'rcm:RCM-1', name: 'RCM-1' }],
        ),
        makeContext(
          'ctx-2',
          [{ document_id: 'd1', name: 'Policy A' }, { document_id: 'd3', name: 'Policy C' }],
          [{ ref: 'rcm:RCM-1', name: 'RCM-1' }],
        ),
      ],
    })
    const wrapper = mountActivity(turn)
    expect(wrapper.find('.bar .title').text()).toContain('4 sources read')
  })

  it('collapses an active run by default, lifts Pause/Stop onto the bar, and expands on click without duplicating controls', async () => {
    const activeRun = makeRun({ status: 'executing', status_label: 'Running' })
    mockState.run = await fetchRun('R1')
    const wrapper = mountActivity(makeTurn({ runs: [activeRun] }), activeRun)
    await flushPromises()

    // Collapsed by default even while active; progress line and Pause/Stop bar controls stay visible
    expect(wrapper.find('.bar').attributes('aria-expanded')).toBe('false')
    expect(wrapper.find('.body').exists()).toBe(false)
    expect(wrapper.find('.progress-line').exists()).toBe(true)

    const barControls = wrapper.find('.bar-controls')
    expect(barControls.find('[aria-label="Pause the run"]').exists()).toBe(true)
    expect(barControls.find('[aria-label="Stop the run"]').exists()).toBe(true)

    // Expanding shows ChatRunCard without duplicating Pause/Stop or AgentNarration
    await wrapper.find('.bar').trigger('click')
    await flushPromises()
    expect(wrapper.find('.bar').attributes('aria-expanded')).toBe('true')
    const runCard = wrapper.find('.run-card')
    expect(runCard.exists()).toBe(true)
    expect(runCard.find('[aria-label="Pause the run"]').exists()).toBe(false)
    expect(runCard.find('[aria-label="Stop the run"]').exists()).toBe(false)
    expect(runCard.find('.stub-narration').exists()).toBe(false)

    // Clicking Pause on the bar calls the pause endpoint
    await barControls.find('[aria-label="Pause the run"]').trigger('click')
    expect(post).toHaveBeenCalledWith('/api/workspaces/WS-1/agent/runs/R1/pause')
  })

  it('opens a foreign run by default when it needs auditor attention', async () => {
    const foreignAttention = makeRun({
      status: 'awaiting_approval',
      status_label: 'Awaiting approval',
      foreign: true,
      pending_attention: true,
    })
    const wrapper = mountActivity(makeTurn({ runs: [foreignAttention] }))
    await flushPromises()
    expect(wrapper.find('.bar').attributes('aria-expanded')).toBe('true')
    expect(wrapper.find('.body').exists()).toBe(true)
  })

  it('fetches historical run plans through the shared agent.fetchRun cache when opened', async () => {
    const wrapper = mountActivity(makeTurn())
    expect(fetchRun).not.toHaveBeenCalled()

    await wrapper.find('.bar').trigger('click')
    await flushPromises()

    expect(fetchRun).toHaveBeenCalledTimes(1)
    expect(fetchRun.mock.calls[0][0]).toBe('R1')
    expect(wrapper.text()).toContain('Review policy')
    // A settled primary run already represented by PlanSteps does not repeat ChatRunCard.
    expect(wrapper.find('.run-card').exists()).toBe(false)
  })

  it('folds a finished run with pending_attention instead of leaving a wall of stages open', () => {
    const failedRun = makeRun({
      status: 'completed_with_failures',
      status_label: 'Done, with parts unfinished',
      pending_attention: true,
    })
    const wrapper = mountActivity(makeTurn({ runs: [failedRun] }))
    expect(wrapper.find('.bar').attributes('aria-expanded')).toBe('false')
    expect(wrapper.find('.body').exists()).toBe(false)
    expect(wrapper.find('[aria-label="Retry the run"]').exists()).toBe(true)
  })
})
