import { reactive } from 'vue'

import { api } from '../api'
import type { FileTree } from '../components/files/fileTree'
import type { ReviewQueue } from '../components/review/reviewQueue'

/**
 * The engagement's files as the binder reads them — `GET /files/tree` and the
 * review queue's count — held once per workspace, so the rail, the page an
 * empty heading opens and the `+ New` menu all read one copy and a refetch
 * after an addition reaches every one of them.
 */
export interface BinderFiles {
  tree: FileTree | null
  reviewCount: number | null
  failed: boolean
}

const stores = new Map<string, BinderFiles>()

export function resetBinderFiles() { stores.clear() }

const requests = new WeakMap<BinderFiles, symbol>()

function store(workspaceId: string): BinderFiles {
  let found = stores.get(workspaceId)
  if (!found) {
    found = reactive<BinderFiles>({ tree: null, reviewCount: null, failed: false })
    stores.set(workspaceId, found)
  }
  return found
}

export function useBinderFiles(workspaceId: string) {
  const files = store(workspaceId)
  async function load() {
    const token = Symbol()
    requests.set(files, token)
    const base = `/api/workspaces/${workspaceId}`
    const [tree, queue] = await Promise.allSettled([
      api.get<FileTree>(`${base}/files/tree`),
      api.get<ReviewQueue>(`${base}/sign-off/queue`),
    ])
    if (requests.get(files) !== token) return
    if (tree.status === 'fulfilled') files.tree = tree.value
    files.failed = tree.status === 'rejected'
    files.reviewCount = queue.status === 'fulfilled' ? queue.value.count : null
  }
  return { files, load }
}
