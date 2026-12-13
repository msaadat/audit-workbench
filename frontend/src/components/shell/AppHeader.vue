<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'

import SectionSwitcher from './SectionSwitcher.vue'
import VisionSettingsDrawer from './VisionSettingsDrawer.vue'
import { useAppearance } from '../../composables/useAppearance'
import { useSession } from '../../composables/useSession'
import { useShellLayout } from '../../composables/useShellLayout'
import { useShell } from '../../composables/useShell'

/**
 * One bar, on every page.
 *
 * It replaces two headers and three crumb bars. The two headers said the same
 * things in different words — the index offered an account menu and `About`,
 * the workspace a sign-out icon and six more — and had to be kept apart by a
 * route allowlist in `App.vue` that nothing enforced. The crumb bar under them
 * spent a whole row on one link and one label.
 *
 * The trail is the whole of it: the brand mark reaches the index, the
 * engagement's name reaches its record, and the piece after it says which work
 * product you are reading. That is what the second header and the crumb bar
 * were both for, in 44 px rather than 99.
 *
 * The chevron beside the engagement's name opens the one navigation control in
 * the app: every view in the engagement, with the one you are on marked. The
 * surface rails that used to do that were removed when the record became the
 * index, which left moving between two work products a trip back to the record
 * — right the first time you open one, wrong the fifth.
 *
 * The right cluster holds one labelled button and a kebab. The eight icons it
 * had are things nobody does twice in a sitting — theme, size, diagnostics,
 * about, the index, sign out — and each of them cost exactly as much room as
 * `Assistant`, which is used constantly. They are in the kebab. `Assistant`
 * itself is not drawn here at all: it belongs to the engagement, so the
 * workspace shell teleports it in with its own state.
 */

const route = useRoute()
const router = useRouter()
const session = useSession()
const { trail, binderTrail, engagement } = useShell()
const { theme, presenting, cycleTheme } = useAppearance()
const shellLayout = useShellLayout()

/** In binder mode, prefer the rail's hierarchical path (e.g. Workpapers > Criteria > Register),
 *  falling back to the page's own trail for sub-pages not listed in the rail. */
const displayedTrail = computed(() => {
  if (shellLayout.binder.value && route.name === 'workspace') return []
  if (shellLayout.binder.value && binderTrail.value?.length) return binderTrail.value
  return trail.value
})

const switcherOpen = ref(false)
const visionSettingsOpen = ref(false)
const engagementWrap = ref<HTMLElement | null>(null)
const kebab = ref<InstanceType<typeof Menu> | null>(null)

/** Single-user installations have nobody to switch to, so the account rows go. */
const showAccount = computed(() => !session.state.singleUser && session.state.user !== null)
const canConfigureVision = computed(
  () => session.state.singleUser || session.state.user?.is_admin === true,
)

const THEME_LABEL = { system: 'System', light: 'Light', dark: 'Dark' } as const
const THEME_ICON = {
  system: 'aw-icon aw-icon-monitor',
  light: 'aw-icon aw-icon-sun',
  dark: 'aw-icon aw-icon-moon',
} as const

/**
 * Everything the header used to spell out in icons, in one menu.
 *
 * `Theme` cycles on click rather than opening three radio rows: it is one row
 * either way, and the label already says which of the three it is on.
 */
const kebabItems = computed<MenuItem[]>(() => {
  const current = engagement.value
  const items: MenuItem[] = [
    {
      label: 'Presentation size',
      icon: 'aw-icon aw-icon-zoom-in',
      class: presenting.value ? 'shell-menu-item--on' : undefined,
      command: () => { presenting.value = !presenting.value },
    },
    {
      label: `Theme · ${THEME_LABEL[theme.value]}`,
      icon: THEME_ICON[theme.value],
      command: () => cycleTheme(),
    },
    { separator: true },
  ]
  if (canConfigureVision.value) {
    items.push({
      label: 'Vision profile',
      icon: 'aw-icon aw-icon-eye',
      command: () => { visionSettingsOpen.value = true },
    })
  }
  if (current) {
    // The binder shell is built beside the classic one until it can do
    // everything the classic one does (docs/ui-redesign.md §8), so which one
    // draws the engagement is the viewer's choice.
    items.push({
      label: shellLayout.binder.value ? 'Classic layout' : 'Binder layout',
      icon: shellLayout.binder.value ? 'aw-icon aw-icon-panel-left-close' : 'aw-icon aw-icon-panel-left',
      command: () => shellLayout.setLayout(shellLayout.binder.value ? 'classic' : 'binder'),
    })
    items.push({
      label: 'Diagnostics',
      icon: 'aw-icon aw-icon-code',
      command: () => { void router.push(`/workspace/${current.id}/debug`) },
    })
  }
  items.push({ label: 'About', icon: 'aw-icon aw-icon-info', url: '/about.html' })
  if (showAccount.value) {
    items.push(
      { separator: true },
      { label: session.state.user?.email ?? '', disabled: true },
      { label: 'Sign out', icon: 'aw-icon aw-icon-log-out', command: () => { void signOut() } },
    )
  }
  return items
})

async function signOut() {
  await session.signOut()
  await router.replace({ name: 'login' })
}

function toggleSwitcher() {
  switcherOpen.value = !switcherOpen.value
}

/** A popover closes on the next click outside it and on Escape. */
function onDocumentPointerDown(event: PointerEvent) {
  if (!engagementWrap.value?.contains(event.target as Node)) switcherOpen.value = false
}
function onDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') switcherOpen.value = false
}

watch(switcherOpen, open => {
  if (open) {
    document.addEventListener('pointerdown', onDocumentPointerDown)
    document.addEventListener('keydown', onDocumentKeydown)
  } else {
    document.removeEventListener('pointerdown', onDocumentPointerDown)
    document.removeEventListener('keydown', onDocumentKeydown)
  }
})
// Navigating away from the page the menu was opened over closes it.
watch(() => route.fullPath, () => { switcherOpen.value = false })
onUnmounted(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <header class="app-shell">
    <div class="app-shell__trail">
      <button
        v-if="shellLayout.binder.value && engagement"
        type="button"
        class="app-shell__rail-toggle"
        :aria-label="shellLayout.railOverlayOpen.value ? 'Close engagement binder' : 'Open engagement binder'"
        :aria-expanded="shellLayout.railOverlayOpen.value"
        @click="shellLayout.toggleRailOverlay()"
      >
        <i class="aw-icon aw-icon-panel-left" aria-hidden="true" />
      </button>
      <RouterLink to="/" class="app-shell__mark" aria-label="All engagements">
        <i class="aw-icon aw-icon-badge-check" aria-hidden="true" />
      </RouterLink>
      <!-- The wordmark only where there is no trail. Inside an engagement the
           engagement's name is the identity, and two of them is the 330 px the
           old header spent saying nothing about where you were. -->
      <strong v-if="!engagement" class="app-shell__wordmark">Audit Workbench</strong>

      <template v-if="engagement">
        <i class="app-shell__sep aw-icon aw-icon-chevron-right" aria-hidden="true" />
        <span
          ref="engagementWrap"
          class="app-shell__engagement"
          :class="{ open: switcherOpen, 'app-shell__engagement--leaf': !displayedTrail.length }"
        >
          <RouterLink
            :to="`/workspace/${engagement.id}`"
            class="app-shell__crumb app-shell__crumb--engagement"
            :class="{ 'app-shell__crumb--current': !displayedTrail.length }"
            :aria-current="displayedTrail.length ? undefined : 'page'"
          >{{ engagement.name }}</RouterLink>
          <!-- In the binder layout the rail is the navigation, so the
               engagement's name is only a crumb. -->
          <button
            v-if="!shellLayout.binder.value"
            type="button"
            class="app-shell__switch"
            aria-label="Go to another view in this engagement"
            aria-haspopup="menu"
            :aria-expanded="switcherOpen"
            @click="toggleSwitcher"
          >
            <span class="app-shell__switch-icon">
              <i class="aw-icon aw-icon-chevron-right app-shell__switch-icon--right" aria-hidden="true" />
              <i class="aw-icon aw-icon-chevron-down app-shell__switch-icon--down" aria-hidden="true" />
            </span>
          </button>

          <SectionSwitcher
            v-if="switcherOpen && !shellLayout.binder.value"
            class="app-shell__popover"
            :workspaceId="engagement.id"
            @close="switcherOpen = false"
          />
        </span>
      </template>

      <template v-for="(crumb, index) in displayedTrail" :key="index">
        <!-- Crumb 0 follows the engagement switcher, whose own icon already
             reads as the separator into it; only later crumbs need one. The
             binder layout has no switcher, so its crumb 0 needs one too. -->
        <i v-if="index > 0 || shellLayout.binder.value" class="app-shell__sep aw-icon aw-icon-chevron-right" aria-hidden="true" />
        <RouterLink
          v-if="crumb.to"
          :to="crumb.to"
          class="app-shell__crumb"
          :class="{ 'app-shell__crumb--mono': crumb.mono }"
        >{{ crumb.label }}</RouterLink>
        <span
          v-else-if="index < displayedTrail.length - 1"
          class="app-shell__crumb app-shell__crumb--group"
        >{{ crumb.label }}</span>
        <span
          v-else
          class="app-shell__crumb app-shell__crumb--current"
          :class="{ 'app-shell__crumb--mono': crumb.mono }"
          aria-current="page"
        >{{ crumb.label }}</span>
      </template>
    </div>

    <div class="app-shell__actions">
      <!-- Where the workspace shell teleports its `Assistant` toggle. It is
           `display: contents`, so what lands here is a flex item of the cluster
           and takes its gap; empty, it takes no room at all. -->
      <div id="shell-actions" class="app-shell__slot" />
      <button
        type="button"
        class="app-shell__kebab"
        aria-label="More"
        aria-haspopup="true"
        @click="kebab?.toggle($event)"
      ><i class="aw-icon aw-icon-ellipsis-vertical" aria-hidden="true" /></button>
      <Menu ref="kebab" :model="kebabItems" popup />
    </div>
    <VisionSettingsDrawer v-if="canConfigureVision" v-model:visible="visionSettingsOpen" />
  </header>
</template>

<style scoped>
.app-shell {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: var(--aw-space-2);
  height: var(--aw-shell-height);
  padding: 0 var(--aw-space-4);
  background: linear-gradient(180deg, var(--aw-navy-900) 0%, var(--aw-navy-950) 100%);
  box-shadow: var(--aw-shadow-sm);
  color: var(--aw-on-dark);
}

.app-shell__trail {
  display: flex;
  align-items: center;
  gap: var(--aw-space-1);
  flex: 1;
  min-width: 0;
}

.app-shell__mark {
  display: grid;
  place-items: center;
  flex: 0 0 auto;
  width: 1.625rem;
  height: 1.625rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-navy-950);
  background: linear-gradient(135deg, var(--aw-mint) 0%, var(--aw-mint-600) 100%);
  box-shadow: 0 0 0 1px rgb(94 234 212 / 25%);
  font-size: var(--aw-text-sm);
  text-decoration: none;
}
.app-shell__wordmark {
  margin-left: var(--aw-space-1);
  color: var(--aw-on-dark);
  font-size: var(--aw-text-base);
  font-weight: 700;
  letter-spacing: -0.01em;
  white-space: nowrap;
}

.app-shell__sep {
  flex: 0 0 auto;
  color: var(--aw-on-dark-sep);
  font-size: var(--aw-text-xs);
}

.app-shell__crumb {
  display: inline-flex;
  align-items: center;
  max-width: 22.5rem;
  padding: 0.25rem 0.5rem;
  border-radius: 6px;
  overflow: hidden;
  color: var(--aw-on-navy);
  font-size: var(--aw-text-sm);
  font-weight: 600;
  text-decoration: none;
  text-overflow: ellipsis;
  white-space: nowrap;
}
a.app-shell__crumb:hover { background: var(--aw-on-dark-hover); color: var(--aw-on-dark); }
.app-shell__crumb--current { color: var(--aw-on-dark); }
.app-shell__crumb--mono { font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); }

/* The engagement is a split control: the name opens the record, the chevron
   opens the switcher. Drawn as one pill so neither half hides the other. */
.app-shell__engagement {
  position: relative;
  display: inline-flex;
  align-items: center;
  min-width: 0;
  border-radius: 6px;
}
.app-shell__engagement.open { background: rgb(255 255 255 / 12%); }
.app-shell__crumb--engagement { max-width: 17.5rem; padding-right: 0.25rem; border-radius: 6px 0 0 6px; }
.app-shell__switch {
  display: inline-flex;
  align-items: center;
  padding: 0.375rem 0.375rem 0.375rem 0.125rem;
  border: 0;
  border-radius: 0 6px 6px 0;
  background: transparent;
  color: var(--aw-on-navy-muted);
  cursor: pointer;
  font-size: var(--aw-text-xs);
}
/* Reads as a plain trail separator until hovered, when it hints that the
   engagement name is actually a dropdown control. Both glyphs are always in
   the DOM and swapped with opacity so the button never resizes. */
.app-shell__switch-icon {
  position: relative;
  display: inline-block;
  width: var(--aw-text-xs);
  height: var(--aw-text-xs);
}
.app-shell__switch-icon--right,
.app-shell__switch-icon--down {
  position: absolute;
  inset: 0;
  font-size: var(--aw-text-xs);
  line-height: 1;
}
.app-shell__switch-icon--down { opacity: 0; }
/* On the engagement's own record page there is no further crumb for this
   icon to separate, so it just reads as the dropdown affordance it is. */
.app-shell__engagement--leaf .app-shell__switch-icon--right { opacity: 0; }
.app-shell__engagement--leaf .app-shell__switch-icon--down { opacity: 1; }
.app-shell__switch:hover .app-shell__switch-icon--right,
.app-shell__engagement.open .app-shell__switch-icon--right {
  opacity: 0;
}
.app-shell__switch:hover .app-shell__switch-icon--down,
.app-shell__engagement.open .app-shell__switch-icon--down {
  opacity: 1;
}
.app-shell__switch:hover { background: var(--aw-on-dark-hover); color: var(--aw-on-dark); }
.app-shell__popover { position: absolute; z-index: 1200; top: calc(100% + 0.4rem); left: 0; }

.app-shell__actions {
  display: flex;
  align-items: center;
  gap: var(--aw-space-2);
  flex: 0 0 auto;
}
.app-shell__slot { display: contents; }

.app-shell__kebab {
  display: grid;
  place-items: center;
  width: var(--aw-shell-control);
  height: var(--aw-shell-control);
  border: 1px solid var(--aw-on-dark-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-on-dark-wash);
  color: var(--aw-on-dark);
  cursor: pointer;
  font-size: var(--aw-text-sm);
}
.app-shell__rail-toggle {
  display: none;
  flex: 0 0 auto;
  place-items: center;
  width: var(--aw-shell-control);
  height: var(--aw-shell-control);
  border: 1px solid var(--aw-on-dark-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-on-dark-wash);
  color: var(--aw-on-dark);
  cursor: pointer;
  font-size: var(--aw-text-sm);
}
.app-shell__rail-toggle:hover { background: var(--aw-on-dark-hover); }
.app-shell__crumb--group {
  color: var(--aw-on-navy-muted);
  font-weight: 400;
  cursor: default;
}

.app-shell__kebab:hover { background: var(--aw-on-dark-hover); }

.app-shell :where(a, button):focus-visible { outline: 2px solid var(--aw-mint); outline-offset: 2px; }

/* --- the teleported button ----------------------------------------------- */
/* It is rendered by the workspace shell, which owns its state, and lands here
   as a descendant — so the bar styles it, and the shell does not have to know
   what a header looks like. */
.app-shell__actions :deep(.p-button) {
  height: var(--aw-shell-control);
  padding: 0 0.7rem;
  border-radius: var(--aw-radius-control);
  font-size: var(--aw-text-sm);
  white-space: nowrap;
}
/* The assistant is the bar's one labelled control, and it is drawn like the
   kebab beside it — a wash on the navy, not a fill. It used to be the one
   filled teal button on every screen, which made it the loudest control on
   pages whose own primary is the next step of the audit; a screen gets one
   filled button and the bar does not spend it. Its icon carries the accent so
   it is still found first. Open reads as pressed, in the accent's own wash. */
.app-shell__actions :deep(.assistant-toggle.p-button),
.app-shell__actions :deep(.binder-new.p-button) {
  border-color: var(--aw-on-dark-line);
  background: var(--aw-on-dark-wash);
  color: var(--aw-on-dark);
}
.app-shell__actions :deep(.assistant-toggle.p-button .p-button-icon) { color: var(--aw-on-navy-accent); }
.app-shell__actions :deep(.assistant-toggle.p-button:hover),
.app-shell__actions :deep(.binder-new.p-button:hover) {
  border-color: var(--aw-on-dark-line);
  background: var(--aw-on-dark-hover);
  color: var(--aw-on-dark);
}
.app-shell__actions :deep(.assistant-toggle.on.p-button) {
  border-color: var(--aw-on-navy-accent-line);
  background: var(--aw-on-navy-accent-wash);
  color: var(--aw-on-navy-accent-ink);
}
/* A run that needs the auditor says so in the warning hue — as an edge and a
   word ("needs you"), the way every other state is marked, not as a fill. */
.app-shell__actions :deep(.assistant-toggle.attention.p-button) {
  border-color: var(--aw-on-navy-warn);
  color: var(--aw-on-navy-warn);
}
.app-shell__actions :deep(.assistant-toggle.attention.p-button .p-button-icon) { color: var(--aw-on-navy-warn); }

/* --- narrow ------------------------------------------------------------- */
/* The labelled button drops to an icon and the trail truncates its middle
   piece first, its current piece last. Nothing wraps and nothing is lost: the
   label survives as the tooltip and the accessible name it already carries. */
@media (max-width: 1280px) {
  .app-shell__actions :deep(.p-button) { width: var(--aw-shell-control); padding: 0; }
  .app-shell__actions :deep(.p-button .p-button-label) { display: none; }
  .app-shell__actions :deep(.p-button .p-button-icon.p-button-icon-left) { margin: 0; }
  .app-shell__crumb--engagement { max-width: 11.25rem; }
  .app-shell__crumb { max-width: 14rem; }
}
@media (max-width: 64rem) {
  .app-shell__rail-toggle { display: inline-grid; }
}
@media (max-width: 46rem) {
  .app-shell { padding-inline: var(--aw-space-3); }
  .app-shell__crumb--engagement { max-width: 8rem; }
  .app-shell__crumb { max-width: 10rem; }
}
</style>
