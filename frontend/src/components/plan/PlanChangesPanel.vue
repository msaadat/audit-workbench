<script setup lang="ts">
import { computed, ref } from 'vue'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'

import type { PlanAssessment, PlanChangeEntry, PlanDashboard } from '../../planTypes'
import { sentenceCase } from '../../format'
import { planDayKey, planTime } from './planFormat'

const props = defineProps<{
  changes: PlanChangeEntry[]
  assessment: PlanAssessment | null
  dashboard: PlanDashboard | null
}>()

const sourceFilter = ref<string>('ALL')
const targetFilter = ref<string>('ALL')
const search = ref('')

const SOURCE_LABELS: Record<string, { label: string; icon: string }> = {
  person: { label: 'Person', icon: 'aw-icon-user' },
  import: { label: 'Import', icon: 'aw-icon-upload' },
  carried_forward: { label: 'Carried forward', icon: 'aw-icon-arrow-right' },
  model: { label: 'Assistant', icon: 'aw-icon-sparkles' },
}

const SOURCE_OPTIONS = [
  { label: 'All sources', value: 'ALL' },
  ...Object.entries(SOURCE_LABELS).map(([value, meta]) => ({ label: meta.label, value })),
]

const FIELD_LABELS: Record<string, string> = {
  status: 'Status',
  linked_workspace_id: 'Linked audit',
  methodology_version: 'Methodology version',
  import: 'Imported',
  override: 'Rating override',
  override_justification: 'Override justification',
  in_scope: 'In scope',
  rationale: 'Rationale',
  last_audit_year: 'Last audit year',
  last_audit_opinion: 'Last audit opinion',
  business_group: 'Business group',
  engagement: 'Engagement',
  name: 'Name',
  description: 'Description',
}

// --- Names for what the log stores as ids ---
const unitNames = computed(() => new Map((props.assessment?.units ?? []).map(u => [u.id, u.name])))
const factorNames = computed(() => new Map((props.assessment?.methodology.factors ?? []).map(f => [f.id, f.name])))
const driverNames = computed(() => new Map((props.assessment?.drivers ?? []).map(d => [d.id, d.area])))

const lineNames = computed(() => {
  const map = new Map<string, string>()
  for (const line of props.dashboard?.plan_lines ?? props.assessment?.plan_lines ?? []) {
    map.set(line.id, line.title)
    // An occurrence is logged as `<line>:<occurrence>`; its own id may already carry the line's.
    for (const occ of line.occurrences) {
      map.set(occ.id, occ.label)
      map.set(`${line.id}:${occ.id}`, occ.label)
    }
  }
  return map
})

const workspaceNames = computed(() => {
  const map = new Map<string, string>()
  for (const line of props.dashboard?.plan_lines ?? []) {
    if (line.linked_workspace_id && line.linked_workspace_name) map.set(line.linked_workspace_id, line.linked_workspace_name)
    for (const occ of line.occurrences) {
      if (occ.linked_workspace_id && occ.linked_workspace_name) map.set(occ.linked_workspace_id, occ.linked_workspace_name)
    }
  }
  return map
})

function targetName(entry: PlanChangeEntry): string {
  const id = entry.entity_id
  switch (entry.entity_type) {
    case 'score':
    case 'unit':
      return unitNames.value.get(id) ?? id
    case 'plan_line':
      return lineNames.value.get(id) ?? lineNames.value.get(id.split(':')[0]) ?? id
    case 'driver':
      return driverNames.value.get(id) ?? id
    case 'assessment':
      return `${id} assessment`
    default:
      return `${sentenceCase(entry.entity_type)} ${id}`
  }
}

function fieldLabel(entry: PlanChangeEntry): string {
  const field = entry.field
  if (field.startsWith('factor.')) {
    const id = field.slice('factor.'.length)
    return factorNames.value.get(id) ?? sentenceCase(id)
  }
  if (field.startsWith('factor_note.')) {
    const id = field.slice('factor_note.'.length)
    return `Note on ${factorNames.value.get(id) ?? sentenceCase(id)}`
  }
  return FIELD_LABELS[field] ?? sentenceCase(field.replaceAll('.', ' '))
}

function valueText(entry: PlanChangeEntry, val: unknown): string {
  if (val === null || val === undefined || val === '') return '—'
  if (typeof val === 'boolean') return val ? 'Yes' : 'No'
  if (typeof val === 'object') return JSON.stringify(val)
  const text = String(val)
  if (entry.field === 'linked_workspace_id') return workspaceNames.value.get(text) ?? text
  if (entry.field === 'status') return sentenceCase(text)
  return text
}

function sourceMeta(source: string) {
  return SOURCE_LABELS[source] ?? { label: sentenceCase(source), icon: 'aw-icon-circle' }
}

const targetOptions = computed(() => {
  const names = new Set(props.changes.map(targetName))
  return [
    { label: 'All units and lines', value: 'ALL' },
    ...[...names].sort((a, b) => a.localeCompare(b)).map(name => ({ label: name, value: name })),
  ]
})

const filtered = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.changes.filter(entry => {
    if (sourceFilter.value !== 'ALL' && entry.source !== sourceFilter.value) return false
    if (targetFilter.value !== 'ALL' && targetName(entry) !== targetFilter.value) return false
    if (!q) return true
    const hay = [
      targetName(entry),
      fieldLabel(entry),
      valueText(entry, entry.from_value),
      valueText(entry, entry.to_value),
      entry.reason,
      entry.actor,
    ].join(' ').toLowerCase()
    return hay.includes(q)
  })
})

// Newest day first, each day's entries newest first, as the log is written.
const days = computed(() => {
  const groups = new Map<string, PlanChangeEntry[]>()
  for (const entry of filtered.value) {
    const key = planDayKey(entry.at)
    const list = groups.get(key) ?? []
    list.push(entry)
    groups.set(key, list)
  }
  return [...groups.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([key, entries]) => ({
      key,
      label: dayLabel(key),
      entries: [...entries].sort((a, b) => b.at.localeCompare(a.at)),
    }))
})

function dayLabel(key: string): string {
  const date = new Date(`${key}T00:00:00`)
  if (Number.isNaN(date.getTime())) return key
  return date.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
}

const filtersActive = computed(
  () => sourceFilter.value !== 'ALL' || targetFilter.value !== 'ALL' || !!search.value.trim(),
)

function clearFilters() {
  sourceFilter.value = 'ALL'
  targetFilter.value = 'ALL'
  search.value = ''
}
</script>

<template>
  <div class="changes-panel">
    <div class="changes-controls">
      <InputText v-model="search" placeholder="Search changes" size="small" class="search-box" />
      <Select
        v-model="targetFilter"
        :options="targetOptions"
        option-label="label"
        option-value="value"
        filter
        size="small"
        class="target-select"
      />
      <Select v-model="sourceFilter" :options="SOURCE_OPTIONS" option-label="label" option-value="value" size="small" />
      <button v-if="filtersActive" type="button" class="link-btn" @click="clearFilters">Clear filters</button>
      <span class="count muted">{{ filtered.length }} of {{ changes.length }}</span>
    </div>

    <p v-if="!changes.length" class="empty">Nothing has changed in this year's assessment yet.</p>
    <p v-else-if="!filtered.length" class="empty">No changes match these filters.</p>

    <section v-for="day in days" :key="day.key" class="day">
      <h3 class="day__head">{{ day.label }}</h3>
      <ol class="entries">
        <li v-for="entry in day.entries" :key="entry.id" class="entry">
          <span class="entry__time mono">{{ planTime(entry.at) }}</span>
          <div class="entry__body">
            <div class="entry__what">
              <strong>{{ targetName(entry) }}</strong>
              <span class="muted">·</span>
              <span>{{ fieldLabel(entry) }}</span>
            </div>
            <div class="entry__values">
              <template v-if="entry.from_value !== null && entry.from_value !== undefined && entry.from_value !== ''">
                <span class="from">{{ valueText(entry, entry.from_value) }}</span>
                <i class="aw-icon aw-icon-arrow-right arrow" aria-label="changed to" />
              </template>
              <span class="to">{{ valueText(entry, entry.to_value) }}</span>
            </div>
            <p v-if="entry.reason" class="entry__reason">{{ entry.reason }}</p>
          </div>
          <span class="entry__who">
            <i class="aw-icon" :class="sourceMeta(entry.source).icon" aria-hidden="true" />
            {{ sourceMeta(entry.source).label }}
            <template v-if="entry.actor && entry.source === 'person'"> · {{ entry.actor }}</template>
          </span>
        </li>
      </ol>
    </section>
  </div>
</template>

<style scoped>
.changes-panel {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
}

.changes-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aw-space-2);
}

.search-box {
  min-width: 15rem;
}

.target-select {
  min-width: 14rem;
}

.count {
  margin-left: auto;
  font-size: var(--aw-text-sm);
}

.day {
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  padding: var(--aw-space-3) var(--aw-space-4);
}

.day__head {
  margin: 0 0 var(--aw-space-2);
  font-size: var(--aw-text-sm);
  font-weight: 650;
  color: var(--aw-ink-strong);
}

.entries {
  list-style: none;
  margin: 0;
  padding: 0;
}

.entry {
  display: grid;
  grid-template-columns: 5rem minmax(0, 1fr) auto;
  gap: var(--aw-space-3);
  align-items: baseline;
  padding: 0.55rem 0;
  border-top: 1px solid var(--aw-border);
  font-size: var(--aw-text-sm);
}

.entry:first-child {
  border-top: none;
}

.entry__time {
  white-space: nowrap;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}

.entry__what {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  color: var(--aw-ink);
}

.entry__what strong {
  color: var(--aw-ink-strong);
}

.entry__values {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
  margin-top: 0.15rem;
}

.from {
  color: var(--aw-muted);
  text-decoration: line-through;
  text-decoration-color: var(--aw-border-strong);
}

.arrow {
  color: var(--aw-muted);
  font-size: 0.8em;
}

.to {
  color: var(--aw-ink-strong);
  font-weight: 500;
}

.entry__reason {
  margin: 0.2rem 0 0;
  color: var(--aw-ink-soft);
  max-width: var(--aw-measure);
}

.entry__who {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  white-space: nowrap;
}

.link-btn {
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-teal);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}

.muted {
  color: var(--aw-muted);
}

.mono {
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
}

.empty {
  margin: 0;
  padding: var(--aw-space-5);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  color: var(--aw-muted);
  text-align: center;
}
</style>
