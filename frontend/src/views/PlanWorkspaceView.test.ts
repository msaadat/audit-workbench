import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { defineComponent, h, reactive } from 'vue'

import PlanWorkspaceView from './PlanWorkspaceView.vue'
import { api } from '../api'
import type { PlanAssessment, PlanMethodologyPayload } from '../planTypes'
import type { RailSection } from '../components/shell/binderRail'

// The plan keeps its section in `?tab=`; the route is reactive so the page
// follows a navigation the way it does under the real router.
const mockRoute = reactive({ fullPath: '/plan/ws_plan1', path: '/plan/ws_plan1', query: {} as Record<string, string> })
let navTicket = 0
let asyncNav = false
function navigate(to: { query?: Record<string, unknown> }) {
  const nextQuery = Object.fromEntries(
    Object.entries(to.query ?? {}).filter(([, value]) => value !== undefined).map(([key, value]) => [key, String(value)]),
  )
  if (!asyncNav) {
    mockRoute.query = nextQuery
    return Promise.resolve()
  }
  const ticket = ++navTicket
  return Promise.resolve().then(() => {
    if (ticket === navTicket) mockRoute.query = nextQuery
  })
}
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: navigate, replace: navigate }),
  useRoute: () => mockRoute,
}))

/** The rail, reduced to a button per section that navigates as its row does. */
const RailStub = defineComponent({
  props: { sections: { type: Array as () => RailSection[], default: () => [] }, routeFor: { type: Function, required: true } },
  setup(props) {
    return () => h('nav', props.sections.flatMap(section => section.entries.map(entry =>
      h('button', {
        'data-tab': entry.id,
        class: { 'plan-tab--active': mockRoute.query.tab === entry.id },
        onClick: () => navigate(props.routeFor(entry.link)),
      }, entry.label))))
  },
})
const globalMount = {
  plugins: [PrimeVue, ConfirmationService, ToastService],
  directives: { tooltip: {} },
  stubs: { BinderRail: RailStub },
}

const SAMPLE_METH: PlanMethodologyPayload = {
  methodology: {
    version: 1,
    name: 'FM Weighted-Sum',
    groups: [
      { id: 'IR', name: 'Inherent risk', aggregation: 'sum' },
      { id: 'CR', name: 'Control risk', aggregation: 'sum' },
    ],
    factors: [
      { id: 'materiality', group: 'IR', name: 'Materiality', scale_min: 1, scale_max: 10 },
      { id: 'control_env', group: 'CR', name: 'Control Env', scale_min: 1, scale_max: 10 },
    ],
    score_formula: 'round(IR * 0.8 + CR * 0.2)',
    rating_rule: 'bands',
    ratings: [
      { id: 'H', label: 'High', min_score: 7, cycle_years: 1, colour: '#DC2626' },
      { id: 'M', label: 'Medium', min_score: 4, cycle_years: 3, colour: '#D97706' },
      { id: 'L', label: 'Low', min_score: 0, cycle_years: 5, colour: '#16A34A' },
    ],
    override: { allowed: true, justification_required: true, direction: 'any' },
    coverage: { never_audited: 'due', engagement_rating: 'highest', engagement_due: 'any_unit_due' },
    opinions: ['Satisfactory', 'Fair'],
    plan_line_types: ['Risk-based', 'Regulatory'],
    coverage_scenarios: [],
  },
  effective_weights: [
    { group_id: 'IR', name: 'Inherent risk', aggregation: 'sum', factor_count: 1, min_group_value: 1, max_group_value: 10, max_contribution: 8, span_contribution: 7.2, effective_share: 0.8 },
  ],
  versions: [{ version: 1, name: 'FM Weighted-Sum', rating_rule: 'bands', factor_count: 2, group_count: 2 }],
}

const SAMPLE_ASSESSMENT: PlanAssessment = {
  year: 2026,
  as_of: '2025-12-15',
  methodology_version: 1,
  latest_methodology_version: 1,
  methodology_outdated: false,
  carried_from_year: null,
  locked: false,
  locked_at: null,
  locked_by: null,
  methodology: SAMPLE_METH.methodology!,
  units: [
    {
      id: 'u1',
      business_group: 'Finance',
      name: 'Regulatory Reporting',
      engagement: 'Finance Audit',
      description: '',
      materiality_basis: '',
      in_scope: true,
      factors: { materiality: 9, control_env: 8 },
      factor_notes: {},
      rationale: 'High regulatory exposure',
      group_totals: { IR: 9, CR: 8 },
      score: 9,
      computed_rating: 'H',
      override: null,
      override_justification: '',
      final_rating: 'H',
      last_audit_year: 2023,
      last_audit_opinion: 'Satisfactory',
      years_since: 3,
      cycle_years: 1,
      due: true,
      deferred: false,
      scoped_in: false,
      coverage: 'planned',
    },
  ],
  history: [{ id: 'h1', unit_id: 'u1', year: 2023, opinion: 'Satisfactory', engagement: 'Finance Audit' }],
  drivers: [],
  plan_lines: [
    {
      id: 'due:finance-audit',
      origin: 'due',
      title: 'Finance Audit',
      type: 'Risk-based',
      unit_ids: ['u1'],
      unit_names: ['Regulatory Reporting'],
      unit_count: 1,
      rating: 'H',
      last_audit_year: 2023,
      reason: 'Due under coverage cycle',
      frequency: 'one_off',
      occurrence_count: null,
      due_days_after_period: null,
      occurrences: [],
      entities: 1,
      recurring: false,
      notes: '',
      status: 'planned',
    },
  ],
  deferrals: [],
  approved_plan_snapshot: null,
  amendments: [],
  summary: {
    year: 2026,
    total_units: 1,
    in_scope_units: 1,
    due_units: 1,
    deferred_units: 0,
    rating_counts: { H: 1, M: 0, L: 0 },
    override_counts: { H: 0, M: 0, L: 0 },
    coverage_counts: { planned: 1, covered_last_year: 0, subsequent: 0, out_of_scope: 0 },
    planned_lines: 1,
    due_lines: 1,
    scoped_in_lines: 0,
    other_lines: 0,
    cancelled_lines: 0,
    deferred_count: 0,
  },
  active_scenario_id: null,
  cycle_years: { H: 1, M: 3, L: 5 },
  changed_cells: {},
}

describe('PlanWorkspaceView', () => {
  beforeEach(() => {
    mockRoute.query = {}
    asyncNav = false
    vi.restoreAllMocks()
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })
  })

  it('lands on Plan dashboard when setup is complete, supports grouped columns and At a glance view', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url === '/api/workspaces/ws_plan1') {
        return { id: 'ws_plan1', revision: 1, name: 'FM Audit Plan', description: 'Annual universe', created: '2026-01-01', tables: [] }
      }
      if (url === '/api/workspaces/ws_plan1/documents') return { items: [] }
      if (url === '/api/plan/ws_plan1/methodology') return SAMPLE_METH
      if (url === '/api/plan/ws_plan1/assessments') {
        return {
          assessments: [
            { year: 2026, as_of: '2025-12-15', methodology_version: 1, carried_from_year: null, locked: false, locked_at: null, summary: SAMPLE_ASSESSMENT.summary },
          ],
        }
      }
      if (url === '/api/plan/ws_plan1/assessments/2026') return SAMPLE_ASSESSMENT
      if (url === '/api/plan/ws_plan1/assessments/2026/dashboard') {
        return {
          year: 2026,
          locked: false,
          history_synced: false,
          headline: {
            planned_lines: 1,
            completed_total: 0,
            overdue_occurrences: 0,
            not_started: 1,
            planning: 0,
            fieldwork: 0,
            reporting: 0,
            completed: 0,
            completed_outside: 0,
            deferred: 0,
            cancelled: 0,
            inaccessible: 0,
          },
          by_rating: [
            { rating: 'H', label: 'High', total: 1, completed: 0, in_progress: 0, not_started: 1, status_counts: { not_started: 1 } },
          ],
          by_origin: [
            { origin: 'due', label: 'Due (risk-based)', total: 1, completed: 0, share: 1 },
          ],
          by_type: [{ type: 'Risk-based', total: 1, completed: 0, share: 1 }],
          approved_baseline: null,
          amendments: [],
          coverage: { planned: 1, covered_last_year: 0, subsequent: 0, out_of_scope: 0 },
          heat_list: [
            { business_group: 'Finance', total: 1, rating_counts: { H: 1, M: 0, L: 0 }, planned: 1, covered_last_year: 0, subsequent: 0, due: 1, completed_units: 0 },
          ],
          completed_vs_risk: [],
          plan_lines: [
            {
              ...SAMPLE_ASSESSMENT.plan_lines[0],
              business_groups: ['Finance'],
              execution_status: 'not_started',
              progress_summary: null,
              occurrences: [],
              occurrences_total: 0,
              occurrences_completed: 0,
              occurrences_overdue: 0,
              linked_workspace_id: null,
              linked_workspace_name: null,
              audit_rating: null,
              overdue: false,
              status_note: null,
              outside_opinion: null,
              outside_reason: null,
              deleted_note: null,
            },
          ],
          deferrals: [],
        }
      }
      if (url === '/api/plan/ws_plan1/assessments/2026/scenarios') return { scenarios: [] }
      if (url === '/api/plan/ws_plan1/assessments/2026/changes') return { changes: [] }
      if (url.startsWith('/api/workspaces/ws_plan1/agent/')) return { runs: [] }
      if (url.startsWith('/api/workspaces/ws_plan1/assistant/')) return { chats: [] }
      throw new Error(`Unexpected GET ${url}`)
    })

    const wrapper = mount(PlanWorkspaceView, {
      props: { id: 'ws_plan1' },
      global: globalMount,
    })
    await flushPromises()

    // Stage 3 (methodology + scored universe): lands directly on Plan dashboard
    expect(wrapper.text()).toContain('FM Audit Plan')
    expect(wrapper.text()).toContain('Finance Audit')
    expect(wrapper.text()).toContain('Progress by risk rating')
    expect(wrapper.text()).toContain('Universe coverage & heat list')
    // Documents and Assistant buttons live in the header
    expect(wrapper.text()).toContain('Documents')
    expect(wrapper.text()).toContain('Assistant')

    // Switch to Assessment tab
    await wrapper.find('button[data-tab="grid"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Regulatory Reporting')
    // Standalone revision box was removed in favor of the Assistant drawer
    expect(wrapper.text()).not.toContain('What changed this year?')

    // Columns are grouped by default (individual factor headers hidden)
    expect(wrapper.findAll('th.factor-hdr').length).toBe(0)
    // Expand all factors reveals Materiality & Control Env
    const expandBtn = wrapper.findAll('button').find(b => b.text().includes('Expand all factors'))
    expect(expandBtn).toBeDefined()
    await expandBtn!.trigger('click')
    expect(wrapper.findAll('th.factor-hdr').length).toBe(2)

    // Switch to At a glance BOD universe view
    const glanceBtn = wrapper.findAll('button.view-switch__btn').find(b => b.text().includes('At a glance'))
    expect(glanceBtn).toBeDefined()
    await glanceBtn!.trigger('click')
    expect(wrapper.text()).toContain('Planned for 2026')
    expect(wrapper.text()).toContain('Covered in 2025')
    expect(wrapper.text()).toContain('Planned for subsequent years')
    expect(wrapper.text()).toContain('Regulatory Reporting')

    // Switch to Top-down & Methodology tabs
    await wrapper.find('button[data-tab="drivers"]').trigger('click')
    expect(wrapper.text()).toContain('Top-down risk drivers')
    await wrapper.find('button[data-tab="methodology"]').trigger('click')
    // The methodology opens as a read view in plain words...
    expect(wrapper.text()).toContain('Share of score')
    expect(wrapper.text()).toContain('Score bands')
    expect(wrapper.text()).not.toContain('Effective group weights')
    // ...and editing starts a new version rather than changing the one in force.
    const editBtn = wrapper.findAll('button').find(b => b.text().includes('Edit as new version'))
    expect(editBtn).toBeDefined()
    await editBtn!.trigger('click')
    expect(wrapper.text()).toContain('Effective group weights')
    expect(wrapper.text()).toContain('Save as version 2')
  })

  it('lands on Methodology when no methodology exists', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url === '/api/workspaces/ws_empty') {
        return { id: 'ws_empty', revision: 0, name: 'Empty Plan', description: '', created: '2026-01-01', tables: [] }
      }
      if (url === '/api/workspaces/ws_empty/documents') return { items: [] }
      if (url === '/api/plan/ws_empty/methodology') return { methodology: null, effective_weights: [], versions: [] }
      if (url === '/api/plan/ws_empty/assessments') return { assessments: [] }
      if (url.startsWith('/api/workspaces/ws_empty/agent/')) return { runs: [] }
      if (url.startsWith('/api/workspaces/ws_empty/assistant/')) return { chats: [] }
      throw new Error(`Unexpected GET ${url}`)
    })
    const w1 = mount(PlanWorkspaceView, {
      props: { id: 'ws_empty' },
      global: globalMount,
    })
    await flushPromises()
    expect(w1.find('button[data-tab="methodology"]').classes()).toContain('plan-tab--active')
  })

  it('lands on Assessment grid when methodology exists but universe is empty', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url === '/api/workspaces/ws_nounits') {
        return { id: 'ws_nounits', revision: 1, name: 'No Units Plan', description: '', created: '2026-01-01', tables: [] }
      }
      if (url === '/api/workspaces/ws_nounits/documents') return { items: [] }
      if (url === '/api/plan/ws_nounits/methodology') return SAMPLE_METH
      if (url === '/api/plan/ws_nounits/assessments') {
        return {
          assessments: [
            { year: 2026, as_of: '2025-12-15', methodology_version: 1, carried_from_year: null, locked: false, locked_at: null, summary: { ...SAMPLE_ASSESSMENT.summary, total_units: 0, in_scope_units: 0 } },
          ],
        }
      }
      if (url === '/api/plan/ws_nounits/assessments/2026') return { ...SAMPLE_ASSESSMENT, units: [], plan_lines: [] }
      if (url === '/api/plan/ws_nounits/assessments/2026/dashboard') return null
      if (url === '/api/plan/ws_nounits/assessments/2026/scenarios') return { scenarios: [] }
      if (url === '/api/plan/ws_nounits/assessments/2026/changes') return { changes: [] }
      if (url.startsWith('/api/workspaces/ws_nounits/agent/')) return { runs: [] }
      if (url.startsWith('/api/workspaces/ws_nounits/assistant/')) return { chats: [] }
      throw new Error(`Unexpected GET ${url}`)
    })
    mockRoute.query = {} // another workspace opens on its own URL
    const w2 = mount(PlanWorkspaceView, {
      props: { id: 'ws_nounits' },
      global: globalMount,
    })
    await flushPromises()
    expect(w2.find('button[data-tab="grid"]').classes()).toContain('plan-tab--active')
  })

  it('opens a referenced driver document directly without dropping the doc query', async () => {
    asyncNav = true
    const assessmentWithDriver: PlanAssessment = {
      ...SAMPLE_ASSESSMENT,
      drivers: [
        {
          id: 'drv_1',
          area: 'Monetary policy',
          risk_factors: 'Rate repricing',
          assessment: 'Elevated earnings sensitivity',
          indicators: [],
          impacted_units: [],
          sources: ['doc_sbp'],
          external_sources: [],
        },
      ],
    }
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url === '/api/workspaces/ws_plan1') {
        return { id: 'ws_plan1', revision: 1, name: 'FM Audit Plan', description: '', created: '2026-01-01', kind: 'audit_plan', tables: [] }
      }
      if (url === '/api/workspaces/ws_plan1/documents') {
        return { items: [{ id: 'doc_sbp', title: 'SBP Monetary Policy Statement', source: 'sbp.pdf', pages: 4 }] }
      }
      if (url === '/api/plan/ws_plan1/methodology') return SAMPLE_METH
      if (url === '/api/plan/ws_plan1/assessments') {
        return {
          assessments: [
            { year: 2026, as_of: '2025-12-15', methodology_version: 1, carried_from_year: null, locked: false, locked_at: null, summary: SAMPLE_ASSESSMENT.summary },
          ],
        }
      }
      if (url === '/api/plan/ws_plan1/assessments/2026') return assessmentWithDriver
      if (url === '/api/plan/ws_plan1/assessments/2026/dashboard') return null
      if (url === '/api/plan/ws_plan1/assessments/2026/scenarios') return { scenarios: [] }
      if (url === '/api/plan/ws_plan1/assessments/2026/changes') return { changes: [] }
      if (url.startsWith('/api/workspaces/ws_plan1/agent/')) return { runs: [] }
      if (url.startsWith('/api/workspaces/ws_plan1/assistant/')) return { chats: [] }
      throw new Error(`Unexpected GET ${url}`)
    })

    const DocumentsTabStub = defineComponent({
      name: 'DocumentsTab',
      setup() {
        return () => h('div', { class: 'docs-stub', 'data-doc': mockRoute.query.doc || '' })
      },
    })

    const wrapper = mount(PlanWorkspaceView, {
      props: { id: 'ws_plan1' },
      global: {
        ...globalMount,
        stubs: { ...globalMount.stubs, DocumentsTab: DocumentsTabStub },
      },
    })
    await flushPromises()

    await wrapper.find('button[data-tab="drivers"]').trigger('click')
    await flushPromises()

    const docBtn = wrapper.findAll('button.ext-source-link').find(b => b.text().includes('SBP Monetary Policy Statement'))
    expect(docBtn).toBeDefined()
    await docBtn!.trigger('click')
    await flushPromises()

    expect(mockRoute.query).toEqual({ tab: 'documents', doc: 'doc_sbp' })
    expect(wrapper.find('.docs-stub').attributes('data-doc')).toBe('doc_sbp')
  })
})
