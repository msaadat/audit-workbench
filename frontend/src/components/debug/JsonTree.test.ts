import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import JsonTree from './JsonTree.vue'

describe('JsonTree', () => {
  it('opens only depths < 2 by default and lazily mounts deeper children on expand', async () => {
    const value = {
      level1: {
        level2: {
          deepLeaf: 'hidden-until-open',
        },
      },
    }
    const wrapper = mount(JsonTree, { props: { value, path: '$' } })

    // Depth 0 (root) and depth 1 (level1) are open; depth 2 (level2) is collapsed
    expect(wrapper.text()).toContain('level1')
    expect(wrapper.text()).toContain('level2')
    expect(wrapper.text()).not.toContain('deepLeaf')
    expect(wrapper.text()).not.toContain('hidden-until-open')

    // Expanding level2 mounts its children lazily
    const branches = wrapper.findAll('details.json-branch')
    const level2 = branches[2]
    ;(level2.element as HTMLDetailsElement).open = true
    await level2.trigger('toggle')
    await nextTick()

    expect(wrapper.text()).toContain('deepLeaf')
    expect(wrapper.text()).toContain('hidden-until-open')
    wrapper.unmount()
  })

  it('does not mount inline JSON children until expanded or searched', async () => {
    const value = { payload: JSON.stringify({ secretKey: 'secretValue' }) }
    const wrapper = mount(JsonTree, { props: { value, path: '$' } })

    expect(wrapper.text()).toContain('inline JSON {1}')
    expect(wrapper.text()).not.toContain('secretKey')

    const inlineBranch = wrapper.find('details.json-inline')
    ;(inlineBranch.element as HTMLDetailsElement).open = true
    await inlineBranch.trigger('toggle')
    await nextTick()

    expect(wrapper.text()).toContain('secretKey')
    expect(wrapper.text()).toContain('secretValue')
    wrapper.unmount()
  })

  it('handles undefined children safely during search and expands matching deep paths', async () => {
    const value = {
      missing: undefined,
      nested: {
        deeper: {
          target: 'needle-in-haystack',
          other: 'ignored',
        },
      },
      unrelated: 'skip-me',
    }
    const wrapper = mount(JsonTree, { props: { value, path: '$', search: 'needle' } })

    expect(wrapper.text()).toContain('needle-in-haystack')
    expect(wrapper.text()).not.toContain('unrelated')
    expect(wrapper.text()).not.toContain('ignored')
    expect(wrapper.text()).not.toContain('missing')

    // Clearing search restores default depth-based collapse
    await wrapper.setProps({ search: '' })
    await nextTick()
    expect(wrapper.text()).toContain('unrelated')
    expect(wrapper.text()).not.toContain('needle-in-haystack')
    wrapper.unmount()
  })

  it('matches all descendants when a branch path itself matches the search term', () => {
    const value = {
      correlation: { run_id: 'R-1', stage: 'planning' },
      other: { x: 1 },
    }
    const wrapper = mount(JsonTree, { props: { value, path: '$', search: 'correlation' } })

    expect(wrapper.text()).toContain('run_id')
    expect(wrapper.text()).toContain('R-1')
    expect(wrapper.text()).toContain('planning')
    expect(wrapper.text()).not.toContain('other')
    wrapper.unmount()
  })

  it('paginates large collections and reveals more on demand', async () => {
    const value = Array.from({ length: 120 }, (_, i) => `item-${i}`)
    const wrapper = mount(JsonTree, { props: { value, path: '$' } })

    expect(wrapper.text()).toContain('item-0')
    expect(wrapper.text()).toContain('item-49')
    expect(wrapper.text()).not.toContain('item-50')
    expect(wrapper.text()).toContain('Show 50 more (70 remaining)')

    await wrapper.find('.json-more button').trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('item-99')
    expect(wrapper.text()).not.toContain('item-100')

    const buttons = wrapper.findAll('.json-more button')
    await buttons[0].trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('item-119')
    expect(wrapper.find('.json-more').exists()).toBe(false)
    wrapper.unmount()
  })
})
