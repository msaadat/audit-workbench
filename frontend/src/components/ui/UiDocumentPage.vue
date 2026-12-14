<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useSlots, watch } from 'vue'
import Button from 'primevue/button'
import Drawer from 'primevue/drawer'

import { useScrollMemory } from '../../composables/usePageMemory'
import type { OutlineEntry } from './markdownOutline'

/**
 * A long written work product on a full-width desk.
 *
 * Keeps reading and editing centered without stacking left/right rails beside
 * the workspace binder: `Contents` lives in a compact dropdown at the top-left
 * (with `h3` sub-headings collapsed under inactive `h2` sections), contextual
 * metadata/issues slide open in a right drawer on demand, and urgent notices
 * sit in a slim banner strip above the sheet.
 */

const props = withDefaults(defineProps<{
  entries: OutlineEntry[]
  scrollKey?: string
  /** Label for the outline trigger and navigation landmark (`Contents`). */
  outlineLabel?: string
  /** Headings a caller wants marked — dots on problem or exception sections. */
  marks?: Record<string, 'bad' | 'warn'>
  /** Badges beside a heading, e.g. `Excluded` on detailed findings. */
  badges?: Record<string, string>
  /** Title and button label for the slide-over details/issues drawer. */
  railLabel?: string
  /** Optional numeric/text badge on the drawer trigger (e.g. issue count). */
  railBadge?: number | string | null
  /** Accent tone for the drawer trigger badge. */
  railTone?: 'neutral' | 'warn' | 'bad'
  /**
   * The document column fills available height and owns its own scrolling —
   * used when a Markdown editor is mounted inside it.
   */
  fills?: boolean
}>(), {
  outlineLabel: 'Contents',
  marks: () => ({}),
  badges: () => ({}),
  railLabel: 'Details',
  railBadge: null,
  railTone: 'neutral',
  fills: false,
})

const vRememberScroll = useScrollMemory()
const slots = useSlots()
const hasRail = computed(() => Boolean(slots.rail))
const hasBanner = computed(() => Boolean(slots.banner))

const scroller = ref<HTMLElement | null>(null)
const outlineWrap = ref<HTMLElement | null>(null)
const active = ref<string>('')
const outlineOpen = ref(false)
const railOpen = ref(false)
/** Sections explicitly toggled open/closed by the user, plus an expand-all toggle. */
const expanded = ref<Record<string, boolean>>({})
const expandAll = ref(false)

defineExpose({
  openRail: () => { railOpen.value = true },
  closeRail: () => { railOpen.value = false },
})

const HEADING_OFFSET = 12

function headingNode(root: HTMLElement, id: string): HTMLElement | null {
  return root.querySelector<HTMLElement>(`[id="${id.replace(/["\\]/g, '\\$&')}"]`)
}

function trackActive() {
  const root = scroller.value
  if (!root) return
  if (root.scrollTop <= 0) {
    active.value = props.entries[0]?.id ?? ''
    return
  }
  const top = root.getBoundingClientRect().top + HEADING_OFFSET + 8
  let current = props.entries[0]?.id ?? ''
  for (const entry of props.entries) {
    const node = headingNode(root, entry.id)
    if (node && node.getBoundingClientRect().top <= top) current = entry.id
  }
  active.value = current
}

let frame = 0
function onScroll() {
  if (frame) return
  frame = requestAnimationFrame(() => { frame = 0; trackActive() })
}
watch(scroller, (node, previous) => {
  previous?.removeEventListener('scroll', onScroll)
  node?.addEventListener('scroll', onScroll, { passive: true })
  if (node) trackActive()
})
watch(() => props.entries, () => trackActive())

function onDocumentClick(event: MouseEvent) {
  if (!outlineOpen.value) return
  const target = event.target as Node | null
  if (target && outlineWrap.value?.contains(target)) return
  outlineOpen.value = false
}
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && outlineOpen.value) outlineOpen.value = false
}
onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  if (frame) cancelAnimationFrame(frame)
  scroller.value?.removeEventListener('scroll', onScroll)
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onKeydown)
})

function jump(id: string) {
  const root = scroller.value
  const node = root ? headingNode(root, id) : null
  outlineOpen.value = false
  if (!root || !node) return
  const delta = node.getBoundingClientRect().top - root.getBoundingClientRect().top
  root.scrollTop = root.scrollTop + delta - HEADING_OFFSET
  active.value = id
}

interface OutlineGroup {
  entry: OutlineEntry
  children: OutlineEntry[]
}

/** Group `h3`/`h4` sub-headings under their preceding `h2` so long documents stay scannable. */
const outlineGroups = computed<OutlineGroup[]>(() => {
  const groups: OutlineGroup[] = []
  let currentH2: OutlineGroup | null = null
  for (const entry of props.entries) {
    if (entry.level <= 2) {
      const group: OutlineGroup = { entry, children: [] }
      groups.push(group)
      currentH2 = entry.level === 2 ? group : null
    } else if (currentH2) {
      currentH2.children.push(entry)
    } else {
      groups.push({ entry, children: [] })
    }
  }
  return groups
})

const hasSubsections = computed(() => outlineGroups.value.some(group => group.children.length > 0))

function isGroupExpanded(group: OutlineGroup): boolean {
  if (!group.children.length) return false
  if (expandAll.value) return true
  const override = expanded.value[group.entry.id]
  if (override !== undefined) return override
  return group.entry.id === active.value || group.children.some(child => child.id === active.value)
}

function toggleGroup(id: string, group: OutlineGroup) {
  expanded.value = { ...expanded.value, [id]: !isGroupExpanded(group) }
}

/** Roll up child marks onto collapsed `h2` rows so issues/exceptions never vanish. */
function groupMark(group: OutlineGroup): 'bad' | 'warn' | undefined {
  const own = props.marks[group.entry.id]
  if (own === 'bad') return 'bad'
  if (isGroupExpanded(group)) return own
  let rolled: 'bad' | 'warn' | undefined = own
  for (const child of group.children) {
    const tone = props.marks[child.id]
    if (tone === 'bad') return 'bad'
    if (tone === 'warn') rolled = 'warn'
  }
  return rolled
}

const activeEntry = computed(() =>
  props.entries.find(entry => entry.id === active.value) ?? props.entries[0] ?? null,
)
const activeLabel = computed(() => {
  const entry = activeEntry.value
  if (!entry) return props.outlineLabel
  const text = entry.label ?? entry.text
  return entry.number ? `${entry.number} ${text}` : text
})
const outlineTone = computed<'bad' | 'warn' | undefined>(() => {
  const values = Object.values(props.marks)
  if (values.includes('bad')) return 'bad'
  if (values.includes('warn')) return 'warn'
  return undefined
})
</script>

<template>
  <div class="document-page">
    <div class="doc-bar aw-screen-only">
      <div ref="outlineWrap" class="outline-wrap">
        <button
          type="button"
          class="outline-trigger"
          :aria-expanded="outlineOpen"
          :aria-label="outlineLabel"
          :disabled="!entries.length"
          @click.stop="outlineOpen = !outlineOpen"
        >
          <i class="aw-icon aw-icon-list" aria-hidden="true" />
          <span v-if="outlineTone" class="mark" :data-tone="outlineTone" aria-hidden="true" />
          <span class="outline-trigger__text">{{ activeLabel }}</span>
          <i
            class="aw-icon outline-trigger__chev"
            :class="outlineOpen ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'"
            aria-hidden="true"
          />
        </button>

        <nav v-if="outlineOpen" class="outline outline-popover" :aria-label="outlineLabel">
          <div class="outline__head">
            <span class="aw-label">{{ outlineLabel }}</span>
            <button
              v-if="hasSubsections"
              type="button"
              class="outline__expand"
              @click="expandAll = !expandAll"
            >
              {{ expandAll ? 'Collapse' : 'Expand all' }}
            </button>
          </div>

          <div class="outline__list">
            <template v-for="group in outlineGroups" :key="group.entry.id">
              <div class="outline__row">
                <button
                  type="button"
                  :class="['entry', `level-${group.entry.level}`, { active: group.entry.id === active }]"
                  @click="jump(group.entry.id)"
                >
                  <span v-if="groupMark(group)" class="mark" :data-tone="groupMark(group)" aria-hidden="true" />
                  <span v-if="group.entry.number" class="num">{{ group.entry.number }}</span>
                  <span class="text">{{ group.entry.label ?? group.entry.text }}</span>
                  <span v-if="badges[group.entry.id]" class="badge">{{ badges[group.entry.id] }}</span>
                </button>
                <button
                  v-if="group.children.length"
                  type="button"
                  class="outline__toggle"
                  :aria-expanded="isGroupExpanded(group)"
                  :aria-label="isGroupExpanded(group) ? 'Collapse subsections' : 'Expand subsections'"
                  @click.stop="toggleGroup(group.entry.id, group)"
                >
                  <i
                    class="aw-icon"
                    :class="isGroupExpanded(group) ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'"
                    aria-hidden="true"
                  />
                </button>
              </div>
              <template v-if="isGroupExpanded(group)">
                <button
                  v-for="child in group.children"
                  :key="child.id"
                  type="button"
                  :class="['entry', `level-${child.level}`, { active: child.id === active }]"
                  @click="jump(child.id)"
                >
                  <span v-if="marks[child.id]" class="mark" :data-tone="marks[child.id]" aria-hidden="true" />
                  <span v-if="child.number" class="num">{{ child.number }}</span>
                  <span class="text">{{ child.label ?? child.text }}</span>
                  <span v-if="badges[child.id]" class="badge">{{ badges[child.id] }}</span>
                </button>
              </template>
            </template>
            <p v-if="!entries.length" class="empty">Nothing drafted yet.</p>
          </div>
          <slot name="outline-foot" />
        </nav>
      </div>

      <span class="doc-bar__grow" />

      <div class="doc-bar__actions">
        <slot name="toolbar" />
        <Button
          v-if="hasRail"
          class="rail-trigger"
          size="small"
          outlined
          severity="secondary"
          :aria-expanded="railOpen"
          @click="railOpen = true"
        >
          <i class="aw-icon aw-icon-panel-right" aria-hidden="true" />
          <span>{{ railLabel }}</span>
          <span
            v-if="railBadge !== null && railBadge !== undefined && railBadge !== '' && railBadge !== 0"
            class="rail-badge aw-figure"
            :data-tone="railTone"
          >{{ railBadge }}</span>
        </Button>
      </div>
    </div>

    <div v-if="hasBanner" class="doc-banner aw-screen-only">
      <slot name="banner" />
    </div>

    <div :key="scrollKey" ref="scroller" v-remember-scroll="scrollKey" class="middle" :class="{ fills }"><slot /></div>

    <Drawer
      v-if="hasRail"
      v-model:visible="railOpen"
      position="right"
      :header="railLabel"
      :style="{ width: 'min(24rem, 94vw)' }"
    >
      <div class="rail"><slot name="rail" /></div>
    </Drawer>
  </div>
</template>

<style scoped>
.document-page {
  display: flex; flex-direction: column; gap: .625rem;
  flex: 1; min-height: 0; min-width: 0;
}

.doc-bar {
  position: relative; z-index: 4;
  display: flex; align-items: center; gap: .5rem; flex-wrap: wrap;
  min-width: 0;
}
.doc-bar__grow { flex: 1; min-width: .5rem; }
.doc-bar__actions { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }

.outline-wrap { position: relative; min-width: 0; max-width: min(26rem, 60vw); }
.outline-trigger {
  display: inline-flex; align-items: center; gap: .45rem;
  max-width: 100%; height: 2rem; padding: 0 .625rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 500;
  cursor: pointer;
}
.outline-trigger:hover:not(:disabled) { border-color: var(--aw-border-strong); background: var(--aw-raised); }
.outline-trigger:disabled { opacity: .55; cursor: default; }
.outline-trigger__text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.outline-trigger__chev { color: var(--aw-muted); font-size: .7rem; flex: none; }

.outline-popover {
  position: absolute; top: calc(100% + .375rem); left: 0; z-index: 20;
  width: min(23rem, 86vw); max-height: min(28rem, 68vh);
  display: flex; flex-direction: column;
  padding: .625rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel); box-shadow: var(--aw-shadow-lg, 0 12px 32px rgba(0, 0, 0, .14));
}
.outline__head {
  display: flex; align-items: center; justify-content: space-between; gap: .5rem;
  padding: 0 .25rem .45rem; margin-bottom: .35rem;
  border-bottom: 1px solid var(--aw-border);
}
.outline__head .aw-label { margin: 0; }
.outline__expand {
  padding: 0; border: 0; background: none;
  color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600;
  cursor: pointer;
}
.outline__expand:hover { text-decoration: underline; }
.outline__list {
  display: flex; flex-direction: column; gap: 1px;
  overflow-y: auto; min-height: 0;
}
.outline__row { display: flex; align-items: center; gap: .125rem; min-width: 0; }
.outline__toggle {
  flex: none; display: inline-flex; align-items: center; justify-content: center;
  width: 1.5rem; height: 1.5rem; padding: 0; border: 0; border-radius: var(--aw-radius-control);
  background: none; color: var(--aw-muted); font-size: .7rem; cursor: pointer;
}
.outline__toggle:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }

.entry {
  display: flex; align-items: baseline; gap: .375rem;
  flex: 1; width: 100%; min-width: 0;
  padding: .3rem .5rem;
  border: 0; border-left: 2px solid transparent; border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0;
  background: none; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-sm); text-align: left; cursor: pointer;
}
.entry:hover { color: var(--aw-ink-strong); background: var(--aw-raised); }
.entry:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.entry.active { border-left-color: var(--aw-teal); color: var(--aw-teal-strong); font-weight: 600; }
.entry.level-3, .entry.level-4 { padding-left: 1.375rem; font-size: var(--aw-text-xs); }
.entry .text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.entry .num {
  flex: none; min-width: 1.5em;
  color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.entry.active .num { color: var(--aw-teal); }
.mark { width: 7px; height: 7px; flex: none; border-radius: 50%; background: var(--aw-border-strong); }
.mark[data-tone='bad'] { background: var(--aw-danger); }
.mark[data-tone='warn'] { background: var(--aw-warn); }
.badge {
  flex: none; padding: 0 .35rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-warn-soft); color: var(--aw-warn-ink);
  font-size: var(--aw-text-2xs); font-weight: 700;
}
.outline .empty { margin: 0; padding: .35rem .5rem; color: var(--aw-muted); font-size: var(--aw-text-sm); }

.rail-trigger { display: inline-flex; align-items: center; gap: .4rem; }
.rail-badge {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 1.2rem; height: 1.2rem; padding: 0 .35rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-raised); color: var(--aw-ink-soft);
  font-size: var(--aw-text-2xs); font-weight: 700;
}
.rail-badge[data-tone='warn'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.rail-badge[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger); }

.doc-banner { flex: none; min-width: 0; }

.middle {
  display: flex; flex-direction: column; gap: 1rem;
  flex: 1; min-width: 0; min-height: 0; overflow-y: auto;
  scrollbar-gutter: stable;
}
.middle.fills { overflow: hidden; }
.middle.fills > :deep(*) { flex: 1; min-height: 0; }

.rail {
  display: flex; flex-direction: column; gap: 1rem;
  min-width: 0;
}
</style>
