import { flushPromises, mount } from '@vue/test-utils'
import * as PrimeVueToast from 'primevue/usetoast'
import { describe, expect, it, vi } from 'vitest'

import PrimeVue from 'primevue/config'

import { api } from '../api'
import type { AuditReport, WorkspaceSummary } from '../types'
import ReportView from './ReportView.vue'

const PrimeVueToastSymbol = (
  PrimeVueToast as unknown as { PrimeVueToastSymbol: symbol }
).PrimeVueToastSymbol

vi.mock('../composables/useWorkspaceNavigation', () => ({
  useWorkspaceNav: () => ({ replace: vi.fn(), push: vi.fn() }),
}))

vi.mock('../composables/useAgentRun', async () => {
  const { ref } = await import('vue')
  return {
    useAgentRun: () => ({
      isActive: ref(false), launchMode: ref('auto'),
      state: { panelMode: 'closed', status: { configured: true } },
      openPanel: vi.fn(),
      togglePanel: vi.fn(), onWorkspaceInvalidated: () => () => undefined,
    }),
  }
})

globalThis.ResizeObserver ??= class {
  observe() {} unobserve() {} disconnect() {}
} as unknown as typeof ResizeObserver

const MARKDOWN = [
  '# Internal Audit Report',
  'A review of procurement.',
  '## A. Executive Summary',
  'F-0571DE and F-43AEAB were reported.',
  '### 3. Audit Conclusion',
  'Marginal.',
  '## B. Detailed Findings',
  '### One', '### Two', '### Three', '### Four', '### Five',
].join('\n\n')

const ISSUES = [
  { code: 'preliminary_label_missing', severity: 'error', message: 'Open fieldwork remains.', refs: [], source: 'deterministic' },
  { code: 'report_rating_unsupported', severity: 'error', message: 'No rating can be assigned.', refs: [], source: 'deterministic' },
  { code: 'duplicate_finding', severity: 'warning', message: 'F-43AEAB and F-999999 report near-identical findings.', refs: ['finding:F-43AEAB', 'finding:F-999999'], source: 'deterministic' },
  { code: 'finding_draft', severity: 'error', message: 'F-0571DE remains a draft.', refs: ['finding:F-0571DE'], source: 'deterministic' },
  { code: 'unsupported_finding', severity: 'error', message: 'F-0571DE lacks support.', refs: ['finding:F-0571DE'], source: 'deterministic' },
  { code: 'stale_evidence', severity: 'warning', message: 'F-43AEAB evidence moved.', refs: ['finding:F-43AEAB'], source: 'deterministic' },
]

function reportPayload(): AuditReport {
  return {
    markdown: MARKDOWN, generated_markdown: '', generated_at: '2026-09-03T12:01:00Z',
    generated_by_run: null, edited: false, updated: null, generation_warnings: ['One note.'],
    quality: {
      checked_at: '2026-09-05T06:47:00Z', issues: ISSUES, ok: false,
      counts: { error: 4, warning: 2, info: 0 },
    },
  } as unknown as AuditReport
}

const DrawerStub = {
  props: ['visible', 'header'],
  template: '<div v-if="visible" class="stub-drawer"><slot /></div>',
}

async function mountView() {
  vi.spyOn(api, 'get').mockImplementation((url: string) => {
    expect(url).toBe('/api/workspaces/WS-1/report/page')
    return Promise.resolve({
      report: reportPayload(),
      context: {
        statistics: { rcm_rows: 32, tests: 4, findings: 0, draft_findings: 18 },
        scope_limitations: [], draft_findings_excluded: ['F-0571DE'],
        preliminary: true, completion: { coverage: { rows_without_tests: ['R1', 'R2'] } },
      },
      findings: [
        { id: 'F-0571DE', title: 'One', rcm_refs: [], test_refs: ['T'], evidence_refs: [{ id: 'E' }], management_response: 'x', cause_pending: false, auditor_confirmed: false },
        { id: 'F-43AEAB', title: 'Two', rcm_refs: ['R'], test_refs: ['T'], evidence_refs: [{ id: 'E' }], evidence_warnings: ['moved'], management_response: 'x', cause_pending: false, auditor_confirmed: true },
      ],
    })
  })
  const wrapper = mount(ReportView, {
    props: { workspace: { id: 'WS-1', name: 'Procurement' } as WorkspaceSummary },
    global: {
      plugins: [PrimeVue],
      provide: { [PrimeVueToastSymbol]: { add: vi.fn() } },
      stubs: { MarkdownEditor: true, Drawer: DrawerStub },
    },
  })
  await flushPromises()
  return wrapper
}

describe('ReportView', () => {
  it('builds the outline from the headings and collapses subsections until expanded', async () => {
    const wrapper = await mountView()
    await wrapper.find('.outline-trigger').trigger('click')

    // Top-level headings lead; h3 subsections stay collapsed until expanded.
    const topLevel = wrapper.findAll('.outline .entry').map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))
    expect(topLevel).toEqual([
      'Internal Audit Report', 'A Executive Summary', 'B Detailed Findings',
    ])
    // The excluded findings are marked where the reader meets them.
    expect(wrapper.find('.outline .badge').text()).toBe('Excluded')

    await wrapper.find('.outline__expand').trigger('click')
    const expanded = wrapper.findAll('.outline .entry').map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))
    expect(expanded.slice(0, 3)).toEqual([
      'Internal Audit Report', 'A Executive Summary', '3 Audit Conclusion',
    ])
    expect(expanded).toContain('… 2 more')
  })

  it('attaches each report issue to the heading it is about', async () => {
    const wrapper = await mountView()
    const strips = wrapper.findAll('.issue-strip')

    expect(strips).toHaveLength(3)
    // The whole-draft fact sits under the title; the rating under the conclusion;
    // the duplicate-finding advisory under Detailed Findings.
    const title = wrapper.find('#internal-audit-report').element.parentElement
    expect(title?.querySelector('.issue-strip')?.textContent)
      .toContain('Missing preliminary label')
    expect(strips[1].text()).toContain('Unsupported rating')
    expect(strips[2].text()).toContain('Possible duplicate finding')
    expect(strips[2].text()).toContain('F-43AEAB and F-999999')
  })

  it('lists excluded findings separately from finding warnings and duplicate-finding advisories', async () => {
    const wrapper = await mountView()
    await wrapper.find('.rail-trigger').trigger('click')
    const rows = wrapper.findAll('.issue-row.finding')

    // One excluded finding (F-0571DE) and one included finding with stale evidence (F-43AEAB).
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('F-0571DE')
    // The words are the register's own.
    expect(rows[0].text()).toContain('unconfirmed')
    expect(rows[0].text()).toContain('no risk')
    expect(rows[1].text()).toContain('F-43AEAB')
    expect(rows[1].text()).toContain('evidence moved')
    // Duplicate-finding warning stays under About the report and shows both finding ids.
    expect(wrapper.text()).toContain('Possible duplicate finding · F-43AEAB, F-999999')
  })

  it('shows the preliminary banner above the sheet and issue counts in the drawer', async () => {
    const wrapper = await mountView()

    expect(wrapper.find('.verdict-bar').exists()).toBe(false)
    expect(wrapper.find('.preliminary').text()).toContain('2 untested risks')
    expect(wrapper.find('.rail-trigger').text()).toContain('Issues')
    expect(wrapper.find('.rail-trigger .rail-badge').text()).toBe('5')

    await wrapper.find('.rail-trigger').trigger('click')
    expect(wrapper.text()).toContain('About the report · 3')
    expect(wrapper.text()).toContain('Excluded findings · 1')
    expect(wrapper.text()).toContain('Finding warnings · 1')
  })

  it('shows authorship on the cover without duplicating a Written rail card', async () => {
    const wrapper = await mountView()
    await wrapper.find('.rail-trigger').trigger('click')

    expect(wrapper.text()).toContain('Generated')
    expect(wrapper.text()).toContain('Assistant')
    expect(wrapper.findAll('.card').some(card => card.text().startsWith('Written'))).toBe(false)
  })
})
