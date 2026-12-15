<script setup lang="ts">
import { pageModules } from '../../views/pageModules'
import { computed, inject, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import type { RouteLocationRaw } from 'vue-router'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'

import { binderCreateKey } from '../../composables/useBinderCreate'
import { useBinderFiles } from '../../composables/useBinderFiles'
import { useBinderTrail } from '../../composables/useShell'
import { useShellLayout } from '../../composables/useShellLayout'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import type { WorkspaceSummary } from '../../types'
import BinderRailEntry from './BinderRailEntry.vue'
import { createOptions } from './binderCreate'
import { binderBreadcrumbs, buildRail } from './binderRail'
import type { RailEntry, RailLink, RailSection } from './binderRail'

/**
 * The binder rail (docs/ui-redesign.md §3): the engagement's one navigation in
 * the binder layout, every heading of the audit file in one left pane.
 *
 * It reads what already exists — `GET /files/tree` for the files and
 * `GET /sign-off/queue` for what awaits a person — and refetches whenever the
 * shell's workspace is reloaded, which is what every commit, import and page
 * edit already triggers. Each row opens the page the classic shell opens, at
 * the same URL; only the frame differs.
 *
 * An annual audit plan draws this same rail over its own sections: it passes
 * them as `sections`, with the `routeFor` that opens each, and nothing is
 * fetched.
 */

const props = defineProps<{
  workspace: WorkspaceSummary
  sections?: RailSection[]
  routeFor?: (link: RailLink) => RouteLocationRaw
  label?: string
}>()

const route = useRoute()
const router = useRouter()
const shellLayout = useShellLayout()
// Below 64rem the rail moves to a slide-over overlay opened from the header
// toggle so wide workpapers keep full canvas width without touching desktop prefs.
const narrowQuery = window.matchMedia?.('(max-width: 64rem)')
const isNarrow = ref(narrowQuery?.matches ?? false)
function onResize(event: MediaQueryListEvent) {
  isNarrow.value = event.matches
  if (!event.matches) shellLayout.closeRailOverlay()
}
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && shellLayout.railOverlayOpen.value) shellLayout.closeRailOverlay()
}
narrowQuery?.addEventListener('change', onResize)
window.addEventListener('keydown', onKeydown)
onUnmounted(() => {
  narrowQuery?.removeEventListener('change', onResize)
  window.removeEventListener('keydown', onKeydown)
})
watch(() => route.fullPath, () => { shellLayout.closeRailOverlay() })
const overlayOpen = computed(() => isNarrow.value && shellLayout.railOverlayOpen.value)
const railCollapsed = computed(() => !isNarrow.value && shellLayout.railCollapsed.value)
function toggleRail() {
  if (isNarrow.value) shellLayout.closeRailOverlay()
  else shellLayout.toggleRail()
}

const { files, load } = useBinderFiles(props.workspace.id)
const shell = inject(workspaceContextKey, null)
const create = inject(binderCreateKey, null)

// One update after the summary and status settle, regardless of arrival order.
watch(shell?.refreshed ?? (() => props.workspace), () => { if (!props.sections) void load() }, { immediate: true })

const sections = computed(() => props.sections ?? buildRail(files.tree, files.reviewCount))

/** The `+` beside a heading: its one addition, or a menu of them. */
const addMenu = ref<InstanceType<typeof Menu> | null>(null)
const addItems = ref<MenuItem[]>([])
function offer(entry: RailEntry, event: MouseEvent) {
  if (!entry.create || !create) return
  const options = createOptions(entry.create, create.facts.value)
  if (options.length === 1 && !options[0].disabled) {
    create.run(options[0])
    return
  }
  addItems.value = options.map(option => ({
    label: option.label,
    icon: option.icon,
    disabled: Boolean(option.disabled),
    title: option.disabled,
    command: () => create.run(option),
  }))
  addMenu.value?.toggle(event)
}

let hoverTimer: number | undefined
function cancelWarmup() { window.clearTimeout(hoverTimer) }
onUnmounted(cancelWarmup)
function warmPage(event: Event) {
  cancelWarmup()
  if (props.sections || !(event.target instanceof Element)) return
  const href = event.target.closest('a')?.getAttribute('href')
  if (!href) return
  const target = router.resolve(href)
  const key = target.name === 'workspace' ? 'overview' : String(target.params.section)
  if (!Object.hasOwn(pageModules, key)) return
  hoverTimer = window.setTimeout(() => {
    void pageModules[key as keyof typeof pageModules]().catch(() => {})
  }, 100)
}

function routeFor(link: RailLink): RouteLocationRaw {
  if (props.routeFor) return props.routeFor(link)
  return workspaceRoute(props.workspace.id, link.destination, link.state ?? {})
}

/**
 * The row for the page in view: the one whose link resolves to this path with
 * all its query, the most specific (most query, then deepest) when several do.
 */
const activePath = computed(() => {
  let best: { ids: string[]; keys: number; depth: number } | null = null
  const walk = (entries: RailEntry[], trail: string[]) => {
    for (const entry of entries) {
      const ids = [...trail, entry.id]
      if (entry.link) {
        const target = router.resolve(routeFor(entry.link))
        const query = target.query as Record<string, unknown>
        const matches = target.path === route.path
          && Object.entries(query).every(([key, value]) => String(route.query[key] ?? '') === String(value))
        const keys = Object.keys(query).length
        if (matches && (!best || keys > best.keys || (keys === best.keys && ids.length > best.depth))) {
          best = { ids, keys, depth: ids.length }
        }
      }
      if (entry.children) walk(entry.children, ids)
    }
  }
  for (const section of sections.value) walk(section.entries, [])
  return (best as { ids: string[] } | null)?.ids ?? []
})
const activeId = computed(() => activePath.value[activePath.value.length - 1] ?? null)
if (!props.sections) {
  useBinderTrail(() => binderBreadcrumbs(sections.value, activePath.value, routeFor))
}

/** Open by default: the lists a person scans. Closed: the interim page splits. */
const expanded = ref(new Set<string>(['files', 'criteria', 'rcm', 'registers', 'analysis', 'testing']))
watch(activePath, path => {
  // The path to the page in view is always open.
  const next = new Set(expanded.value)
  for (const id of path.slice(0, -1)) next.add(id)
  expanded.value = next
}, { immediate: true })

function toggle(id: string) {
  const next = new Set(expanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expanded.value = next
}

/**
 * Collapsed, the rail keeps top-level destinations as icons — expanding
 * grouping headings (Criteria) and split testing registers (Data tests +
 * Document tests) so every primary workpaper stays reachable without
 * expanding the sidebar.
 */
const iconRows = computed(() => sections.value.flatMap(section =>
  section.entries.flatMap(entry => {
    if ((entry.group && !entry.link) || (entry.id === 'testing' && entry.children?.length)) {
      return (entry.children ?? [])
        .filter(child => child.link)
        .map(child => ({ section: section.id, entry: child }))
    }
    return entry.link ? [{ section: section.id, entry }] : []
  }),
))
</script>

<template>
  <div
    v-if="overlayOpen"
    class="rail-backdrop"
    aria-hidden="true"
    @click="shellLayout.closeRailOverlay()"
  />
  <nav
    v-if="!isNarrow || overlayOpen"
    class="rail"
    @pointerover="warmPage"
    @pointerleave="cancelWarmup"
    @focusin="warmPage"
    @focusout="cancelWarmup"
    :class="{ 'rail--collapsed': railCollapsed, 'rail--overlay': overlayOpen }"
    :aria-label="label || 'Engagement binder'"
  >
    <template v-if="!railCollapsed">
      <div class="rail__head">
        <button
          type="button"
          class="rail__collapse"
          :aria-label="overlayOpen ? 'Close sidebar' : 'Collapse sidebar'"
          :title="overlayOpen ? 'Close sidebar' : 'Collapse sidebar'"
          @click="toggleRail"
        >
          <i :class="overlayOpen ? 'aw-icon aw-icon-x' : 'aw-icon aw-icon-panel-left-close'" aria-hidden="true" />
        </button>
      </div>
      <div class="rail__body">
        <p v-if="files.failed && !$props.sections" class="rail__failed aw-type-meta">Couldn't load files.</p>
        <section v-for="section in sections" :key="section.id" class="rail__section" :class="`rail__section--${section.id}`">
          <h2 v-if="section.id !== 'pulse'" class="rail__section-label">{{ section.label }}</h2>
          <ul class="rail__list">
            <BinderRailEntry
              v-for="entry in section.entries"
              :key="entry.id"
              :entry="entry"
              :depth="0"
              :expanded="expanded"
              :activeId="activeId"
              :routeFor="routeFor"
              @toggle="toggle"
              @create="offer"
            />
          </ul>
        </section>
      </div>
    </template>

    <template v-else>
      <button type="button" class="rail__collapse" aria-label="Expand sidebar" title="Expand sidebar" @click="toggleRail">
        <i class="aw-icon aw-icon-panel-left" aria-hidden="true" />
      </button>
      <RouterLink
        v-for="row in iconRows"
        :key="row.entry.id"
        :to="routeFor(row.entry.link!)"
        class="rail__icon"
        :class="{ 'rail__icon--active': activePath.includes(row.entry.id) }"
        :aria-current="activePath.includes(row.entry.id) ? 'page' : undefined"
        :aria-label="row.entry.label"
        :title="row.entry.label"
      ><i :class="row.entry.icon" aria-hidden="true" /></RouterLink>
    </template>
    <Menu ref="addMenu" :model="addItems" popup />
  </nav>
</template>

<style scoped>
.rail {
  flex: 0 0 15rem;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--aw-border);
  background: var(--aw-panel);
}
.rail-backdrop {
  position: fixed;
  z-index: 1090;
  inset: var(--aw-shell-height, 44px) 0 0;
  background: rgb(7 22 43 / 32%);
}
.rail--overlay {
  position: fixed;
  z-index: 1100;
  top: var(--aw-shell-height, 44px);
  bottom: 0;
  left: 0;
  width: min(17rem, 84vw);
  box-shadow: var(--aw-shadow-lg);
}
.rail--collapsed {
  overflow-y: auto;
  flex-basis: 2.75rem;
  align-items: center;
  gap: 0.25rem;
  padding: 0.375rem 0 0.5rem;
}

.rail__head {
  display: flex;
  justify-content: flex-end;
  padding: 0.375rem 0.375rem 0;
}
.rail__collapse,
.rail__icon {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 2rem;
  height: 2rem;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: none;
  color: var(--aw-muted);
  cursor: pointer;
  text-decoration: none;
}
.rail__collapse:hover,
.rail__icon:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }
.rail__icon--active, .rail__icon--active:hover { background: var(--aw-teal-soft); color: var(--aw-teal); }
.rail :where(a, button):focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }

.rail__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 0.5rem 1rem;
}
.rail__failed { margin: 0.5rem; }

.rail__section + .rail__section { margin-top: 0.875rem; }
/* The toolkit sits at the foot of the binder, below a rule, as the
   engagement's configuration rather than its content. */
.rail__section--toolkit { padding-top: 0.75rem; border-top: 1px solid var(--aw-border); }
.rail__section-label {
  margin: 0 0 0.25rem;
  padding: 0 0.5rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.rail__list { margin: 0; padding: 0; }
</style>
