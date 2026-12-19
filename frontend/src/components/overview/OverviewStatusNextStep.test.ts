import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PrimeVue from 'primevue/config'

import { buildRail } from '../shell/binderRail'
import OverviewStatus from './OverviewStatus.vue'
import { overviewSections } from './overviewStatus'
import type { OverviewPayload, OverviewReviewItem } from './overviewStatus'

function makePayload(queue: { count: number; items: OverviewReviewItem[] }): OverviewPayload {
  return {
    name: 'Procurement',
    entity: 'Global Bank',
    period: '',
    next: 'testing',
    fork: false,
    needs_a_person: queue,
    sections: [
      {
        id: 'sources',
        label: 'Sources',
        rows: [{ id: 'documents', label: 'Documents', state: 'done', figures: ['13'] }],
      },
      {
        id: 'workpapers',
        label: 'Workpapers',
        rows: [
          { id: 'testing', label: 'Testing', state: 'next', figures: ['38/65 run', '166 exceptions'] },
          { id: 'findings', label: 'Findings', state: 'waiting', figures: ['29', '0 confirmed', '29 draft'] },
          { id: 'report', label: 'Draft report', state: 'waiting', figures: [] },
        ],
      },
    ],
  }
}

function mountWith(payload: OverviewPayload) {
  return mount(OverviewStatus, {
    props: {
      workspaceId: 'WS-1',
      payload,
      sections: overviewSections(payload, buildRail(null, 0)),
      create: null,
      activeRun: null,
    },
    global: {
      plugins: [PrimeVue],
      directives: { tooltip: () => {} },
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :data-to="JSON.stringify(to)"><slot /></a>',
        },
        Menu: true,
      },
    },
  })
}

const findings = (count: number): OverviewReviewItem => ({
  kind: 'finding', act: 'confirmed', id: 'finding', title: 'Confirmed for reporting', count, state: 'open',
})

describe('OverviewStatus next step', () => {
  it('names a single owed act on the one filled button and drops the header pill', () => {
    const wrapper = mountWith(makePayload({ count: 29, items: [findings(29)] }))

    const button = wrapper.find('.callout .primary-action')
    expect(button.text()).toContain('Confirm 29 findings')
    expect(button.attributes('data-to')).toContain('findings')
    expect(wrapper.find('.review-pill').exists()).toBe(false)
    expect(wrapper.find('.next-step').exists()).toBe(false)

    const rows = wrapper.findAll('.callout-row')
    expect(rows).toHaveLength(1)
    expect(rows[0].find('.callout-row__count').text()).toBe('29')
    expect(rows[0].text()).toContain('Confirm for reporting')
  })

  it('reviews everything from the button when several acts are owed', () => {
    const file: OverviewReviewItem = {
      kind: 'file', act: 'signed_off', id: 'FILE-1', title: 'Notes', count: 1, state: 'open',
    }
    const wrapper = mountWith(makePayload({ count: 30, items: [findings(29), file] }))

    expect(wrapper.find('.primary-action').text()).toContain('Review all 30')
    const rows = wrapper.findAll('.callout-row')
    expect(rows).toHaveLength(2)
    expect(rows[1].text()).toContain('Files')
    expect(rows[1].text()).toContain('Notes')
    expect(rows[1].text()).toContain('Sign off')
  })

  it('folds one item per record into a single row without claiming a count', () => {
    const item = (id: string, title: string): OverviewReviewItem => ({
      kind: 'finding', act: 'confirmed', id, title, state: 'open',
    })
    const wrapper = mountWith(makePayload({
      count: 30,
      items: [item('F-1', 'First'), item('F-2', 'Second'), item('F-3', 'Third'), item('F-4', 'Fourth')],
    }))

    const rows = wrapper.findAll('.callout-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].find('.callout-row__count').exists()).toBe(false)
    expect(rows[0].findAll('.callout-row__sub').map(sub => sub.text())).toEqual(['First', 'Second'])
    expect(rows[0].text()).toContain('and 2 more')
    expect(rows[1].text()).toContain('26 more items on the review page')
    expect(wrapper.find('.primary-action').text()).toContain('Review all 30')
  })

  it('offers the next step as the filled button when nothing is owed', () => {
    const wrapper = mountWith(makePayload({ count: 0, items: [] }))

    expect(wrapper.find('.callout').exists()).toBe(false)
    expect(wrapper.find('.review-pill').text()).toContain('No pending reviews')
    const next = wrapper.find('.next-step')
    expect(next.text()).toContain('Next: Testing')
    expect(next.text()).toContain('38/65 run')
    expect(next.find('.primary-action').text()).toContain('Open testing')
    expect(wrapper.findAll('.primary-action')).toHaveLength(1)
    expect(wrapper.find('.stat-card .next-tag').text()).toBe('Next')
  })

  it('says why the report is locked and how many findings are confirmed', () => {
    const wrapper = mountWith(makePayload({ count: 0, items: [] }))
    const card = wrapper.find('.outcomes-card')

    expect(card.find('.confirm-progress').text()).toContain('0 of 29 confirmed')
    expect(card.find('.confirm-bar').attributes('aria-label')).toBe('0 of 29 confirmed')
    expect(card.find('.outcome-top .ui-state').exists()).toBe(false)
    expect(card.find('.mini-row--stacked').text()).toContain('Needs a confirmed finding')
  })
})
