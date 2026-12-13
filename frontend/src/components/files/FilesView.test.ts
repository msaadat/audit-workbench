import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import Tooltip from 'primevue/tooltip'

import { api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import { splitDrop, stagedFromFile } from '../../composables/useFileDrop'
import FilesView from './FilesView.vue'

const doc = { id: 'document.D1', title: 'Travel policy', kind: 'document', viewer: 'documents', sign_off: 'not_applicable' }
const file = { id: 'F1', title: 'Travel testing', kind: 'file', mode: 'native', content_type: 'markdown', sign_off: 'open' }
const tree = { count: 2, folders: [
  { id: 'inputs', label: 'Inputs', items: [doc], folders: [] },
  { id: 'files', label: 'Files', items: [], count: 1, folders: [
    { id: 'files/Working files', path: 'Working files', label: 'Working files', items: [file], folders: [] },
  ] },
] }

async function render(query = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/workspace/:id/files', component: FilesView },
      { path: '/workspace/:id/skills', component: { template: '<div class="skills-route" />' } },
    ],
  })
  await router.push({ path: '/workspace/demo/files', query })
  const wrapper = mount(FilesView, {
    props: { workspace: { id: 'demo', revision: 1 } as WorkspaceSummary },
    global: {
      plugins: [router, PrimeVue, ConfirmationService, ToastService],
      directives: { tooltip: Tooltip },
      provide: { [workspaceContextKey as symbol]: { browserDrop: ref(null) } },
      stubs: {
        DocumentsTab: {
          props: ['browser', 'workspace'], emits: ['changed', 'import-requested'],
          template: `<div v-if="$route.query.doc" class="reader" />
            <slot v-else-if="$slots.inventory" name="inventory" :documents="[{ id:'D1', source:'Travel rules.pdf', file:'D1.pdf', text_state:'extracted', analysis_review_state:'reviewed' }]"/>
            <div v-else class="sources">{{ browser.search }} {{ browser.view }}</div>`,
        },
        Select: true, MarkdownView: true, MarkdownEditor: true, SkillPanel: true, FrameTable: true,
      },
    },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: vi.fn() })
  vi.spyOn(api, 'get').mockImplementation(async url => (url.endsWith('/tree') ? tree : { content_type: 'markdown', content: 'Test' }) as never)
})

describe('Files browser', () => {
  it('lists both origins, uses the supplied filename and opens the reader directly', async () => {
    const { wrapper, router } = await render()
    expect(wrapper.findAll('.file-row')).toHaveLength(2)
    expect(wrapper.text()).toContain('Reviewed')
    expect(wrapper.text()).toContain('Awaits sign-off')
    await wrapper.find('input[type="search"]').setValue('rules.pdf')
    expect(wrapper.findAll('.file-row')).toHaveLength(1)
    await wrapper.find('.file-row').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ doc: 'D1', page: '1' })
    expect(wrapper.find('.reader').exists()).toBe(true)
    expect(api.get).not.toHaveBeenCalledWith(expect.stringContaining('files/document.'))
    wrapper.unmount()
  })

  it('carries search and layout across scopes and keeps the working folder on return', async () => {
    const { wrapper, router } = await render()
    await wrapper.find('input[type="search"]').setValue('Travel')
    await wrapper.get('[aria-label="Icon grid view"]').trigger('click')
    await wrapper.findAll('.scopes button')[1].trigger('click')
    await flushPromises()
    expect(wrapper.get('.sources').text()).toBe('Travel grid')
    await wrapper.findAll('.scopes button')[2].trigger('click')
    await flushPromises()
    expect(wrapper.find('.folder__row').exists()).toBe(false)
    expect(wrapper.findAll('.ui-file-tile')).toHaveLength(1)
    await wrapper.get('.ui-file-tile').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ scope: 'working', file: 'F1' })
    await wrapper.get('.back-to-files').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ scope: 'working' })
    wrapper.unmount()
  })

  it('searches both kinds, retains the source page and clears obsolete results', async () => {
    vi.spyOn(api, 'post').mockImplementation(async url => ({
      results: url.endsWith('documents/search')
        ? [{ title: 'Rules', document_id: 'D1', page: 4, citation_id: 'C1', excerpt: 'Limits' }]
        : [{ title: 'Testing', folder: 'Working files', id: 'F1', excerpt: 'Limits' }],
    }) as never)
    const { wrapper, router } = await render()
    await wrapper.find('input[type="search"]').setValue('limits')
    await wrapper.find('form.search').trigger('submit')
    await flushPromises()
    expect(wrapper.findAll('.hit')).toHaveLength(2)
    await wrapper.get('.hit').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ doc: 'D1', page: '4' })
    await router.push('/workspace/demo/files?scope=working')
    expect(wrapper.find('.matches').exists()).toBe(false)
    await wrapper.find('form.search').trigger('submit')
    await flushPromises()
    expect(wrapper.findAll('.hit')).toHaveLength(1)
    expect(api.post).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('previews and saves Markdown source against the revision originally opened', async () => {
    let content = 'Travel testing'
    vi.mocked(api.get).mockImplementation(async url => (url.endsWith('/tree') ? tree
      : { content_type: 'markdown', content, sha1: 'opened' }) as never)
    const patch = vi.spyOn(api, 'patch').mockImplementation(async (_, payload) => {
      content = (payload as { content: string }).content
      return {} as never
    })
    const { wrapper } = await render({ file: 'F1' })
    const click = (label: string) => wrapper.findAll('button').find(button => button.text() === label)!.trigger('click')
    await click('Continue writing')
    await click('Markdown')
    const value = '# Travel testing\n\n## Findings\n\nCheck **limits**.'
    await wrapper.get('textarea').setValue(value)
    expect(wrapper.text()).toContain('Unsaved edits')
    await click('Preview')
    expect(wrapper.get('markdown-view-stub').attributes('markdown')).toBe(value)
    expect(patch).not.toHaveBeenCalled()
    await click('Markdown')
    await wrapper.get('textarea').trigger('keydown', { key: 's', ctrlKey: true })
    await flushPromises()
    expect(patch).toHaveBeenCalledWith('/api/workspaces/demo/files/F1', { content: value, sha1: 'opened' })
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.get('markdown-view-stub').attributes('markdown')).toBe(value)
    wrapper.unmount()
  })

  it('keeps the editable draft when the server refuses a stale save', async () => {
    vi.spyOn(api, 'patch').mockRejectedValueOnce(new Error('File changed'))
    const { wrapper } = await render({ file: 'F1', edit: '1' })
    await wrapper.findAll('button').find(button => button.text() === 'Markdown')!.trigger('click')
    await wrapper.get('textarea').setValue('My pending changes')
    await wrapper.get('.edit-actions button').trigger('click')
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('My pending changes')
    expect(wrapper.text()).toContain('Unsaved edits')
    wrapper.unmount()
  })

  it('resolves old projected file links directly to their source', async () => {
    const { wrapper, router } = await render({ file: 'document.D1' })
    expect(router.currentRoute.value.query).toEqual({ doc: 'D1' })
    wrapper.unmount()
  })

  it('asks about text formats only and keeps unambiguous items in mixed drops', () => {
    const files = ['policy.pdf', 'claims.csv', 'pack.zip', 'notes.TXT', 'brief.md', 'test.Markdown', 'output.JSON']
      .map(name => stagedFromFile(new File([], name)))
    expect(splitDrop(files)).toEqual({ sources: files.slice(0, 3), ambiguous: files.slice(3, 6), working: files.slice(6) })
  })

  it('strips edit=1 from the URL once edit mode opens and skips redundant detail fetches on unrelated refreshes', async () => {
    const { wrapper, router } = await render({ scope: 'working', file: 'F1', edit: '1' })
    expect(router.currentRoute.value.query).toEqual({ scope: 'working', file: 'F1' })
    expect(wrapper.find('markdown-editor-stub').exists()).toBe(true)
    // Exit edit mode and bump workspace revision without changing the open file.
    await wrapper.findAll('.edit-actions button')[1].trigger('click')
    await flushPromises()
    const beforeCalls = vi.mocked(api.get).mock.calls.filter(([url]) => url.endsWith('/files/F1')).length
    await wrapper.setProps({ workspace: { id: 'demo', revision: 2 } as WorkspaceSummary })
    await flushPromises()
    const afterCalls = vi.mocked(api.get).mock.calls.filter(([url]) => url.endsWith('/files/F1')).length
    expect(afterCalls).toBe(beforeCalls)
    expect(wrapper.find('markdown-view-stub').exists()).toBe(true)
    wrapper.unmount()
  })

  it('keeps the unified Files heading and scope tabs on source/working views and redirects legacy ?scope=skills', async () => {
    const sources = await render({ scope: 'sources' })
    expect(sources.wrapper.get('h1').text()).toBe('Files')
    expect(sources.wrapper.find('.scopes').exists()).toBe(true)
    sources.wrapper.unmount()

    const skills = await render({ scope: 'skills' })
    expect(skills.router.currentRoute.value.path).toBe('/workspace/demo/skills')
    skills.wrapper.unmount()
  })
})
