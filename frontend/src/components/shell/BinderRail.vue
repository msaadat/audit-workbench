<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import { api } from '../../api'
import { useShellLayout } from '../../composables/useShellLayout'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'
import type { WorkspaceSummary } from '../../types'
import type { FileTree } from '../files/fileTree'
import type { ReviewQueue } from '../review/reviewQueue'
import BinderRailEntry from './BinderRailEntry.vue'
import { buildRail } from './binderRail'
import type { RailEntry, RailLink } from './binderRail'

/**
 * The binder rail (docs/ui-redesign.md §3): the engagement's one navigation in
 * the binder layout, every heading of the audit file in one left pane.
 *
 * It reads what already exists — `GET /files/tree` for the files and
 * `GET /sign-off/queue` for what awaits a person — and refetches whenever the
 * shell's workspace is reloaded, which is what every commit, import and page
 * edit already triggers. Each row opens the page the classic shell opens, at
 * the same URL; only the frame differs.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()

const route = useRoute()
const router = useRouter()
const { railCollapsed, toggleRail } = useShellLayout()

const tree = ref<FileTree | null>(null)
const reviewCount = ref<number | null>(null)
const failed = ref(false)

async function load() {
  const base = `/api/workspaces/${props.workspace.id}`
  const [files, queue] = await Promise.allSettled([
    api.get<FileTree>(`${base}/files/tree`),
    api.get<ReviewQueue>(`${base}/sign-off/queue`),
  ])
  if (files.status === 'fulfilled') tree.value = files.value
  failed.value = files.status === 'rejected'
  reviewCount.value = queue.status === 'fulfilled' ? queue.value.count : null
}

// The shell replaces its workspace object on every reload, so a new object is
// the signal that something the rail lists may have moved.
watch(() => props.workspace, () => { void load() }, { immediate: true })

const sections = computed(() => buildRail(tree.value, reviewCount.value))

function routeFor(link: RailLink) {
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

/** Open by default: the lists a person scans. Closed: the interim page splits. */
const expanded = ref(new Set<string>(['criteria', 'rcm', 'registers', 'analysis', 'testing', 'other']))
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

/** Collapsed, the rail keeps the top-level rows as icons. */
const iconRows = computed(() => sections.value.flatMap(section =>
  section.entries.filter(entry => entry.link).map(entry => ({ section: section.id, entry }))))
</script>

<template>
  <nav class="rail" :class="{ 'rail--collapsed': railCollapsed }" aria-label="Engagement binder">
    <template v-if="!railCollapsed">
      <div class="rail__head">
        <button type="button" class="rail__collapse" aria-label="Collapse the binder" title="Collapse the binder" @click="toggleRail">
          <i class="aw-icon aw-icon-panel-left-close" aria-hidden="true" />
        </button>
      </div>
      <div class="rail__body">
        <p v-if="failed" class="rail__failed aw-type-meta">The engagement's files could not be listed.</p>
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
            />
          </ul>
        </section>
      </div>
    </template>

    <template v-else>
      <button type="button" class="rail__collapse" aria-label="Open the binder" title="Open the binder" @click="toggleRail">
        <i class="aw-icon aw-icon-panel-left" aria-hidden="true" />
      </button>
      <RouterLink
        v-for="row in iconRows"
        :key="row.entry.id"
        :to="routeFor(row.entry.link!)"
        class="rail__icon"
        :class="{ 'rail__icon--active': activePath[0] === row.entry.id }"
        :aria-label="row.entry.label"
        :title="row.entry.label"
      ><i :class="row.entry.icon" aria-hidden="true" /></RouterLink>
    </template>
  </nav>
</template>

<style scoped>
.rail {
  flex: 0 0 15rem;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--aw-border);
  background: var(--aw-canvas);
}
.rail--collapsed {
  flex-basis: 2.75rem;
  align-items: center;
  gap: 0.25rem;
  padding-top: 0.375rem;
}

.rail__head {
  display: flex;
  justify-content: flex-end;
  padding: 0.375rem 0.375rem 0;
}
.rail__collapse,
.rail__icon {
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
.rail__icon:hover { background: var(--aw-panel-wash); color: var(--aw-ink-strong); }
.rail__icon--active { background: var(--aw-accent-soft); color: var(--aw-accent); }
.rail :where(a, button):focus-visible { outline: 2px solid var(--aw-accent); outline-offset: -2px; }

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
