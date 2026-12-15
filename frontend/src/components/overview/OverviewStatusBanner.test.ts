import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PrimeVue from 'primevue/config'

import type { AgentRun } from '../../types'
import { buildRail } from '../shell/binderRail'
import OverviewStatus from './OverviewStatus.vue'
import { overviewSections } from './overviewStatus'
import type { OverviewPayload } from './overviewStatus'

function makePayload(): OverviewPayload {
  return {
    name: 'Procurement2',
    entity: 'Global Bank',
    period: '',
    next: 'testing',
    fork: false,
    needs_a_person: { count: 0, items: [] },
    sections: [
      {
        id: 'sources',
        label: 'Sources',
        rows: [{ id: 'documents', label: 'Documents', state: 'done', figures: ['13'], empty: false }],
      },
      {
        id: 'workpapers',
        label: 'Work',
        rows: [{ id: 'testing', label: 'Testing', state: 'next', figures: ['0/45 run', '0 exceptions'], empty: false }],
      },
    ],
  }
}

function makeRun(overrides: Partial<AgentRun> = {}): AgentRun {
  return {
    id: '20261215-115000-abcdef',
    engine: 'workflow',
    workspace_id: 'WS-1',
    parent_run_id: null,
    chat_id: 'chat_1',
    kind: 'audit',
    mode: 'auto',
    context: {},
    command: {
      id: 'cmd_1',
      source: 'chat',
      text: 'Draft tests for the RCM rows',
      goal_template: null,
      submitted_at: '2026-12-15T06:50:00Z',
      status: 'executing',
      parent_command_id: null,
    },
    status: 'executing',
    created: '2026-12-15T06:50:00Z',
    started: '2026-12-15T06:50:02Z',
    finished: null,
    activity: {
      phase: 'workflow.tests',
      label: 'Executable test specifications',
      detail: null,
      current: 12,
      total: 41,
      attempt: null,
      task_id: 'workflow:tests',
      action_id: null,
      started_at: '2026-12-15T06:50:02Z',
      updated_at: '2026-12-15T06:50:10Z',
      waiting_on: null,
      model_calls_active: 1,
      model_started_at: '2026-12-15T06:50:10Z',
    },
    usage: { llm_turns: 4, tool_calls: 0 },
    plan: { stages: [] },
    approvals: [],
    messages: [],
    artifacts: [],
    findings: [],
    summary_markdown: null,
    warnings: [],
    error: null,
    execution_plan: {
      source: 'graph',
      summary: 'Draft tests for the RCM rows',
      reused: [],
      reused_summary: '',
      steps: [
        { id: 'cycle', title: 'Cycle design', status: 'done' },
        { id: 'tests', title: 'Executable test specifications', status: 'running' },
        { id: 'rollup', title: 'Results and observations', status: 'pending' },
      ],
    },
    ...overrides,
  }
}

function mountOverview(activeRun: AgentRun | null = null) {
  const payload = makePayload()
  const sections = overviewSections(payload, buildRail(null, 0))
  return mount(OverviewStatus, {
    props: {
      workspaceId: 'WS-1',
      payload,
      sections,
      create: null,
      recentChatTitle: 'Draft the APM.',
      activeRun,
    },
    global: {
      plugins: [PrimeVue],
      directives: { tooltip: () => {} },
      stubs: {
        RouterLink: { template: '<a><slot /></a>' },
        Menu: true,
      },
    },
  })
}

describe('OverviewStatus active run banner', () => {
  it('hides the banner when no run is active', () => {
    const wrapper = mountOverview(null)
    expect(wrapper.find('.run-banner').exists()).toBe(false)
  })

  it('shows live run status, activity, stage progress, and controls when a run is underway', async () => {
    const wrapper = mountOverview(makeRun())
    const banner = wrapper.find('.run-banner')
    expect(banner.exists()).toBe(true)
    expect(banner.classes()).toContain('run-banner--working')
    expect(banner.text()).toContain('Working')
    expect(banner.text()).toContain('Draft tests for the RCM rows')
    expect(banner.text()).toContain('Executable test specifications (12/41)')
    expect(banner.text()).toContain('1/3 stages settled')

    await banner.find('[aria-label="Pause run"]').trigger('click')
    await banner.find('[aria-label="Stop run"]').trigger('click')
    await banner.find('.run-banner__open').trigger('click')

    expect(wrapper.emitted('pause-run')).toHaveLength(1)
    expect(wrapper.emitted('stop-run')).toHaveLength(1)
    expect(wrapper.emitted('open-run')).toHaveLength(1)
  })

  it('switches to warning styling and Review now when a run awaits approval', () => {
    const wrapper = mountOverview(makeRun({ status: 'awaiting_approval' }))
    const banner = wrapper.find('.run-banner')
    expect(banner.classes()).toContain('run-banner--warn')
    expect(banner.text()).toContain('Needs approval')
    expect(banner.find('.run-banner__open').text()).toContain('Review now')
  })

  it('renders Testing card with specified, run | exceptions, waiting, and data/doc pills', () => {
    const payload = makePayload()
    const testingRow = payload.sections[1].rows.find(row => row.id === 'testing')!
    testingRow.figures = ['48/56 run', '12 exceptions']
    testingRow.testing = {
      specified: 56,
      data_tests: 29,
      doc_tests: 27,
      run: 48,
      exceptions: 12,
      waiting_evidence: 8,
      concluded_unrun: 0,
    }
    const sections = overviewSections(payload, buildRail(null, 0))
    const wrapper = mount(OverviewStatus, {
      props: {
        workspaceId: 'WS-1',
        payload,
        sections,
        create: null,
        recentChatTitle: undefined,
        activeRun: null,
      },
      global: {
        plugins: [PrimeVue],
        directives: { tooltip: () => {} },
        stubs: {
          RouterLink: {
            props: ['to'],
            template: '<a :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
          },
          Menu: true,
        },
      },
    })

    const card = wrapper.find('.stat-card')
    expect(card.text()).toContain('56')
    expect(card.text()).toContain('tests specified')
    expect(card.text()).toContain('48 run')
    expect(card.text()).toContain('12 exceptions')
    expect(card.text()).toContain('8 waiting for evidence')

    const pills = card.findAll('.testing-pill')
    expect(pills).toHaveLength(2)
    expect(pills[0].text()).toContain('29')
    expect(pills[0].text()).toContain('data tests')
    expect(pills[0].attributes('data-to')).toContain('data-tests')
    expect(pills[1].text()).toContain('27')
    expect(pills[1].text()).toContain('doc tests')
    expect(pills[1].attributes('data-to')).toContain('doc-tests')
  })
})
