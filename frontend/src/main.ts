import { createApp } from 'vue'
import PrimeVue from 'primevue/config'
import Aura from '@primeuix/themes/aura'
import { definePreset } from '@primeuix/themes'
import ToastService from 'primevue/toastservice'
import ConfirmationService from 'primevue/confirmationservice'
import Tooltip from 'primevue/tooltip'

// Self-hosted fonts (no CDN — this tool runs fully local/offline).
import '@fontsource-variable/inter'
import '@fontsource-variable/jetbrains-mono'
// The reading face of the written work products — memorandum, memo, report.
// The optical-size axis is what keeps it crisp at 16 px and elegant at 40.
import '@fontsource-variable/source-serif-4/opsz.css'
import '@fontsource-variable/source-serif-4/opsz-italic.css'

import App from './App.vue'
import router from './router'
import './style.css'
import './icons.css'

// Extend Aura well beyond `primary`: override the neutral surface ramp, form
// fields, focus ring and text tokens so every component inherits the refreshed
// language instead of reading as stock Aura. Values are kept in lock-step with
// the CSS custom properties in style.css and the palette in public/about.html.
// The app's properties resolve in the current theme, including in teleported
// menus and dialogs. Override Aura at the same colorScheme level as its defaults.
const overlaySurface = {
  background: 'var(--aw-panel)', borderColor: 'var(--aw-border)', color: 'var(--aw-ink)',
}
const controls = {
  text: { color: 'var(--aw-ink)', mutedColor: 'var(--aw-muted)', hoverColor: 'var(--aw-ink-strong)' },
  content: { ...overlaySurface, hoverBackground: 'var(--aw-raised)', hoverColor: 'var(--aw-ink-strong)' },
  overlay: { select: overlaySurface, popover: overlaySurface, modal: overlaySurface },
  highlight: {
    background: 'var(--aw-teal-soft)', color: 'var(--aw-teal-strong)',
    focusBackground: 'var(--aw-teal-line)', focusColor: 'var(--aw-ink-strong)',
  },
  formField: {
    background: 'var(--aw-panel)', color: 'var(--aw-ink)',
    borderColor: 'var(--aw-border-strong)', hoverBorderColor: 'var(--aw-muted)',
    focusBorderColor: 'var(--aw-teal)', invalidBorderColor: 'var(--aw-danger)',
    placeholderColor: 'var(--aw-muted)', invalidPlaceholderColor: 'var(--aw-danger)',
    iconColor: 'var(--aw-muted)', disabledBackground: 'var(--aw-raised)', disabledColor: 'var(--aw-muted)',
  },
}

const WorkbenchPreset = definePreset(Aura, {
  semantic: {
    primary: {
      50: '#f0fdfa',
      100: '#ccfbf1',
      200: '#99f6e4',
      300: '#5eead4',
      400: '#2dd4bf',
      500: '#14b8a6',
      600: '#0d9488',
      700: '#0f766e',
      800: '#115e59',
      900: '#134e4a',
      950: '#042f2e',
    },
    // Slate neutrals tuned toward the app's navy ink so greys read cool, not muddy.
    surface: {
      0: '#ffffff',
      50: '#f6f8fb',
      100: '#eef2f7',
      200: '#dce5ee',
      300: '#c5d2e0',
      400: '#9aabc0',
      500: '#6b7c94',
      600: '#4a5a72',
      700: '#33445c',
      800: '#1b2c45',
      900: '#0d2340',
      950: '#07162b',
    },
    formField: {
      borderRadius: 'var(--aw-radius-control)',
      focusRing: {
        width: '3px',
        style: 'solid',
        color: 'var(--aw-focus-halo)',
        offset: '0',
      },
    },
    focusRing: {
      width: '2px',
      style: 'solid',
      color: 'var(--aw-teal)',
      offset: '2px',
    },
    colorScheme: {
      light: {
        ...controls,
        surface: {
          ground: 'var(--aw-canvas)',
          border: 'var(--aw-border)',
        },
      },
      // The slate ramp the dark tokens in style.css are drawn from; without it
      // PrimeVue's own overlays, tables and inputs keep the navy ramp above.
      dark: {
        ...controls,
        surface: {
          0: '#ffffff',
          50: '#f3f5f9',
          100: '#e3e8ef',
          200: '#c6cfdb',
          300: '#a5b1c1',
          400: '#8693a6',
          500: '#687589',
          600: '#4d586a',
          700: '#384252',
          800: '#262f3d',
          900: '#161c26',
          950: '#0f141c',
        },
      },
    },
  },
})

// Views, tabs and the heavy editors are separate chunks named by content hash.
// A tab left open across an upgrade asks for chunks the server no longer has,
// and the page would sit blank where the view should be. Reload to pick up the
// new build — at most once a minute, so a chunk that is genuinely missing
// surfaces as the error instead of a reload loop.
const PRELOAD_RELOAD_KEY = 'aw:preload-reload-at'
window.addEventListener('vite:preloadError', (event) => {
  const last = Number(sessionStorage.getItem(PRELOAD_RELOAD_KEY) ?? 0)
  if (Date.now() - last < 60_000) return
  sessionStorage.setItem(PRELOAD_RELOAD_KEY, String(Date.now()))
  event.preventDefault()
  window.location.reload()
})

const app = createApp(App)
app.use(router)
app.use(PrimeVue, {
  theme: {
    preset: WorkbenchPreset,
    options: { darkModeSelector: '.app-dark' },
  },
})
app.use(ToastService)
app.use(ConfirmationService)
app.directive('tooltip', Tooltip)
app.mount('#app')
