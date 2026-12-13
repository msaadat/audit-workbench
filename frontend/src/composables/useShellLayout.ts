import { ref } from 'vue'

/**
 * The engagement binder rail's layout state: desktop collapsed preference
 * (persisted per browser) and transient narrow-viewport overlay state.
 */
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

const railCollapsed = ref(stored(RAIL_KEY) === '1')
/** Narrow-viewport overlay state; never persisted to desktop rail preference. */
const railOverlayOpen = ref(false)

export function useShellLayout() {
  return {
    railCollapsed,
    railOverlayOpen,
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
