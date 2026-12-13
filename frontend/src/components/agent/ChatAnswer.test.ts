import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { EvidenceRef } from '../../types'
import ChatAnswer from './ChatAnswer.vue'
import { serializeTable } from './chatTransfer'

vi.mock('vue-router', () => ({ useRouter: () => null, useRoute: () => null }))
vi.mock('./ChatArtifactCard.vue', () => ({ default: { template: '<div />' } }))

describe('Chat answer', () => {
  it('keeps gaps in citation slots, respects withdrawn evidence and leaves code untouched', async () => {
    const citation = { chat_marker: 'c2', source_id: 'D', page: 4, excerpt: 'Approval required', available: true } as EvidenceRef
    const wrapper = mount(ChatAnswer, {
      props: {
        workspaceId: 'W', content: 'See [c1] and [c2]. `[c2]`', artifactIds: [], artifacts: {},
        documents: [{ id: 'D', title: 'Policy' }], citations: [citation],
      },
    })
    const buttons = wrapper.findAll('button.citation')
    expect(buttons).toHaveLength(2)
    expect(buttons[0].attributes('disabled')).toBeDefined()
    expect(buttons[1].text()).toBe('p. 4')
    expect(wrapper.get('code').text()).toBe('[c2]')
    await buttons[1].trigger('click')
    expect(wrapper.emitted('cite')).toEqual([[citation]])
    await wrapper.setProps({ citations: [{ ...citation, available: false }] })
    expect(wrapper.findAll('button.citation:disabled')).toHaveLength(2)
  })

  it('escapes spreadsheet formulas, quotes CSV fields and keeps numeric amounts numeric', () => {
    const rows = [['Reference', 'Amount'], ['A, "B"', -42], [' =SUM(A1)', null]]
    expect(serializeTable(rows, ',')).toBe('Reference,Amount\r\n"A, ""B""",-42\r\n\' =SUM(A1),')
    expect(serializeTable([['A\tB', '+cmd', -42]])).toBe("A B\t'+cmd\t-42")
  })
})
