import { computed, inject, onUnmounted, watch } from 'vue'
import type { useAgentRun } from './useAgentRun'
import { workspaceContextKey } from './useWorkspaceContext'

/** A hidden page, an open editor or an outstanding request needs at most
 * one catch-up read. The caller owns error reporting and manual reloads. */
export function usePageRefresh(
  agent: Pick<ReturnType<typeof useAgentRun>, 'onWorkspaceInvalidated'>,
  reload: () => Promise<void>,
  unrelated: readonly string[] = [],
  editing?: () => boolean,
) {
  const shell = inject(workspaceContextKey, null)
  const paused = computed(() => shell?.covered?.value || editing?.() || false)
  let pending = false
  let running = false
  let disposed = false
  async function refresh() {
    pending = true
    if (running || paused.value || disposed) return
    running = true
    try {
      do {
        pending = false
        await reload()
      } while (pending && !paused.value && !disposed)
    } finally { running = false }
  }
  const unsubscribe = agent.onWorkspaceInvalidated(refresh, unrelated)
  watch(paused, value => { if (!value && pending) void refresh() })
  onUnmounted(() => { disposed = true; unsubscribe() })
  return refresh
}
