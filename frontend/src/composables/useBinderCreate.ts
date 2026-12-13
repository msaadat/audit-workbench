import { computed, ref } from 'vue'
import type { ComputedRef, InjectionKey, Ref } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../api'
import { createFacts } from '../components/shell/binderCreate'
import type { CreateDialog, CreateFacts, CreateOption, CreateUpload } from '../components/shell/binderCreate'
import type { RailLink } from '../components/shell/binderRail'
import { plural } from '../format'
import type { RegisterPayload } from '../types'
import { useAgentRun } from './useAgentRun'
import { useAssistantChat } from './useAssistantChat'
import { useBinderFiles } from './useBinderFiles'
import { workspaceRoute } from './useWorkspaceNavigation'

/**
 * Carries out an addition chosen in the binder (`binderCreate`): from the
 * rail's `+`, an empty heading's page, or the header's `+ New`. Created once by
 * the workspace shell and provided to all three, so a choice behaves the same
 * whichever of them offered it.
 *
 * It holds which shell-owned form is open; `BinderCreateHost` draws them.
 */
export interface BinderCreate {
  facts: ComputedRef<CreateFacts>
  /** The form open, if any. */
  dialog: Ref<CreateDialog | null>
  run: (option: CreateOption) => void
  /** After a form made something: refresh the binder and open it. */
  created: (link: RailLink | null) => Promise<void>
}

export const binderCreateKey: InjectionKey<BinderCreate> = Symbol('binder-create')

const WORKBOOK = '.xlsx,.xls,.csv,.tsv'
const FREE_FILE = '.md,.markdown,.txt,.json'

/**
 * The system file picker, opened in the click that asked for it: a browser
 * only opens one from a user's gesture, so nothing may be awaited first.
 */
function pickFile(accept: string): Promise<File | null> {
  return new Promise(resolve => {
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = accept
    input.addEventListener('change', () => resolve(input.files?.[0] ?? null), { once: true })
    input.addEventListener('cancel', () => resolve(null), { once: true })
    input.click()
  })
}

export function createBinderCreate(options: {
  workspaceId: string
  requestImport: () => void
  reload: () => Promise<void>
}): BinderCreate {
  const { workspaceId } = options
  const router = useRouter()
  const toast = useToast()
  const agent = useAgentRun(workspaceId)
  const chats = useAssistantChat(workspaceId)
  const { files, load } = useBinderFiles(workspaceId)
  const base = `/api/workspaces/${workspaceId}`

  const facts = computed(() => createFacts(files.tree))
  const dialog = ref<CreateDialog | null>(null)

  function fail(summary: string, error: unknown) {
    toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
  }

  async function created(link: RailLink | null) {
    await Promise.all([load(), options.reload()])
    if (link) await router.push(workspaceRoute(workspaceId, link.destination, link.state ?? {}))
  }

  /** The same request the engagement record's row sends for this work product. */
  async function ask(prompt: string, outcomes: string[]) {
    try {
      await chats.send(prompt, 'act', agent.launchMode.value, { source: 'shortcut', requestedOutcomes: outcomes })
      agent.openPanel()
    } catch (error) {
      fail('Could not start the work', error)
    }
  }

  async function upload(kind: CreateUpload) {
    const file = await pickFile(kind === 'free-file' ? FREE_FILE : WORKBOOK)
    if (!file) return
    try {
      if (kind === 'rcm-workbook') {
        const result = await api.uploadOne<{ added: number; cycle_steps: number }>(`${base}/rcm/import?matrix=default`, file)
        toast.add({
          severity: 'success',
          summary: `${plural(result.added, 'row')} imported`,
          detail: result.cycle_steps ? `Its stages are the ${plural(result.cycle_steps, 'process', 'processes')} the workbook names.` : undefined,
          life: 5000,
        })
        await created({ destination: 'rcm', state: { matrix: 'default' } })
      } else if (kind === 'register-workbook') {
        const register = await api.uploadOne<RegisterPayload>(`${base}/registers/import`, file)
        await created({ destination: 'registers', state: { register: register.id } })
      } else {
        const made = await api.uploadOne<{ id: string }>(`${base}/files/upload`, file, { folder: '' })
        await created({ destination: 'files', state: { scope: 'working', file: made.id } })
      }
    } catch (error) {
      fail('Could not import the file', error)
    }
  }

  function run(option: CreateOption) {
    if (option.disabled) return
    const action = option.action
    switch (action.kind) {
      case 'agent':
        void ask(action.prompt, action.outcomes)
        return
      case 'import':
        options.requestImport()
        return
      case 'navigate':
        void router.push(workspaceRoute(workspaceId, action.link.destination, action.link.state ?? {}))
        return
      case 'dialog':
        dialog.value = action.dialog
        return
      case 'upload':
        void upload(action.upload)
    }
  }

  return { facts, dialog, run, created }
}
