import { computed, ref } from 'vue'

/**
 * Which engagement shell is drawn: the classic one (the record as the index,
 * the section switcher under the engagement's name) or the binder (one left
 * rail holding every heading of the audit file).
 *
 * The binder is being built beside the classic shell, not in place of it — it
 * will not do everything the classic one does for a while — so the choice is
 * the viewer's, per browser, and it defaults to `classic`. Both shells host the
 * same pages at the same URLs; only the frame around them differs. See
 * docs/ui-redesign.md, "Running Both Shells in Parallel".
 */
export type ShellLayout = 'classic' | 'binder'

const LAYOUT_KEY = 'aw.shell'
const RAIL_KEY = 'aw.rail.collapsed'

function stored(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function remember(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch { /* the choice applies; it just will not persist */ }
}

const layout = ref<ShellLayout>(stored(LAYOUT_KEY) === 'binder' ? 'binder' : 'classic')
const railCollapsed = ref(stored(RAIL_KEY) === '1')
/** Narrow-viewport overlay state; never persisted to desktop rail preference. */
const railOverlayOpen = ref(false)

export function useShellLayout() {
  return {
    layout,
    binder: computed(() => layout.value === 'binder'),
    railCollapsed,
    railOverlayOpen,
    setLayout(value: ShellLayout) {
      layout.value = value
      railOverlayOpen.value = false
      remember(LAYOUT_KEY, value)
    },
    toggleRail() {
      railCollapsed.value = !railCollapsed.value
      remember(RAIL_KEY, railCollapsed.value ? '1' : '0')
    },
    toggleRailOverlay() {
      railOverlayOpen.value = !railOverlayOpen.value
    },
    closeRailOverlay() {
      railOverlayOpen.value = false
    },
  }
}
