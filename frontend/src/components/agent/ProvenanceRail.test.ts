import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import ProvenanceRail from './ProvenanceRail.vue'

/**
 * The rail groups a flat context manifest into the order a reviewer reads it:
 * the files they recognise, then the tables behind a count, then the
 * templates and prior drafts that say what the step was rather than what it
 * rested on. These pin the grouping and the reasons, not the prose.
 */

vi.mock('../../composables/useWorkspaceNavigation', () => ({
  useWorkspaceNav: () => ({ push: vi.fn(), target: () => '/', to: () => '/' }),
}))

const responses: Record<string, unknown> = {}

vi.mock('../../api', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: (url: string) => {
      const key = url.includes('/provenance') ? 'provenance' : 'documents'
      return Promise.resolve(responses[key])
    },
  },
}))

function selection(sourceId: string, sourceType: string, sourceRef: string, kind: string, characters = 100) {
  return {
    source_id: sourceId,
    source_type: sourceType,
    source_ref: sourceRef,
    representation: { kind },
    supplied_size: { characters, estimated_tokens: characters / 4, items: 1, media_items: 0 },
  }
}

function omission(sourceId: string, reason: string, sourceRef: string | null = null) {
  return { source_id: sourceId, source_ref: sourceRef, source_hash: null, reason }
}

const DOCUMENTS = [
  { id: 'd1', source: 'Procurement SOP Extracts.docx', title: 'procurement_sop_extracts', category: 'policy' },
  { id: 'd2', source: 'Minutes of Meeting - CFO.docx', title: 'minutes_of_meeting_cfo', category: 'minutes' },
  { id: 'v1', source: 'PO2024004_Purchase_Order.pdf', title: 'po2024004_purchase_order', category: 'voucher' },
]

const SELECTOR_DECLINED = "Local selector strategy 'lexical' did not match the candidate."

async function render(context: Record<string, unknown>) {
  responses.documents = { items: DOCUMENTS }
  responses.provenance = {
    state: 'attributed',
    unit: { stage_title: 'Audit planning memorandum', capability: 'planning.apm_ready' },
    model: {},
    proposal: {},
    receipt: { state: 'unavailable', reason: 'none' },
    context: { state: 'available', selections: [], omissions: [], truncations: [], ...context },
  }
  const wrapper = mount(ProvenanceRail, {
    props: { workspaceId: 'ws', artifactRef: 'planning:apm' },
  })
  await flushPromises()
  return wrapper
}

describe('ProvenanceRail source grouping', () => {
  it('leads with named documents and folds tables behind a count', async () => {
    const wrapper = await render({
      selections: [
        selection('planning_context', 'planning', 'planning:context', 'planning_context'),
        selection('table_metadata', 'tables', 'table:po_data', 'table_metadata'),
        selection('table_profiles', 'tables', 'table:po_data', 'table_profile'),
        selection('table_metadata', 'tables', 'table:invoice_data', 'table_metadata'),
        selection('documents', 'documents', 'document:d1', 'summary'),
      ],
    })

    const text = wrapper.text()
    // The file the auditor recognises, not `document:d1`.
    expect(text).toContain('Procurement SOP Extracts.docx')
    expect(text).not.toContain('document:d1')
    // Two tables, though three selections named them.
    expect(text).toContain('2 tables')
    // Collapsed groups keep their rows out of the way until asked for.
    expect(text).not.toContain('po_data')
    expect(text).toContain('1 other source')
    // Documents come before the collapsed groups.
    expect(text.indexOf('Procurement SOP')).toBeLessThan(text.indexOf('2 tables'))
    expect(text.indexOf('2 tables')).toBeLessThan(text.indexOf('1 other source'))
  })

  it('merges a table selected for both its metadata and its profile into one row', async () => {
    const wrapper = await render({
      selections: [
        selection('table_metadata', 'tables', 'table:po_data', 'table_metadata', 900),
        selection('table_profiles', 'tables', 'table:po_data', 'table_profile', 2100),
      ],
    })
    await wrapper.find('.group-head.toggle').trigger('click')

    const rows = wrapper.findAll('.group-body .source')
    expect(rows).toHaveLength(1)
    expect(rows[0].text()).toContain('po_data')
    expect(rows[0].text()).toContain('table metadata · table profile')
    // Character and token telemetry stay off auditor views.
    expect(rows[0].text()).not.toContain('chars')
    expect(rows[0].text()).not.toContain('tokens')
  })

  it('names supporting context by what it is, not by its ref', async () => {
    const wrapper = await render({
      selections: [selection('apm_template', 'template', 'template:apm', 'artifact_template')],
    })
    await wrapper.find('.group-head.toggle').trigger('click')

    const row = wrapper.find('.group-body .source')
    expect(row.text()).toContain('Artifact template')
    // The ref stays, one line down, so the row is still identifiable.
    expect(row.text()).toContain('template:apm')
  })
})

describe('ProvenanceRail withheld tally', () => {
  it('counts what was withheld instead of naming it', async () => {
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      omissions: [
        omission('documents', SELECTOR_DECLINED, 'document:v1'),
        omission('documents', SELECTOR_DECLINED, 'document:d2'),
      ],
    })

    const withheld = wrapper.findAll('.card').find(card => card.text().startsWith('Not supplied'))
    expect(withheld).toBeTruthy()
    const text = withheld!.text()
    // One line: how many, and why.
    expect(withheld!.findAll('.tally')).toHaveLength(1)
    expect(text).toContain('2 documents')
    expect(text).toContain("Outside this step's scope")
    // The roster is the point of the change: no file is named here.
    expect(text).not.toContain('PO2024004_Purchase_Order.pdf')
    expect(text).not.toContain('Minutes of Meeting - CFO.docx')
    // Never the selector implementation.
    expect(text).not.toContain('did not match')
  })

  it('tallies separately per reason and per kind of source', async () => {
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      omissions: [
        omission('methodology', 'Optional context source is unavailable.'),
        omission('population_summary', 'Global or per-source size limit reached.', 'workspace:populations'),
        omission('documents', SELECTOR_DECLINED, 'document:v1'),
      ],
    })

    const withheld = wrapper.findAll('.card').find(card => card.text().startsWith('Not supplied'))!
    const rows = withheld.findAll('.tally').map(row => row.text())
    expect(rows).toHaveLength(3)
    // Losses and capacity facts lead, then scope decisions; an optional source
    // nobody supplied is last and is never called unavailable — it is the
    // ordinary case, not a shortfall.
    expect(rows[0]).toContain('Past the size limit')
    expect(rows[1]).toContain("Outside this step's scope")
    expect(rows[1]).toContain('1 document')
    expect(rows[2]).toContain('Optional, none given')
    expect(withheld.text()).not.toContain('Not available')
    expect(withheld.text()).not.toContain('Methodology')
  })

  it('reports a truncation as cut short, with what the group lost', async () => {
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      truncations: [{
        source_id: 'documents',
        source_ref: 'document:d2',
        reason: 'Global or per-source character/token limit reached.',
        original_size: { characters: 8000, estimated_tokens: 2000, items: 1, media_items: 0 },
        supplied_size: { characters: 4000, estimated_tokens: 1000, items: 1, media_items: 0 },
      }],
    })

    const withheld = wrapper.findAll('.card').find(card => card.text().startsWith('Not supplied'))!
    const text = withheld.text()
    expect(text).toContain('1 document')
    expect(text).toContain('Cut short')
    expect(text).toContain('50% supplied')
    expect(text).not.toContain('chars')
    expect(text).not.toContain('Minutes of Meeting - CFO.docx')
  })
})

describe('ProvenanceRail trust verdict', () => {
  it('does not call a scope decision unsupported', async () => {
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      omissions: [omission('documents', SELECTOR_DECLINED, 'document:v1')],
    })

    const trust = wrapper.findAll('.card').find(card => card.text().startsWith('Coverage'))!
    expect(trust.text()).toContain('Everything this step selected was supplied in full')
    expect(trust.text()).toContain("1 source was outside this step's scope")
    expect(trust.text()).not.toContain('unsupported')
  })

  it('reserves "unsupported" for material that was actually cut short', async () => {
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      truncations: [{
        source_id: 'documents',
        source_ref: 'document:d2',
        reason: 'Global or per-source character/token limit reached.',
        original_size: { characters: 8000, estimated_tokens: 2000, items: 1, media_items: 0 },
        supplied_size: { characters: 4000, estimated_tokens: 1000, items: 1, media_items: 0 },
      }],
    })

    const trust = wrapper.findAll('.card').find(card => card.text().startsWith('Coverage'))!
    expect(trust.text()).toContain('1 source was cut short')
    expect(trust.text()).toContain('unsupported')
  })

  it('does not report an optional source nobody supplied as unavailable', async () => {
    // ``instruction`` is optional on five presets, so it is absent on nearly
    // every run. "1 source was not available" read as a shortfall on a run
    // that was simply given no instruction.
    const wrapper = await render({
      selections: [selection('documents', 'documents', 'document:d1', 'summary')],
      omissions: [omission('instruction', 'Optional context source is unavailable.')],
    })

    const trust = wrapper.findAll('.card').find(card => card.text().startsWith('Coverage'))!
    expect(trust.text()).toContain('Everything this step selected was supplied in full')
    expect(trust.text()).not.toContain('not available')
  })
})
