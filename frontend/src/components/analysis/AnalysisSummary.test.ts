import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import AnalysisSummary from './AnalysisSummary.vue'
import { api } from '../../api'
import type { AnalysisLastResult, AnalysisMemo, AnalysisMemoSummary, SavedAnalysis, WorkspaceSummary } from '../../types'

/**
 * The summary is a written work product with a provenance story, so it takes
 * the memorandum's page. What is worth holding is what the full-bleed version
 * could not say: where to jump to, which sections report an exception, what it
 * was written from, and what it left out.
 */

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { id: 'ws-1' }, query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

const MARKDOWN = [
  'The population is small — 52 invoices.',
  '',
  '## Data received and its limitations',
  '',
  'Six tables were received.',
  '',
  '## What the analysis found',
  '',
  '### 1. Invoices billed above approved amounts',
  '',
  'Three invoices exceed the linked PO total.',
  '',
  '```embed',
  'analysis: A-FAIL',
  'as: exception_table',
  'caption: 3 of 52 breach INVOICE_AMOUNT <= PO_TOTAL_AMOUNT',
  '```',
  '',
  '### 2. Nothing else',
  '',
  'Everything else was clean.',
].join('\n')

const workspace = { id: 'ws-1', name: 'Procurement', tables: [] } as unknown as WorkspaceSummary

function analysis(overrides: Partial<SavedAnalysis> = {}): SavedAnalysis {
  return {
    id: 'A-1', title: 'A procedure', kind: 'analytics', table: 'invoice_data', note: '',
    viz: {} as SavedAnalysis['viz'], source: 'ai', created: '',
    state: 'current', classification: 'clear',
    ...overrides,
  } as SavedAnalysis
}

const failing = analysis({
  id: 'A-FAIL',
  title: 'Invoiced amount exceeds the linked PO total',
  classification: 'exception',
  last_result: { exception_count: 3, population: 52, tested: 52 } as AnalysisLastResult,
})

function memo(overrides: Partial<AnalysisMemo> = {}): AnalysisMemo {
  return {
    id: 'current',
    title: 'EDA memo',
    tables: [],
    markdown: MARKDOWN,
    cited_analysis_ids: ['A-FAIL'],
    generated_at: '2026-09-01T17:17:12+00:00',
    run_id: 'run-1',
    stale: false,
    ...overrides,
  }
}

function summaryOf(value: AnalysisMemo): AnalysisMemoSummary {
  return {
    id: value.id, ref: `analysis_summary:${value.id}`, title: value.title, tables: value.tables,
    path: null, generated_at: value.generated_at, run_id: value.run_id, cited: value.cited_analysis_ids.length,
    stale: value.stale, unrepaired: value.unrepaired ?? [],
  }
}

const DrawerStub = {
  props: ['visible', 'header'],
  template: '<div v-if="visible" class="stub-drawer"><slot /></div>',
}

function render(analyses: SavedAnalysis[], value: AnalysisMemo | null = memo(), others: AnalysisMemo[] = []) {
  const all = [...(value ? [value] : []), ...others]
  vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
    if (url.includes('/analyses/memos')) return { items: all.map(summaryOf) } as never
    if (url.includes('/analyses/memo')) {
      const id = new URL(url, 'http://x').searchParams.get('id')
      const found = all.find(item => item.id === id)
      if (!found) throw new Error('none')
      return found as never
    }
    return {} as never
  })
  return mount(AnalysisSummary, {
    props: { workspace, analyses },
    global: {
      stubs: {
        Drawer: DrawerStub,
        MemoView: { props: ['entries', 'eyebrow', 'cover'], template: '<div class="stub-memo" />' },
        Select: {
          props: ['modelValue', 'options'],
          emits: ['update:modelValue'],
          template: '<div class="stub-select"><button v-for="o in options" :key="o.value" @click="$emit(\'update:modelValue\', o.value)">{{ o.label }}</button></div>',
        },
      },
      directives: { tooltip: {} },
    },
  })
}

afterEach(() => vi.restoreAllMocks())

describe('AnalysisSummary', () => {
  it('gives the memo a Contents dropdown with collapsible subsections', async () => {
    const wrapper = render([failing, analysis()])
    await flushPromises()

    await wrapper.find('.outline-trigger').trigger('click')
    expect(wrapper.findAll('.outline .entry').map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))).toEqual([
      '1 Data received and its limitations',
      '2 What the analysis found',
    ])

    await wrapper.find('.outline__expand').trigger('click')
    expect(wrapper.findAll('.outline .entry').map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))).toEqual([
      '1 Data received and its limitations',
      '2 What the analysis found',
      '1 Invoices billed above approved amounts',
      '2 Nothing else',
    ])
  })

  it('marks the sections that rest on an exception and rolls the mark up when collapsed', async () => {
    const wrapper = render([failing, analysis()])
    await flushPromises()

    await wrapper.find('.outline-trigger').trigger('click')
    // Collapsed parent h2 inherits the bad dot from its exception child.
    const collapsedMarked = wrapper.findAll('.entry').filter(node => node.find('.mark').exists())
    expect(collapsedMarked.map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))).toEqual(['2 What the analysis found'])

    await wrapper.find('.outline__expand').trigger('click')
    const marked = wrapper.findAll('.entry').filter(node => node.find('.mark').exists())
    expect(marked.map(node => node.findAll('.num, .text').map(part => part.text()).join(' '))).toEqual(['1 Invoices billed above approved amounts'])
  })

  it('says what it cites and what it does not inside the Cited drawer', async () => {
    const wrapper = render([failing, analysis({ id: 'A-QUIET', title: 'Quiet one' })])
    await flushPromises()

    await wrapper.find('.rail-trigger').trigger('click')
    const cards = wrapper.findAll('.card')
    expect(cards[0].text()).toContain('1 of 2')
    expect(cards[0].text()).toContain('Invoiced amount exceeds the linked PO total')
    expect(cards[1].text()).toContain('Quiet one')
  })

  it('names an uncited procedure that found something in the banner and drawer badge', async () => {
    const uncitedFail = analysis({
      id: 'A-LOOSE',
      classification: 'exception',
      last_result: { exception_count: 2 } as AnalysisLastResult,
    })
    const wrapper = render([failing, uncitedFail])
    await flushPromises()

    expect(wrapper.find('.verdict-bar').exists()).toBe(false)
    expect(wrapper.find('.memo-banner').text()).toContain('1 procedure with findings not cited')
    expect(wrapper.find('.rail-trigger .rail-badge').text()).toBe('1')
  })

  it('qualifies a summary whose procedures no longer stand', async () => {
    const wrapper = render([analysis({ id: 'A-STALE', state: 'stale' })])
    await flushPromises()

    expect(wrapper.find('.memo-banner .stale').text())
      .toContain('1 procedure needs a run before regenerating')
  })

  it('offers no picker with one memo', async () => {
    const wrapper = render([failing])
    await flushPromises()

    expect(wrapper.find('.stub-select').exists()).toBe(false)
  })

  it('picks between memos and regenerates a scoped one over its own tables', async () => {
    const quiet = analysis({ id: 'A-QUIET', title: 'Quiet one' })
    const scopedMemo = memo({
      id: 'M-TX', title: 'EDA memo – transactions', tables: ['transactions'],
      analysis_ids: ['A-FAIL'], stale: true,
    })
    const wrapper = render([failing, quiet], memo(), [scopedMemo])
    await flushPromises()

    const options = wrapper.findAll('.stub-select button')
    expect(options.map(node => node.text())).toEqual(['EDA memo', 'EDA memo – transactions · stale'])
    await wrapper.find('.rail-trigger').trigger('click')
    expect(wrapper.find('.rail').text()).toContain('1 of 2')

    await options[1].trigger('click')
    await flushPromises()

    // A memo over some tables answers for the procedures resting on them.
    expect(wrapper.find('.rail').text()).toContain('1 of 1')
    await wrapper.findAll('button').find(node => node.text() === 'Regenerate')!.trigger('click')
    expect(wrapper.emitted('regenerate')?.at(-1)).toEqual([['transactions']])
  })

  it('offers to write one where there is none', async () => {
    const wrapper = render([analysis()], null)
    await flushPromises()

    expect(wrapper.text()).toContain('No analysis summary yet')
    expect(wrapper.emitted('loaded')?.at(-1)).toEqual([false])
  })
})
