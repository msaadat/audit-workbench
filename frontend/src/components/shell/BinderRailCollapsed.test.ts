import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const routeState = {
  path: '/workspace/ws-1/doc-tests',
  fullPath: '/workspace/ws-1/doc-tests',
  query: {} as Record<string, string>,
}

vi.mock('vue-router', () => ({
  RouterLink: {
    props: ['to'],
    template: '<a :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
  },
  useRoute: () => routeState,
  useRouter: () => ({
    resolve: (loc: { path?: string; query?: Record<string, string> } | string) => {
      if (typeof loc === 'string') return { path: loc, query: {}, name: 'workspace-section', params: {} }
      return {
        path: loc.path ?? '',
        query: loc.query ?? {},
        name: 'workspace-section',
        params: {},
      }
    },
  }),
}))

vi.mock('../../composables/useShellLayout', () => ({
  useShellLayout: () => ({
    railCollapsed: ref(true),
    railOverlayOpen: ref(false),
    toggleRail: vi.fn(),
    closeRailOverlay: vi.fn(),
  }),
}))

vi.mock('../../composables/useBinderFiles', () => ({
  useBinderFiles: () => ({
    files: { tree: null, reviewCount: 0, failed: false },
    load: vi.fn(),
  }),
}))

vi.mock('../../composables/useShell', () => ({
  useBinderTrail: vi.fn(),
}))

import type { WorkspaceSummary } from '../../types'
import type { FileFolder, FileNode, FileTree } from '../files/fileTree'
import BinderRail from './BinderRail.vue'
import { buildRail } from './binderRail'

function node(id: string, kind: string, title: string, extra: Partial<FileNode> = {}): FileNode {
  return {
    id, ref: `${kind}:${id}`, kind, title, mode: 'projected',
    grain: 'item', viewer: null, member_count: 1, updated: null, sign_off: 'not_applicable', ...extra,
  }
}

function folder(id: string, items: FileNode[]): FileFolder {
  return { id, label: id, items, folders: [] }
}

describe('BinderRail collapsed navigation', () => {
  it('exposes Data tests, Document tests, and Criteria entries as clickable icons and highlights Document tests when active', () => {
    const tree: FileTree = {
      count: 3,
      folders: [
        folder('planning', [
          node('rcm.default', 'rcm', 'Risk & control matrix', { viewer: 'rcm', grain: 'bundle', member_count: 5 }),
        ]),
        folder('testing', [
          node('DAT-1', 'datatest', 'Duplicates', { viewer: 'data-tests' }),
          node('DT-1', 'doctest', 'PO pricing', { viewer: 'doc-tests' }),
        ]),
      ],
    }
    const sections = buildRail(tree, 0)
    const wrapper = mount(BinderRail, {
      props: {
        workspace: { id: 'ws-1', name: 'Procurement2' } as WorkspaceSummary,
        sections,
      },
      global: {
        stubs: {
          Menu: true,
        },
      },
    })

    const icons = wrapper.findAll('.rail__icon')
    const labels = icons.map(icon => icon.attributes('aria-label'))
    expect(labels).toContain('Risk & control matrix')
    expect(labels).toContain('Data tests')
    expect(labels).toContain('Document tests')

    const docIcon = icons.find(icon => icon.attributes('aria-label') === 'Document tests')!
    expect(docIcon.classes()).toContain('rail__icon--active')
    expect(docIcon.attributes('aria-current')).toBe('page')
  })
})
