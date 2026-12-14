import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { answerSegments } from './chatAnswer'
import { groupTurns, receiptLine } from './chatTurns'
import type { TranscriptItem } from './chatTurns'
import PlanSteps from './PlanSteps.vue'
import { groupStageUnits, humanizeError } from './planSteps'
import { linkRefsInHtml, refTarget } from './refLinks'
import { isReplyTurn } from './replyTurn'

const user = (id: string): TranscriptItem => ({
  id, turn_id: id, type: 'message', derived: false, role: 'user', kind: 'text',
  content: id, created_at: '', ordinal: 1, state: 'complete',
} as unknown as TranscriptItem)

const said = (id: string, turn: string, extra: Record<string, unknown> = {}): TranscriptItem => ({
  id, turn_id: turn, type: 'message', derived: true, role: 'assistant', kind: 'text',
  content: id, created_at: '', ordinal: 0, state: 'complete', run_id: 'r1', ...extra,
} as unknown as TranscriptItem)

const run = (id: string, turn: string, extra: Record<string, unknown> = {}): TranscriptItem => ({
  id: `run:${id}`, run_id: id, turn_id: turn, type: 'run', status: 'completed', ...extra,
} as unknown as TranscriptItem)

const options = { isReply: () => false, isEmptyMilestone: () => false }

describe('a transcript read as turns', () => {
  it('keeps the last reply as the answer and folds what was said on the way', () => {
    const [turn] = groupTurns([
      user('m1'),
      said('run:r1:plan_line', 'm1'),
      said('working', 'm1'),
      said('with a table', 'm1', { artifact_ids: ['art_1'] }),
      run('r1', 'm1'),
      said('the answer', 'm1'),
    ], options)

    expect(turn.message?.id).toBe('m1')
    expect(turn.runs.map(item => item.id)).toEqual(['run:r1'])
    expect(turn.answers.map(item => item.id)).toEqual(['with a table', 'the answer'])
    expect(turn.activity.map(item => item.id)).toEqual(['run:r1:plan_line', 'working'])
  })

  it('starts a turn at every message the auditor typed', () => {
    const turns = groupTurns([user('m1'), said('a1', 'm1'), user('m2'), said('a2', 'm2')], options)

    expect(turns.map(turn => [turn.id, turn.answers.map(item => item.id)])).toEqual([
      ['m1', ['a1']], ['m2', ['a2']],
    ])
  })

  it('draws a decision still owed in full and one already made as a line', () => {
    const interaction = (id: string, status: string, response: unknown) => ({
      id, turn_id: 'm1', type: 'interaction', run_id: 'r1',
      interaction: { id, prompt: 'Which register?', status, response },
    } as unknown as TranscriptItem)
    const [turn] = groupTurns([
      user('m1'),
      interaction('i1', 'resolved', { choice: 'REG-1', text: 'Outsourcing Circular' }),
      interaction('i2', 'pending', null),
    ], options)

    expect(turn.attention.map(item => item.id)).toEqual(['i2'])
    expect(turn.receipts.map(item => receiptLine(item))).toEqual(['Which register? — Outsourcing Circular'])
  })
})

describe('a reply with results placed in it', () => {
  it('splits at each fence, in order, with its caption', () => {
    expect(answerSegments('Lead.\n\n```embed\nartifact: art_1\ncaption: by department\n```\n\nThen.\n\n```embed\nresult: 175\n```')).toEqual([
      { kind: 'text', markdown: 'Lead.' },
      { kind: 'embed', artifactId: 'art_1', caption: 'by department' },
      { kind: 'text', markdown: 'Then.' },
    ])
  })
})

describe('refs in the agent’s prose', () => {
  it('opens each kind on its own page', () => {
    expect(refTarget('file:FILE-AA2D179DFF')).toEqual({ destination: 'files', state: { file: 'FILE-AA2D179DFF' } })
    expect(refTarget('FILE-AA2D179DFF')).toEqual({ destination: 'files', state: { file: 'FILE-AA2D179DFF' } })
    expect(refTarget('requirement:REG-1C7BD6BB82/R-9')).toEqual({ destination: 'registers', state: { register: 'REG-1C7BD6BB82' } })
    expect(refTarget('RCM-015E88')).toEqual({ destination: 'rcm-row', state: { rcm: 'RCM-015E88' } })
    expect(refTarget('F-0696E9')).toEqual({ destination: 'findings', state: { finding: 'F-0696E9' } })
    // A plain title would link every use of the word.
    expect(refTarget('Policy', [{ id: 'd1', title: 'Policy' }])).toBeNull()
    expect(refTarget('outsourcing_policy.pdf', [{ id: 'd1', source: 'outsourcing_policy.pdf' }]))
      .toEqual({ destination: 'documents', state: { doc: 'd1' } })
    expect(refTarget('unknown:thing')).toBeNull()
  })

  it('links text and inline code, but not code blocks or existing links', () => {
    const html = '<p>Wrote <code>FILE-AA2D179DFF</code> from outsourcing_policy.pdf; see <a href="x">F-0696E9</a>.</p><pre><code>FILE-AA2D179DFF</code></pre>'
    const linked = linkRefsInHtml(html, token => `/to/${token}`, [{ id: 'd1', source: 'outsourcing_policy.pdf' }])

    expect(linked).toContain('<code><a class="ref-link" href="/to/FILE-AA2D179DFF" data-ref="FILE-AA2D179DFF">FILE-AA2D179DFF</a></code>')
    expect(linked).toContain('<a class="ref-link" href="/to/outsourcing_policy.pdf"')
    expect(linked).toContain('<a href="x">F-0696E9</a>')
    expect(linked).toContain('<pre><code>FILE-AA2D179DFF</code></pre>')
  })
})

describe('plan visibility and empty agent steps', () => {
  it('treats a conversational turn with an agent plan as a job, not a reply-only turn', () => {
    expect(isReplyTurn({ conversational: true, acted: false, plan_steps: null })).toBe(true)
    expect(isReplyTurn({ conversational: true, acted: false, plan_steps: { source: 'agent', count: 3 } })).toBe(false)
  })

  it('keeps empty running agent steps collapsed without a waiting-on-prerequisites note', () => {
    const wrapper = mount(PlanSteps, {
      props: {
        plan: {
          source: 'agent',
          summary: 'Research macro landscape',
          reused: [],
          reused_summary: '',
          steps: [
            { id: 'step-1', title: 'Research SBP policy', status: 'running', detail: '', reason: '', started_at: null, duration_ms: null, artifacts: [] },
          ],
        },
      },
    })
    expect(wrapper.text()).toContain('Research SBP policy')
    expect(wrapper.text()).not.toContain('Waiting on prerequisites')
    expect(wrapper.find('.units').exists()).toBe(false)
  })

  it('humanizes snake_case error codes and groups repeated identical unit outcomes', async () => {
    expect(humanizeError('document_test_awaits_evidence')).toBe('Waiting on supporting evidence')
    expect(humanizeError('custom_internal_code')).toBe('Custom internal code')
    expect(humanizeError('Plain sentence.')).toBe('Plain sentence.')

    const grouped = groupStageUnits([
      { id: 'u1', title: 'Test 1', status: 'blocked', error: 'document_test_awaits_evidence' },
      { id: 'u2', title: 'Test 2', status: 'blocked', error: 'document_test_awaits_evidence' },
      { id: 'u3', title: 'Draft 1', status: 'succeeded', error: null },
    ])
    expect(grouped.groups).toHaveLength(1)
    expect(grouped.groups[0].error).toBe('Waiting on supporting evidence')
    expect(grouped.groups[0].units).toHaveLength(2)
    expect(grouped.collapsedSettled).toHaveLength(1)

    // Settled stages with blocked/failed units stay collapsed until clicked,
    // then render one grouped row instead of repeating every identical unit.
    const wrapper = mount(PlanSteps, {
      props: {
        plan: {
          source: 'graph',
          summary: 'Draft findings',
          reused: [],
          reused_summary: '',
          steps: [
            {
              id: 'execution',
              title: 'Fieldwork execution',
              status: 'blocked',
              detail: '9',
              reason: '9 execution artifacts are blocked on evidence',
              started_at: '2026-12-14T11:15:00Z',
              duration_ms: 15000,
              artifacts: [],
              units: [
                { id: 'dt1', title: 'Run doc test A', status: 'blocked', error: 'document_test_awaits_evidence' },
                { id: 'dt2', title: 'Run doc test B', status: 'blocked', error: 'document_test_awaits_evidence' },
                { id: 'dt3', title: 'Run doc test C', status: 'blocked', error: 'document_test_awaits_evidence' },
              ],
            },
          ],
        },
      },
    })
    expect(wrapper.find('.units').exists()).toBe(false)

    await wrapper.get('.row-head').trigger('click')
    expect(wrapper.findAll('.unit-group')).toHaveLength(1)
    expect(wrapper.text()).toContain('3 items · blocked')
    expect(wrapper.text()).toContain('Waiting on supporting evidence')
    expect(wrapper.text()).not.toContain('document_test_awaits_evidence')
    expect(wrapper.find('.unit-group__list').exists()).toBe(false)

    await wrapper.get('.unit-group__toggle').trigger('click')
    expect(wrapper.findAll('.unit-group__list li')).toHaveLength(3)
  })
})
