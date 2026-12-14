import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ConfirmDialog from 'primevue/confirmdialog'
import ToastService from 'primevue/toastservice'

import { api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import ReviewQueueView from './ReviewQueue.vue'
import {
  blockedItems,
  groupActionLabel,
  groupBlockedNote,
  groupPageFor,
  groupStanding,
  groupSummary,
  narrowed,
  pageFor,
  preparedWords,
  signableItems,
  standing,
} from './reviewQueue'
import type { QueueGroup, QueueItem, ReviewQueue } from './reviewQueue'

function item(over: Partial<QueueItem>): QueueItem {
  return {
    ref: 'rcm:RCM-1', kind: 'rcm', id: 'RCM-1', title: 'Duplicate payments', act: 'reviewed',
    label: 'Reviewed', state: 'open', prepared_by: null, signed_at: null, sha1: 'abc', ...over,
  }
}

function group(kind: QueueGroup['kind'], items: QueueItem[], act = 'confirmed'): QueueGroup {
  return { kind, act, label: 'Confirmed', count: items.length, items }
}

describe('the review queue model', () => {
  it('opens each item on the page that shows it', () => {
    expect(pageFor(item({}))).toEqual({ destination: 'rcm-row', state: { rcm: 'RCM-1' } })
    expect(pageFor(item({ kind: 'rcm_matrix', id: 'default' }))).toEqual({ destination: 'rcm', state: {} })
    expect(pageFor(item({ kind: 'finding', id: 'F-1' }))).toEqual({ destination: 'findings', state: { finding: 'F-1' } })
    expect(pageFor(item({ kind: 'document_analysis', id: 'D1' }))).toEqual({ destination: 'documents', state: { doc: 'D1' } })
    expect(pageFor(item({ kind: 'file', id: 'FILE-1' }))).toEqual({ destination: 'files', state: { file: 'FILE-1' } })
    expect(pageFor(item({ kind: 'skill', id: 'row-count' }))).toEqual({ destination: 'skills', state: { skill: 'row-count' } })
    expect(pageFor(item({ kind: 'cycle_ruleset', id: 'R1' }))).toEqual({ destination: 'cycle', state: {} })
  })

  it('opens each consolidated group on its corresponding page', () => {
    expect(groupPageFor(group('finding', [
      item({ kind: 'finding', id: 'F-1' }),
      item({ kind: 'finding', id: 'F-2' }),
    ]))).toEqual({ destination: 'findings', state: {} })

    expect(groupPageFor(group('file', [item({ kind: 'file', id: 'FILE-1' })], 'signed_off')))
      .toEqual({ destination: 'files', state: { file: 'FILE-1' } })
    expect(groupPageFor(group('file', [
      item({ kind: 'file', id: 'FILE-1' }),
      item({ kind: 'file', id: 'FILE-2' }),
    ], 'signed_off'))).toEqual({ destination: 'files', state: {} })

    expect(groupPageFor(group('rcm_matrix', [item({ kind: 'rcm_matrix', id: 'default' })], 'reviewed')))
      .toEqual({ destination: 'rcm', state: {} })
    expect(groupPageFor(group('rcm_matrix', [item({ kind: 'rcm_matrix', id: 'MTX-2' })], 'reviewed')))
      .toEqual({ destination: 'rcm', state: { matrix: 'MTX-2' } })

    expect(groupPageFor(group('cycle_ruleset', [item({ kind: 'cycle_ruleset', id: 'R1' })], 'approved')))
      .toEqual({ destination: 'cycle', state: {} })

    expect(groupPageFor(group('skill', [item({ kind: 'skill', id: 'row-count' })], 'accepted')))
      .toEqual({ destination: 'skills', state: { skill: 'row-count' } })
    expect(groupPageFor(group('skill', [
      item({ kind: 'skill', id: 'row-count' }),
      item({ kind: 'skill', id: 'dup-check' }),
    ], 'accepted'))).toEqual({ destination: 'skills', state: {} })
  })

  it('says where an item stands in its own act', () => {
    expect(standing(item({}))).toEqual({ state: 'not_started', label: 'Not yet reviewed' })
    expect(standing(item({ state: 'changed_since', act: 'signed_off' }))).toEqual({
      state: 'attention', label: 'Changed since signed off',
    })
    expect(standing(item({ kind: 'finding', act: 'confirmed', blocked: ['no criteria reference'] })).label)
      .toBe('Not yet supported')
  })

  it('derives group standing, summary, blocked note, and action labels', () => {
    const findingsGroup = group('finding', [
      item({ kind: 'finding', id: 'F-1', ref: 'finding:F-1', title: 'Finding 1', prepared_by: { by: 'agent' } }),
      item({ kind: 'finding', id: 'F-2', ref: 'finding:F-2', title: 'Finding 2', prepared_by: { by: 'agent' } }),
    ], 'confirmed')
    expect(signableItems(findingsGroup)).toHaveLength(2)
    expect(blockedItems(findingsGroup)).toHaveLength(0)
    expect(groupStanding(findingsGroup)).toEqual({ state: 'not_started', label: 'Not yet confirmed' })
    expect(groupSummary(findingsGroup)).toBe('2 findings pending · AI drafted')
    expect(groupBlockedNote(findingsGroup)).toBe('')
    expect(groupActionLabel(findingsGroup)).toBe('Approve all')

    const mixedFindings = group('finding', [
      item({ kind: 'finding', id: 'F-1', ref: 'finding:F-1', state: 'changed_since' }),
      item({ kind: 'finding', id: 'F-2', ref: 'finding:F-2', blocked: ['no evidence'] }),
    ], 'confirmed')
    expect(groupStanding(mixedFindings)).toEqual({ state: 'attention', label: 'Changed since confirmed' })
    expect(groupSummary(mixedFindings)).toBe('1 ready · 1 blocked · 1 changed since confirmed')
    expect(groupBlockedNote(mixedFindings)).toBe('1 finding blocked and will be skipped')
    expect(groupActionLabel(mixedFindings)).toBe('Approve 1')

    const allBlocked = group('finding', [
      item({ kind: 'finding', id: 'F-1', blocked: ['no criteria reference'] }),
      item({ kind: 'finding', id: 'F-2', blocked: ['no evidence'] }),
    ], 'confirmed')
    expect(groupStanding(allBlocked)).toEqual({ state: 'waiting', label: 'Not yet supported' })
    expect(groupBlockedNote(allBlocked)).toBe('Blocked: 2 findings missing required support')
    expect(groupActionLabel(allBlocked)).toBe('')

    const singleFile = group('file', [
      item({ kind: 'file', id: 'FILE-1', title: 'Notes', act: 'signed_off', prepared_by: { by: 'person', name: 'Ayesha' } }),
    ], 'signed_off')
    expect(groupSummary(singleFile)).toBe('Notes · By Ayesha')
    expect(groupActionLabel(singleFile)).toBe('Sign off')

    const singleMatrix = group('rcm_matrix', [
      item({ kind: 'rcm_matrix', id: 'default', title: 'Risk and control matrix', act: 'reviewed', detail: { rows: 28 } }),
    ], 'reviewed')
    expect(groupSummary(singleMatrix)).toBe('Risk and control matrix · 28 rows')
    expect(groupActionLabel(singleMatrix)).toBe('Mark reviewed')
  })

  it('names who prepared it', () => {
    expect(preparedWords(item({ prepared_by: { by: 'agent', run_id: 'run_1' } }))).toBe('AI drafted')
    expect(preparedWords(item({ prepared_by: { by: 'person', name: 'Ayesha' } }))).toBe('By Ayesha')
    expect(preparedWords(item({}))).toBe('')
  })

  it('narrows to one act', () => {
    const queue: ReviewQueue = {
      count: 2,
      groups: [
        { kind: 'finding', act: 'confirmed', label: 'Confirmed for reporting', count: 1, items: [item({ kind: 'finding' })] },
        { kind: 'rcm', act: 'reviewed', label: 'Reviewed', count: 1, items: [item({})] },
      ],
    }
    expect(narrowed(queue, '').map(g => g.kind)).toEqual(['finding', 'rcm'])
    expect(narrowed(queue, 'rcm').map(g => g.kind)).toEqual(['rcm'])
    expect(narrowed(null, '')).toEqual([])
  })
})

const sampleQueue: ReviewQueue = {
  count: 4,
  groups: [
    {
      kind: 'finding',
      act: 'confirmed',
      label: 'Confirmed for reporting',
      count: 3,
      items: [
        item({ ref: 'finding:F-1', kind: 'finding', id: 'F-1', title: 'First finding', act: 'confirmed', prepared_by: { by: 'agent' }, sha1: 'sha-1' }),
        item({ ref: 'finding:F-2', kind: 'finding', id: 'F-2', title: 'Second finding', act: 'confirmed', prepared_by: { by: 'agent' }, sha1: 'sha-2' }),
        item({ ref: 'finding:F-3', kind: 'finding', id: 'F-3', title: 'Third finding', act: 'confirmed', prepared_by: { by: 'agent' }, sha1: 'sha-3' }),
      ],
    },
    {
      kind: 'file',
      act: 'signed_off',
      label: 'Signed off',
      count: 1,
      items: [
        item({ ref: 'file:FILE-1', kind: 'file', id: 'FILE-1', title: 'Notes', act: 'signed_off', prepared_by: { by: 'person', name: 'Auditor' }, sha1: 'sha-file' }),
      ],
    },
  ],
}

async function render(queuePayload: ReviewQueue = sampleQueue) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/workspace/:id/review', component: ReviewQueueView },
      { path: '/workspace/:id/findings', component: { template: '<div />' } },
      { path: '/workspace/:id/files', component: { template: '<div />' } },
      { path: '/workspace/:id/coverage', component: { template: '<div />' } },
    ],
  })
  await router.push('/workspace/demo/review')
  vi.spyOn(api, 'get').mockResolvedValue(queuePayload as never)

  const wrapper = mount({
    components: { ReviewQueueView, ConfirmDialog },
    props: ['workspace'],
    emits: ['changed'],
    template: '<div><ConfirmDialog /><ReviewQueueView :workspace="workspace" @changed="$emit(\'changed\')" /></div>',
  }, {
    props: { workspace: { id: 'demo', revision: 1 } as WorkspaceSummary },
    global: {
      plugins: [router, PrimeVue, ConfirmationService, ToastService],
    },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('ReviewQueue consolidated view', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('groups findings and files as one consolidated row each, linking to their pages', async () => {
    const { wrapper } = await render()
    const rows = wrapper.findAll('li.item')
    expect(rows).toHaveLength(2)

    const findingsRow = rows[0]
    expect(findingsRow.text()).toContain('Findings')
    expect(findingsRow.text()).toContain('3')
    expect(findingsRow.text()).toContain('3 findings pending')
    expect(findingsRow.text()).not.toContain('First finding')
    expect(findingsRow.get('a.item__title').attributes('href')).toBe('/workspace/demo/findings')
    expect(findingsRow.get('button').text()).toBe('Approve all')

    const filesRow = rows[1]
    expect(filesRow.text()).toContain('Files')
    expect(filesRow.text()).toContain('1')
    expect(filesRow.text()).toContain('Notes')
    expect(filesRow.get('a.item__title').attributes('href')).toBe('/workspace/demo/files?file=FILE-1')
    expect(filesRow.get('button').text()).toBe('Sign off')
    wrapper.unmount()
  })

  it('approves all findings in one batch call after confirmation', async () => {
    const postSpy = vi.spyOn(api, 'post').mockResolvedValue({
      signed: [], signed_count: 3, skipped: [], skipped_count: 0,
    } as never)
    const { wrapper } = await render()

    await wrapper.findAll('li.item')[0].get('button').trigger('click')
    await flushPromises()

    const acceptBtn = document.body.querySelector('.p-confirmdialog-accept-button') as HTMLButtonElement | null
    expect(acceptBtn).not.toBeNull()
    acceptBtn!.click()
    await flushPromises()

    expect(postSpy).toHaveBeenCalledWith('/api/workspaces/demo/sign-off/batch', {
      items: [
        { ref: 'finding:F-1', sha1: 'sha-1' },
        { ref: 'finding:F-2', sha1: 'sha-2' },
        { ref: 'finding:F-3', sha1: 'sha-3' },
      ],
    })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    wrapper.unmount()
  })

  it('signs a single-item group directly via POST /sign-off', async () => {
    const postSpy = vi.spyOn(api, 'post').mockResolvedValue({ state: 'signed' } as never)
    const { wrapper } = await render()

    await wrapper.findAll('li.item')[1].get('button').trigger('click')
    await flushPromises()

    expect(postSpy).toHaveBeenCalledWith('/api/workspaces/demo/sign-off', {
      ref: 'file:FILE-1',
      sha1: 'sha-file',
    })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    wrapper.unmount()
  })
})
