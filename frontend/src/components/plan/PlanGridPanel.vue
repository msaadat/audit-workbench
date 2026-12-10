<script setup lang="ts">
import { computed, ref } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import Drawer from 'primevue/drawer'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type { PlanAssessment, PlanComputedUnit, PlanFactor } from '../../planTypes'
import PlanUniverseGlance from './PlanUniverseGlance.vue'
import PlanOverview from './PlanOverview.vue'
import { ratingTones, toneStyle } from './planTones'
import { impactsByUnit, netDirection, type UnitDriverImpact } from './planDirections'
import PlanDirectionBadge from './PlanDirectionBadge.vue'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
  'open-drivers': []
}>()

const toast = useToast()

// View mode: the editable table, the overview (coverage of the highest risks,
// what is left out, what moved), or the board slide's universe at a glance.
const viewMode = ref<'table' | 'overview' | 'glance'>('table')

// Filters (table view)
const search = ref('')
const ratingFilter = ref<string>('ALL')
const coverageFilter = ref<string>('ALL')
const changedOnly = ref(false)
const overriddenOnly = ref(false)

// Factor-column grouping: grouped by default to eliminate horizontal clutter
const expandedGroups = ref<Record<string, boolean>>({})
const collapsedRowGroups = ref<Record<string, boolean>>({})

// Quick-edit Unit Drawer (works from both Table and At-a-Glance views)
const showDrawer = ref(false)
const drawerUnitId = ref<string | null>(null)
const drawerFactors = ref<Record<string, number | null>>({})
const drawerRationale = ref('')
const drawerOverride = ref<string | null>(null)
const drawerOverrideJust = ref('')
const drawerReason = ref('')
const savingDrawer = ref(false)

// History quick-add inside drawer
const histYear = ref<number>(props.assessment.year - 1)
const histOpinion = ref('')
const histEngagement = ref('')
const savingHistory = ref(false)

// Add/Edit unit metadata dialog
const showUnitDialog = ref(false)
const editingUnitId = ref<string | null>(null)
const unitForm = ref({
  id: '',
  business_group: '',
  name: '',
  engagement: '',
  description: '',
  materiality_basis: '',
  in_scope: true,
})
const savingUnit = ref(false)

const factors = computed(() => props.assessment.methodology.factors || [])
const groups = computed(() => props.assessment.methodology.groups || [])
const ratings = computed(() => props.assessment.methodology.ratings || [])

const factorsByGroup = computed(() => {
  const map: Record<string, PlanFactor[]> = {}
  for (const g of groups.value) map[g.id] = []
  for (const f of factors.value) {
    if (!map[f.group]) map[f.group] = []
    map[f.group].push(f)
  }
  return map
})

const anyGroupExpanded = computed(() =>
  groups.value.some(g => Boolean(expandedGroups.value[g.id])),
)

const allGroupsExpanded = computed(() =>
  groups.value.length > 0 && groups.value.every(g => Boolean(expandedGroups.value[g.id])),
)

function isGroupExpanded(groupId: string): boolean {
  return Boolean(expandedGroups.value[groupId])
}

function toggleColumnGroup(groupId: string) {
  expandedGroups.value = {
    ...expandedGroups.value,
    [groupId]: !expandedGroups.value[groupId],
  }
}

function toggleAllColumnGroups() {
  const expand = !allGroupsExpanded.value
  const next: Record<string, boolean> = {}
  for (const g of groups.value) next[g.id] = expand
  expandedGroups.value = next
}

const totalDynamicCols = computed(() => {
  let count = 0
  for (const g of groups.value) {
    const gFactors = factorsByGroup.value[g.id] || []
    count += isGroupExpanded(g.id) ? gFactors.length + 1 : 1
  }
  return count
})

const ratingOptions = computed(() => [
  { label: 'All ratings', value: 'ALL' },
  ...ratings.value.map(r => ({ label: `${r.id} – ${r.label}`, value: r.id })),
])

const coverageOptions = computed(() => [
  { label: 'All coverage', value: 'ALL' },
  { label: `Planned ${props.assessment.year}`, value: 'planned' },
  { label: `Covered ${props.assessment.year - 1}`, value: 'covered_last_year' },
  { label: 'Later years', value: 'subsequent' },
  { label: 'Out of scope', value: 'out_of_scope' },
])

// The summary chips are filters over the table: one click narrows it, a second clears.
const coverageChips = computed(() => {
  const counts = props.assessment.summary.coverage_counts
  return [
    { value: 'planned', label: `Planned ${props.assessment.year}`, count: counts.planned ?? 0 },
    { value: 'covered_last_year', label: `Covered ${props.assessment.year - 1}`, count: counts.covered_last_year ?? 0 },
    { value: 'subsequent', label: 'Later years', count: counts.subsequent ?? 0 },
  ]
})

const overrideTotal = computed(() =>
  Object.values(props.assessment.summary.override_counts || {}).reduce((sum, n) => sum + (n || 0), 0),
)

function toggleRatingChip(id: string) {
  ratingFilter.value = ratingFilter.value === id ? 'ALL' : id
  viewMode.value = 'table'
}

function toggleCoverageChip(value: string) {
  coverageFilter.value = coverageFilter.value === value ? 'ALL' : value
  viewMode.value = 'table'
}

function toggleOverridden() {
  overriddenOnly.value = !overriddenOnly.value
  viewMode.value = 'table'
}

const filteredUnits = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.assessment.units
    .filter(u => {
      if (ratingFilter.value !== 'ALL' && u.final_rating !== ratingFilter.value) return false
      if (coverageFilter.value !== 'ALL' && u.coverage !== coverageFilter.value) return false
      if (changedOnly.value && !(props.assessment.changed_cells[u.id]?.length)) return false
      if (overriddenOnly.value && !u.override) return false
      if (!q) return true
      return (
        u.name.toLowerCase().includes(q)
        || u.business_group.toLowerCase().includes(q)
        || u.engagement.toLowerCase().includes(q)
        || u.id.toLowerCase().includes(q)
      )
    })
    .sort((a, b) =>
      a.business_group.localeCompare(b.business_group) || a.name.localeCompare(b.name),
    )
})

const groupedRows = computed(() => {
  const buckets = new Map<string, PlanComputedUnit[]>()
  for (const u of filteredUnits.value) {
    const bg = u.business_group || 'Unassigned'
    const list = buckets.get(bg) || []
    list.push(u)
    buckets.set(bg, list)
  }
  return [...buckets.entries()].map(([businessGroup, units]) => ({
    businessGroup,
    units,
    ratingCounts: ratings.value.map(r => ({
      id: r.id,
      count: units.filter(u => u.final_rating === r.id).length,
    })).filter(x => x.count > 0),
  }))
})

const drawerUnit = computed<PlanComputedUnit | null>(() =>
  drawerUnitId.value
    ? props.assessment.units.find(u => u.id === drawerUnitId.value) || null
    : null,
)

const drawerHistoryEntries = computed(() => {
  if (!drawerUnit.value) return []
  return props.assessment.history
    .filter(h => h.unit_id === drawerUnit.value!.id)
    .sort((a, b) => b.year - a.year)
})

const ratingPalette = computed(() => ratingTones(ratings.value))

function ratingPillStyle(ratingId: string | null) {
  if (!ratingId) return {}
  const pal = ratingPalette.value[ratingId]
  return pal ? toneStyle(pal) : {}
}

function coverageLabel(cov: string): string {
  if (cov === 'planned') return `Planned ${props.assessment.year}`
  if (cov === 'covered_last_year') return `Covered ${props.assessment.year - 1}`
  if (cov === 'out_of_scope') return 'Out of scope'
  return 'Later years'
}

function isCellChanged(unitId: string, field: string): boolean {
  return (props.assessment.changed_cells[unitId] || []).includes(field)
}

function hasAnyChange(unitId: string): boolean {
  return Boolean(props.assessment.changed_cells[unitId]?.length)
}

function toggleRowGroup(bg: string) {
  collapsedRowGroups.value = {
    ...collapsedRowGroups.value,
    [bg]: !collapsedRowGroups.value[bg],
  }
}

// --- Top-down drivers bearing on each unit ---
// A unit a driver names gets a mark in the Top-down column; the mark opens
// the drivers so the auditor can judge whether its factor scores, and so its
// inherent rating, should move.
const unitImpacts = computed(() => impactsByUnit(props.assessment.drivers))
function impactsFor(unitId: string): UnitDriverImpact[] {
  return unitImpacts.value.get(unitId) ?? []
}
const driversPopover = ref<InstanceType<typeof Popover> | null>(null)
const popoverUnit = ref<PlanComputedUnit | null>(null)
function showDrivers(event: Event, unit: PlanComputedUnit) {
  const target = event.currentTarget as HTMLElement
  // The same unit again closes it; another unit moves it there.
  if (popoverUnit.value?.id === unit.id) {
    driversPopover.value?.hide()
    return
  }
  driversPopover.value?.hide()
  popoverUnit.value = unit
  setTimeout(() => driversPopover.value?.show(event, target), 0)
}
function adjustFromPopover() {
  const unit = popoverUnit.value
  driversPopover.value?.hide()
  if (unit) openUnitDrawer(unit)
}
function openDriversTab() {
  driversPopover.value?.hide()
  emit('open-drivers')
}

// --- Quick-edit Unit Drawer ---
function openUnitDrawer(unit: PlanComputedUnit) {
  drawerUnitId.value = unit.id
  const fCopy: Record<string, number | null> = {}
  for (const f of factors.value) {
    fCopy[f.id] = unit.factors[f.id] ?? null
  }
  drawerFactors.value = fCopy
  drawerRationale.value = unit.rationale || ''
  drawerOverride.value = unit.override
  drawerOverrideJust.value = unit.override_justification || ''
  drawerReason.value = ''
  histYear.value = props.assessment.year - 1
  histOpinion.value = props.assessment.methodology.opinions[0] || ''
  histEngagement.value = unit.engagement
  showDrawer.value = true
}

async function saveDrawerScores() {
  if (!drawerUnit.value || props.assessment.locked) return
  savingDrawer.value = true
  try {
    const updated = await api.patch<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scores`,
      {
        updates: [{
          unit_id: drawerUnit.value.id,
          factors: drawerFactors.value,
          rationale: drawerRationale.value,
          override: drawerOverride.value,
          override_justification: drawerOverrideJust.value,
          reason: drawerReason.value.trim() || undefined,
        }],
      },
    )
    emit('updated', updated)
    toast.add({ severity: 'success', summary: `Saved ${drawerUnit.value.name}`, life: 2200 })
    drawerReason.value = ''
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Save failed', detail: String(error), life: 5000 })
  } finally {
    savingDrawer.value = false
  }
}

async function addHistory() {
  if (!drawerUnit.value) return
  savingHistory.value = true
  try {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/history`,
      {
        unit_id: drawerUnit.value.id,
        year: histYear.value,
        opinion: histOpinion.value,
        engagement: histEngagement.value,
      },
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save history', detail: String(error), life: 5000 })
  } finally {
    savingHistory.value = false
  }
}

async function removeHistory(entryId: string) {
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/history/${entryId}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not delete history', detail: String(error), life: 5000 })
  }
}

// --- Inline cell editing (when a group is expanded) ---
async function onScoreInput(unit: PlanComputedUnit, factorId: string, event: Event) {
  if (props.assessment.locked) return
  const input = event.target as HTMLInputElement
  const raw = input.value.trim()
  const nextVal = raw === '' ? null : Number(raw)
  if (raw !== '' && Number.isNaN(nextVal)) {
    input.value = unit.factors[factorId] != null ? String(unit.factors[factorId]) : ''
    return
  }
  const prevVal = unit.factors[factorId] ?? null
  if (prevVal === nextVal) return
  try {
    const updated = await api.patch<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scores`,
      {
        updates: [{ unit_id: unit.id, factors: { [factorId]: nextVal } }],
      },
    )
    emit('updated', updated)
  } catch (error) {
    input.value = prevVal != null ? String(prevVal) : ''
    toast.add({ severity: 'error', summary: 'Invalid score', detail: String(error), life: 5000 })
  }
}

// --- Add / Edit / Delete unit metadata ---
function openAddUnit() {
  editingUnitId.value = null
  unitForm.value = {
    id: '',
    business_group: '',
    name: '',
    engagement: '',
    description: '',
    materiality_basis: '',
    in_scope: true,
  }
  showUnitDialog.value = true
}

function openEditUnit(unit: PlanComputedUnit) {
  editingUnitId.value = unit.id
  unitForm.value = {
    id: unit.id,
    business_group: unit.business_group,
    name: unit.name,
    engagement: unit.engagement,
    description: unit.description,
    materiality_basis: unit.materiality_basis,
    in_scope: unit.in_scope,
  }
  showUnitDialog.value = true
}

async function saveUnit() {
  savingUnit.value = true
  try {
    const year = props.assessment.year
    const updated = editingUnitId.value
      ? await api.patch<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/units/${editingUnitId.value}`,
          unitForm.value,
        )
      : await api.post<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/units`,
          unitForm.value,
        )
    showUnitDialog.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Unit save failed', detail: String(error), life: 5000 })
  } finally {
    savingUnit.value = false
  }
}

async function deleteUnit(unit: PlanComputedUnit) {
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/units/${unit.id}`,
    )
    if (drawerUnitId.value === unit.id) {
      showDrawer.value = false
      drawerUnitId.value = null
    }
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Delete failed', detail: String(error), life: 5000 })
  }
}
</script>

<template>
  <div class="grid-panel">
    <!-- Top bar: KPI summary + Table / At-a-Glance switcher -->
    <div class="grid-top-bar">
      <div class="kpi-strip">
        <span class="kpi-total">
          <strong class="mono">{{ assessment.summary.in_scope_units }}</strong> units in scope
        </span>
        <div class="kpi-group" role="group" aria-label="Filter by rating">
          <button
            v-for="r in ratings"
            :key="r.id"
            type="button"
            class="kpi-pill kpi-pill--rating"
            :class="{ 'kpi-pill--on': ratingFilter === r.id }"
            :style="ratingPillStyle(r.id)"
            :aria-pressed="ratingFilter === r.id"
            @click="toggleRatingChip(r.id)"
          >
            <span>{{ r.label }}</span>
            <strong>{{ assessment.summary.rating_counts[r.id] ?? 0 }}</strong>
          </button>
        </div>
        <button
          v-if="overrideTotal"
          type="button"
          class="kpi-pill"
          :class="{ 'kpi-pill--on': overriddenOnly }"
          :aria-pressed="overriddenOnly"
          title="Units whose rating was overridden by hand"
          @click="toggleOverridden"
        >
          <i class="aw-icon aw-icon-pencil" aria-hidden="true" />
          <strong>{{ overrideTotal }}</strong>
          <span>overridden</span>
        </button>
        <div class="kpi-group" role="group" aria-label="Filter by coverage">
          <button
            v-for="c in coverageChips"
            :key="c.value"
            type="button"
            class="kpi-pill"
            :class="{ 'kpi-pill--on': coverageFilter === c.value }"
            :aria-pressed="coverageFilter === c.value"
            @click="toggleCoverageChip(c.value)"
          >
            <span class="kpi-dot" :class="`kpi-dot--${c.value}`" aria-hidden="true" />
            <span>{{ c.label }}</span>
            <strong>{{ c.count }}</strong>
          </button>
        </div>
      </div>

      <div class="grid-top-actions">
        <div class="view-switch" role="tablist" aria-label="Assessment view">
          <button
            type="button"
            role="tab"
            :aria-selected="viewMode === 'table'"
            class="view-switch__btn"
            :class="{ 'view-switch__btn--active': viewMode === 'table' }"
            @click="viewMode = 'table'"
          >
            <i class="aw-icon aw-icon-table-2" />
            <span>Table</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="viewMode === 'overview'"
            class="view-switch__btn"
            :class="{ 'view-switch__btn--active': viewMode === 'overview' }"
            @click="viewMode = 'overview'"
          >
            <i class="aw-icon aw-icon-layout-dashboard" />
            <span>Overview</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="viewMode === 'glance'"
            class="view-switch__btn"
            :class="{ 'view-switch__btn--active': viewMode === 'glance' }"
            @click="viewMode = 'glance'"
          >
            <i class="aw-icon aw-icon-layout-grid" />
            <span>At a glance</span>
          </button>
        </div>

        <Button
          label="Add unit"
          icon="aw-icon aw-icon-plus"
          size="small"
          outlined
          severity="secondary"
          :disabled="assessment.locked"
          @click="openAddUnit"
        />
      </div>
    </div>

    <PlanOverview
      v-if="viewMode === 'overview'"
      :assessment="assessment"
      @select-unit="openUnitDrawer"
    />

    <!-- Executive BOD-style Universe at a Glance -->
    <PlanUniverseGlance
      v-else-if="viewMode === 'glance'"
      :assessment="assessment"
      @select-unit="openUnitDrawer"
    />

    <!-- Editable Assessment Table (with collapsible grouped factor columns) -->
    <template v-else>
      <div class="grid-controls">
        <InputText v-model="search" placeholder="Filter units, group, engagement…" size="small" class="search-box" />
        <Select v-model="ratingFilter" :options="ratingOptions" option-label="label" option-value="value" size="small" />
        <Select v-model="coverageFilter" :options="coverageOptions" option-label="label" option-value="value" size="small" />
        <label class="check-row">
          <Checkbox v-model="changedOnly" binary />
          <span>Changed only</span>
        </label>
        <label class="check-row">
          <Checkbox v-model="overriddenOnly" binary />
          <span>Overridden only</span>
        </label>
        <div class="spacer" />
        <Button
          :label="allGroupsExpanded ? 'Group columns' : 'Expand all factors'"
          :icon="allGroupsExpanded ? 'aw-icon aw-icon-minimize-2' : 'aw-icon aw-icon-columns-3'"
          size="small"
          severity="secondary"
          outlined
          @click="toggleAllColumnGroups"
        />
      </div>

      <div class="grid-scroll">
        <table class="risk-grid">
          <thead>
            <!-- Tier 1: Group super-header when any factor group is expanded -->
            <tr v-if="anyGroupExpanded" class="super-header">
              <th class="sticky-col" />
              <th />
              <template v-for="g in groups" :key="`super-${g.id}`">
                <th
                  v-if="isGroupExpanded(g.id)"
                  :colspan="(factorsByGroup[g.id]?.length || 0) + 1"
                  class="group-band-hdr"
                >
                  <button type="button" class="hdr-group-btn" @click="toggleColumnGroup(g.id)">
                    <span>{{ g.name }} ({{ g.id }})</span>
                    <i class="aw-icon aw-icon-chevron-left" />
                  </button>
                </th>
                <th v-else class="group-band-hdr group-band-hdr--collapsed" />
              </template>
              <th :colspan="(assessment.methodology.score_formula ? 1 : 0) + 6" />
            </tr>

            <!-- Tier 2: Column headers -->
            <tr>
              <th class="sticky-col">Unit / Engagement</th>
              <th class="computed-hdr topdown-hdr" title="Top-down drivers bearing on the unit">Top-down</th>
              <template v-for="g in groups" :key="`hdr-${g.id}`">
                <template v-if="isGroupExpanded(g.id)">
                  <th
                    v-for="f in factorsByGroup[g.id] || []"
                    :key="f.id"
                    class="factor-hdr"
                    :title="`${f.name} (${f.scale_min}–${f.scale_max})${f.guidance ? '\n' + f.guidance : ''}`"
                  >
                    {{ f.name }}
                  </th>
                  <th class="computed-hdr group-total-hdr" :title="`${g.name} total`">
                    {{ g.id }}
                  </th>
                </template>
                <th v-else class="computed-hdr group-collapsed-hdr">
                  <button
                    type="button"
                    class="hdr-group-btn"
                    :title="`Expand ${g.name} (${(factorsByGroup[g.id] || []).length} factors)`"
                    @click="toggleColumnGroup(g.id)"
                  >
                    <span>{{ g.id }}</span>
                    <small class="hdr-count">{{ (factorsByGroup[g.id] || []).length }}</small>
                    <i class="aw-icon aw-icon-chevron-right" />
                  </button>
                </th>
              </template>
              <th v-if="assessment.methodology.score_formula" class="computed-hdr">Score</th>
              <th class="computed-hdr">Final</th>
              <th class="computed-hdr">Override</th>
              <th class="computed-hdr">Last audit</th>
              <th class="computed-hdr">Coverage</th>
              <th />
            </tr>
          </thead>

          <tbody>
            <tr v-if="!filteredUnits.length">
              <td
                :colspan="totalDynamicCols + (assessment.methodology.score_formula ? 1 : 0) + 7"
                class="empty-row"
              >
                No units match. Click <strong>Add unit</strong> or import an Excel workbook.
              </td>
            </tr>

            <template v-for="bucket in groupedRows" :key="bucket.businessGroup">
              <!-- Collapsible Business Group Divider Row -->
              <tr class="group-divider-row" @click="toggleRowGroup(bucket.businessGroup)">
                <td :colspan="totalDynamicCols + (assessment.methodology.score_formula ? 1 : 0) + 7">
                  <div class="group-divider">
                    <i
                      class="aw-icon"
                      :class="collapsedRowGroups[bucket.businessGroup] ? 'aw-icon-chevron-right' : 'aw-icon-chevron-down'"
                    />
                    <strong>{{ bucket.businessGroup }}</strong>
                    <span class="group-divider__count">{{ bucket.units.length }} unit{{ bucket.units.length === 1 ? '' : 's' }}</span>
                    <span class="group-divider__pills">
                      <span
                        v-for="rc in bucket.ratingCounts"
                        :key="rc.id"
                        class="mini-rating"
                        :style="ratingPillStyle(rc.id)"
                      >
                        {{ rc.id }}: {{ rc.count }}
                      </span>
                    </span>
                  </div>
                </td>
              </tr>

              <template v-if="!collapsedRowGroups[bucket.businessGroup]">
                <tr
                  v-for="unit in bucket.units"
                  :key="unit.id"
                  :class="{ 'row--out': !unit.in_scope }"
                >
                  <td class="sticky-col unit-cell">
                    <button
                      type="button"
                      class="unit-link"
                      :title="unit.rationale || unit.description || 'Click to view and edit factor scores'"
                      @click="openUnitDrawer(unit)"
                    >
                      <span class="unit-name">
                        {{ unit.name }}
                        <span v-if="hasAnyChange(unit.id)" class="changed-dot" title="Changed since last year" />
                      </span>
                      <span v-if="unit.engagement && unit.engagement !== unit.name" class="unit-meta">
                        {{ unit.engagement }}
                      </span>
                    </button>
                  </td>

                  <td class="center-cell topdown-cell">
                    <button
                      v-if="impactsFor(unit.id).length"
                      type="button"
                      class="topdown-btn"
                      :aria-label="`${impactsFor(unit.id).length} top-down driver${impactsFor(unit.id).length === 1 ? ' bears' : 's bear'} on ${unit.name}`"
                      @click="showDrivers($event, unit)"
                    >
                      <PlanDirectionBadge :meta="netDirection(impactsFor(unit.id))" compact />
                      <small v-if="impactsFor(unit.id).length > 1" class="topdown-count">{{ impactsFor(unit.id).length }}</small>
                    </button>
                  </td>

                  <template v-for="g in groups" :key="`cell-${unit.id}-${g.id}`">
                    <template v-if="isGroupExpanded(g.id)">
                      <td
                        v-for="f in factorsByGroup[g.id] || []"
                        :key="f.id"
                        class="factor-cell"
                        :class="{ 'cell--changed': isCellChanged(unit.id, `factor.${f.id}`) }"
                      >
                        <input
                          type="number"
                          class="score-input"
                          :min="f.scale_min"
                          :max="f.scale_max"
                          :value="unit.factors[f.id] ?? ''"
                          :disabled="assessment.locked"
                          @change="onScoreInput(unit, f.id, $event)"
                        />
                      </td>
                      <td class="num-cell group-total-cell">
                        {{ unit.group_totals[g.id] ?? '—' }}
                      </td>
                    </template>
                    <td v-else class="num-cell group-collapsed-cell">
                      <button
                        type="button"
                        class="inline-num-btn"
                        :title="`Click to edit ${g.name} scores for ${unit.name}`"
                        @click="openUnitDrawer(unit)"
                      >
                        {{ unit.group_totals[g.id] ?? '—' }}
                      </button>
                    </td>
                  </template>

                  <td v-if="assessment.methodology.score_formula" class="num-cell strong-cell">
                    {{ unit.score ?? '—' }}
                  </td>

                  <td class="center-cell">
                    <span
                      v-if="unit.final_rating"
                      class="rating-pill"
                      :style="ratingPillStyle(unit.final_rating)"
                      :title="unit.override ? `Computed ${unit.computed_rating}, overridden to ${unit.override}` : `Computed ${unit.computed_rating}`"
                    >
                      {{ unit.final_rating }}
                    </span>
                    <span v-else class="muted">—</span>
                  </td>

                  <td class="center-cell">
                    <button
                      type="button"
                      class="inline-btn"
                      :title="unit.override_justification || 'Edit override / rationale'"
                      @click="openUnitDrawer(unit)"
                    >
                      {{ unit.override || '—' }}
                    </button>
                  </td>

                  <td class="center-cell">
                    <button type="button" class="inline-btn mono" @click="openUnitDrawer(unit)">
                      {{ unit.last_audit_year ?? 'Never' }}
                      <small v-if="unit.years_since != null" class="muted">({{ unit.years_since }}y)</small>
                    </button>
                  </td>

                  <td class="center-cell">
                    <span class="cov-badge" :class="`cov-badge--${unit.coverage}`">
                      {{ coverageLabel(unit.coverage) }}
                    </span>
                  </td>

                  <td class="actions-cell">
                    <Button
                      icon="aw-icon aw-icon-sliders-horizontal"
                      size="small"
                      text
                      severity="secondary"
                      title="Edit scores, rationale & history"
                      @click="openUnitDrawer(unit)"
                    />
                    <Button
                      icon="aw-icon aw-icon-pencil"
                      size="small"
                      text
                      severity="secondary"
                      title="Edit unit metadata"
                      :disabled="assessment.locked"
                      @click="openEditUnit(unit)"
                    />
                  </td>
                </tr>
              </template>
            </template>
          </tbody>
        </table>
      </div>
    </template>

    <!-- Top-down drivers bearing on one unit -->
    <Popover ref="driversPopover" @hide="popoverUnit = null">
      <div v-if="popoverUnit" class="drivers-pop">
        <div class="drivers-pop__head">
          <strong>{{ popoverUnit.name }}</strong>
          <span v-if="popoverUnit.final_rating" class="rating-pill" :style="ratingPillStyle(popoverUnit.final_rating)">
            {{ popoverUnit.final_rating }}
          </span>
        </div>
        <ul class="drivers-pop__list">
          <li v-for="imp in impactsFor(popoverUnit.id)" :key="imp.driverId" class="drivers-pop__item">
            <div class="drivers-pop__area">
              <PlanDirectionBadge :direction="imp.direction" />
              <strong>{{ imp.area }}</strong>
            </div>
            <p v-if="imp.impact" class="drivers-pop__impact">{{ imp.impact }}</p>
            <p v-if="imp.riskFactors" class="drivers-pop__factors">{{ imp.riskFactors }}</p>
          </li>
        </ul>
        <div class="drivers-pop__actions">
          <Button label="View drivers" severity="secondary" text size="small" @click="openDriversTab" />
          <Button
            label="Adjust scores"
            icon="aw-icon aw-icon-sliders-horizontal"
            severity="secondary"
            outlined
            size="small"
            @click="adjustFromPopover"
          />
        </div>
      </div>
    </Popover>

    <!-- Quick-edit Unit Score & History Drawer -->
    <Drawer
      v-model:visible="showDrawer"
      position="right"
      :header="drawerUnit ? drawerUnit.name : 'Unit details'"
      :style="{ width: '32rem', maxWidth: '95vw' }"
    >
      <div v-if="drawerUnit" class="unit-drawer">
        <!-- Unit summary strip -->
        <div class="drawer-meta">
          <div class="drawer-meta__row">
            <span class="muted">{{ drawerUnit.business_group || 'Unassigned' }}</span>
            <span v-if="drawerUnit.engagement" class="muted">· {{ drawerUnit.engagement }}</span>
            <span class="spacer" />
            <Button
              label="Edit unit"
              icon="aw-icon aw-icon-pencil"
              size="small"
              text
              severity="secondary"
              :disabled="assessment.locked"
              @click="openEditUnit(drawerUnit)"
            />
          </div>
          <p v-if="drawerUnit.description" class="drawer-desc">{{ drawerUnit.description }}</p>
          <p v-if="drawerUnit.materiality_basis" class="drawer-basis">
            <strong>Materiality basis:</strong> {{ drawerUnit.materiality_basis }}
          </p>
          <div class="drawer-badges">
            <span
              v-if="drawerUnit.final_rating"
              class="rating-pill"
              :style="ratingPillStyle(drawerUnit.final_rating)"
            >
              Final: {{ drawerUnit.final_rating }}
            </span>
            <Tag v-if="drawerUnit.score != null" :value="`Score: ${drawerUnit.score}`" severity="secondary" />
            <span class="cov-badge" :class="`cov-badge--${drawerUnit.coverage}`">
              {{ coverageLabel(drawerUnit.coverage) }}
            </span>
          </div>
        </div>

        <!-- Top-down drivers, beside the scores they may move -->
        <div v-if="impactsFor(drawerUnit.id).length" class="drawer-section">
          <h4>Top-down drivers</h4>
          <ul class="drivers-pop__list">
            <li v-for="imp in impactsFor(drawerUnit.id)" :key="imp.driverId" class="drivers-pop__item">
              <div class="drivers-pop__area">
                <PlanDirectionBadge :direction="imp.direction" />
                <strong>{{ imp.area }}</strong>
              </div>
              <p v-if="imp.impact" class="drivers-pop__impact">{{ imp.impact }}</p>
            </li>
          </ul>
        </div>

        <!-- Factor scores by group (with methodology guidance) -->
        <div class="drawer-section">
          <h4>Factor scores</h4>
          <div v-for="g in groups" :key="g.id" class="drawer-group">
            <div class="drawer-group__head">
              <strong>{{ g.name }} ({{ g.id }})</strong>
              <span class="mono">Total: {{ drawerUnit.group_totals[g.id] ?? '—' }}</span>
            </div>
            <div v-for="f in factorsByGroup[g.id] || []" :key="f.id" class="drawer-factor">
              <div class="drawer-factor__info">
                <label :for="`df-${f.id}`">{{ f.name }}</label>
                <small class="muted">Scale {{ f.scale_min }}–{{ f.scale_max }}{{ f.guidance ? ` · ${f.guidance}` : '' }}</small>
              </div>
              <InputNumber
                :input-id="`df-${f.id}`"
                v-model="drawerFactors[f.id]"
                :min="f.scale_min"
                :max="f.scale_max"
                :step="1"
                :disabled="assessment.locked"
                class="drawer-num"
              />
            </div>
          </div>
        </div>

        <!-- Rationale & Override -->
        <div class="drawer-section">
          <h4>Rationale &amp; override</h4>
          <label class="field-label">
            <span>Scoring rationale</span>
            <Textarea
              v-model="drawerRationale"
              rows="3"
              :disabled="assessment.locked"
              placeholder="Why does this unit score as it does?"
            />
          </label>
          <div v-if="assessment.methodology.override.allowed" class="override-grid">
            <label class="field-label">
              <span>Rating override</span>
              <Select
                v-model="drawerOverride"
                :options="[{ label: 'None (use computed)', value: null }, ...ratings.map(r => ({ label: `${r.id} – ${r.label}`, value: r.id }))]"
                option-label="label"
                option-value="value"
                :disabled="assessment.locked"
              />
            </label>
            <label v-if="drawerOverride" class="field-label">
              <span>Override justification</span>
              <InputText v-model="drawerOverrideJust" :disabled="assessment.locked" placeholder="Required reason" />
            </label>
          </div>
          <label v-if="!assessment.locked" class="field-label">
            <span>Change note (optional, logged to change log)</span>
            <InputText v-model="drawerReason" placeholder="e.g. Updated after Q4 branch expansion" />
          </label>
          <div v-if="!assessment.locked" class="drawer-save-row">
            <Button
              label="Save scores"
              icon="aw-icon aw-icon-check"
              size="small"
              :loading="savingDrawer"
              @click="saveDrawerScores"
            />
          </div>
        </div>

        <!-- Audit history -->
        <div class="drawer-section">
          <h4>Audit history</h4>
          <table v-if="drawerHistoryEntries.length" class="mini-table">
            <thead>
              <tr>
                <th>Year</th>
                <th>Opinion</th>
                <th>Engagement</th>
                <th />
              </tr>
            </thead>
            <tbody>
              <tr v-for="h in drawerHistoryEntries" :key="h.id">
                <td class="mono">{{ h.year }}</td>
                <td>{{ h.opinion }}</td>
                <td>{{ h.engagement || '—' }}</td>
                <td>
                  <Button
                    icon="aw-icon aw-icon-trash-2"
                    size="small"
                    text
                    severity="danger"
                    :disabled="assessment.locked"
                    @click="removeHistory(h.id)"
                  />
                </td>
              </tr>
            </tbody>
          </table>
          <p v-else class="muted-sm">No prior audits recorded.</p>

          <div v-if="!assessment.locked" class="hist-add-row">
            <InputNumber v-model="histYear" :use-grouping="false" :min="1990" :max="2200" placeholder="Year" class="hist-year" />
            <Select
              v-if="assessment.methodology.opinions.length"
              v-model="histOpinion"
              :options="assessment.methodology.opinions"
              placeholder="Opinion"
              class="hist-op"
            />
            <InputText v-else v-model="histOpinion" placeholder="Opinion" class="hist-op" />
            <Button
              label="Add"
              icon="aw-icon aw-icon-plus"
              size="small"
              severity="secondary"
              outlined
              :loading="savingHistory"
              @click="addHistory"
            />
          </div>
        </div>

        <div v-if="!assessment.locked" class="drawer-danger">
          <Button
            label="Remove unit from year"
            icon="aw-icon aw-icon-trash-2"
            size="small"
            text
            severity="danger"
            @click="deleteUnit(drawerUnit)"
          />
        </div>
      </div>
    </Drawer>

    <!-- Add/Edit Unit Metadata Dialog -->
    <Dialog
      v-model:visible="showUnitDialog"
      :header="editingUnitId ? 'Edit unit' : 'Add auditable unit'"
      modal
      :style="{ width: '30rem' }"
    >
      <div class="dialog-form">
        <label v-if="!editingUnitId" class="field-label">
          <span>Unit ID (optional — auto-generated if blank)</span>
          <InputText v-model="unitForm.id" placeholder="e.g. reg_reporting" />
        </label>
        <label class="field-label">
          <span>Unit name</span>
          <InputText v-model="unitForm.name" placeholder="e.g. Regulatory Reporting" autofocus />
        </label>
        <label class="field-label">
          <span>Business group</span>
          <InputText v-model="unitForm.business_group" placeholder="e.g. Finance Group" />
        </label>
        <label class="field-label">
          <span>Engagement (units sharing a name are clubbed into one audit when due)</span>
          <InputText v-model="unitForm.engagement" placeholder="e.g. Finance Audit" />
        </label>
        <label class="field-label">
          <span>Description</span>
          <Textarea v-model="unitForm.description" rows="2" />
        </label>
        <label class="field-label">
          <span>Materiality basis</span>
          <InputText v-model="unitForm.materiality_basis" placeholder="e.g. Staff count, portfolio size" />
        </label>
        <label class="check-row">
          <Checkbox v-model="unitForm.in_scope" binary />
          <span>In scope</span>
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showUnitDialog = false" />
        <Button label="Save" icon="aw-icon aw-icon-check" :loading="savingUnit" @click="saveUnit" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.grid-panel {
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
}

.grid-top-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
}

.kpi-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.9rem;
}

.kpi-total {
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-sm);
}

.kpi-total strong {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-base);
}

.kpi-group {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}

.kpi-pill {
  background: var(--aw-panel);
  border: 1px solid var(--aw-border);
  border-radius: 999px;
  padding: 0.2rem 0.65rem;
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}

.kpi-pill:hover {
  border-color: var(--aw-border-strong);
}

.kpi-pill--on {
  box-shadow: 0 0 0 2px var(--aw-teal-line);
  border-color: var(--aw-teal);
}

.kpi-pill--rating span {
  color: inherit;
}

.kpi-pill strong {
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
  color: inherit;
}

.kpi-pill .aw-icon {
  font-size: 0.85em;
  color: var(--aw-muted);
}

.kpi-dot {
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 2px;
}

.kpi-dot--planned { background: var(--aw-info); }
.kpi-dot--covered_last_year { background: var(--aw-ok); }
.kpi-dot--subsequent { background: var(--aw-border-strong); }

.grid-top-actions {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}

.view-switch {
  display: inline-flex;
  background: var(--aw-raised);
  border: 1px solid var(--aw-border);
  border-radius: 6px;
  padding: 2px;
}

.view-switch__btn {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  border: none;
  background: transparent;
  color: var(--aw-muted);
  font: inherit;
  font-size: 0.78rem;
  font-weight: 500;
  padding: 0.3rem 0.65rem;
  border-radius: 4px;
  cursor: pointer;
}

.view-switch__btn--active {
  background: var(--aw-panel);
  color: var(--aw-ink-strong);
  box-shadow: var(--aw-shadow-sm);
}

.grid-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}

.search-box {
  min-width: 15rem;
}

.check-row {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.82rem;
  color: var(--aw-ink);
  cursor: pointer;
}

.spacer {
  flex: 1;
}

.grid-scroll {
  overflow-x: auto;
  border: 1px solid var(--aw-border);
  border-radius: 8px;
  background: var(--aw-panel);
}

.risk-grid {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.82rem;
}

.risk-grid th,
.risk-grid td {
  padding: 0.42rem 0.55rem;
  border-bottom: 1px solid var(--aw-border);
  white-space: nowrap;
}

.risk-grid thead th {
  background: var(--aw-raised);
  font-size: 0.73rem;
  font-weight: 600;
  color: var(--aw-muted);
  text-align: left;
  position: sticky;
  top: 0;
  z-index: 2;
}

.super-header th {
  border-bottom: 1px solid var(--aw-border);
  padding: 0.25rem 0.5rem;
}

.group-band-hdr {
  background: var(--aw-raised) !important;
  text-align: center !important;
  border-left: 1px solid var(--aw-border);
  border-right: 1px solid var(--aw-border);
}

.group-band-hdr--collapsed {
  background: var(--aw-raised) !important;
  border-left: none;
  border-right: none;
}

.hdr-group-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  border: 1px solid var(--aw-border);
  background: var(--aw-panel);
  color: var(--aw-ink-strong);
  font: inherit;
  font-size: 0.73rem;
  font-weight: 600;
  padding: 0.16rem 0.45rem;
  border-radius: 4px;
  cursor: pointer;
}

.hdr-group-btn:hover {
  border-color: var(--aw-teal-600);
}

.hdr-count {
  font-family: var(--aw-font-mono);
  font-size: 0.68rem;
  color: var(--aw-muted);
}

.factor-hdr {
  text-align: center !important;
  font-weight: 500 !important;
  max-width: 7rem;
  overflow: hidden;
  text-overflow: ellipsis;
}

.computed-hdr {
  text-align: center !important;
}

.sticky-col {
  position: sticky;
  left: 0;
  background: var(--aw-panel);
  z-index: 1;
  min-width: 15rem;
  max-width: 22rem;
  white-space: normal !important;
}

thead .sticky-col {
  z-index: 3;
  background: var(--aw-raised);
}

.group-divider-row {
  cursor: pointer;
}

.group-divider-row td {
  background: var(--aw-raised);
  padding: 0.34rem 0.65rem;
  border-bottom: 1px solid var(--aw-border);
}

.group-divider {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.78rem;
  color: var(--aw-ink-strong);
}

.group-divider__count {
  color: var(--aw-muted);
  font-size: 0.73rem;
}

.group-divider__pills {
  display: inline-flex;
  gap: 0.3rem;
  margin-left: 0.35rem;
}

.mini-rating {
  font-size: 0.68rem;
  font-weight: 600;
  padding: 0.05rem 0.38rem;
  border-radius: 999px;
  border: 1px solid transparent;
  font-family: var(--aw-font-mono);
}

.unit-cell {
  padding-top: 0.36rem;
  padding-bottom: 0.36rem;
}

.unit-link {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  border: none;
  background: transparent;
  padding: 0;
  text-align: left;
  font: inherit;
  cursor: pointer;
  width: 100%;
}

.unit-link:hover .unit-name {
  color: var(--aw-teal);
}

.unit-name {
  font-weight: 500;
  color: var(--aw-ink-strong);
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}

.changed-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--aw-warn);
  display: inline-block;
}

.unit-meta {
  font-size: 0.72rem;
  color: var(--aw-muted);
}

.factor-cell {
  text-align: center;
  padding: 0.25rem 0.35rem !important;
}

.cell--changed {
  background: var(--aw-warn-soft);
}

.score-input {
  width: 3.1rem;
  padding: 0.2rem 0.3rem;
  border: 1px solid var(--aw-border);
  border-radius: 4px;
  text-align: center;
  font-family: var(--aw-font-mono);
  font-size: 0.8rem;
  background: var(--aw-panel);
  color: var(--aw-ink);
}

.score-input:focus {
  outline: 2px solid var(--aw-teal-600);
  border-color: transparent;
}

.num-cell {
  text-align: center;
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
}

.group-total-cell {
  font-weight: 600;
  background: var(--aw-panel-wash);
  border-right: 1px solid var(--aw-border);
}

.strong-cell {
  font-weight: 700;
  color: var(--aw-ink-strong);
}

.center-cell {
  text-align: center;
}

.inline-num-btn,
.inline-btn {
  border: none;
  background: transparent;
  font: inherit;
  color: var(--aw-ink);
  cursor: pointer;
  padding: 0.14rem 0.35rem;
  border-radius: 4px;
}

.inline-num-btn:hover,
.inline-btn:hover {
  background: var(--aw-raised);
}

.mono {
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
}

.rating-pill {
  display: inline-block;
  font-size: 0.74rem;
  font-weight: 700;
  padding: 0.14rem 0.5rem;
  border-radius: 999px;
  border: 1px solid transparent;
  min-width: 1.75rem;
  text-align: center;
}

.cov-badge {
  display: inline-block;
  font-size: 0.72rem;
  font-weight: 500;
  padding: 0.14rem 0.5rem;
  border-radius: 999px;
}

.cov-badge--planned {
  background: var(--aw-info-soft);
  color: var(--aw-info);
}

.cov-badge--covered_last_year {
  background: var(--aw-ok-soft);
  color: var(--aw-ok);
}

.cov-badge--subsequent {
  background: var(--aw-raised);
  color: var(--aw-ink-soft);
}

.cov-badge--out_of_scope {
  background: transparent;
  color: var(--aw-muted);
  border: 1px dashed var(--aw-border-strong);
}

.row--out {
  opacity: 0.55;
}

.actions-cell {
  text-align: right;
}

.empty-row {
  text-align: center;
  padding: 2rem 1rem !important;
  color: var(--aw-muted);
}

.muted {
  color: var(--aw-muted);
}

.muted-sm {
  color: var(--aw-muted);
  font-size: 0.8rem;
  margin: 0.2rem 0;
}

/* Unit quick-edit drawer */
.unit-drawer {
  display: flex;
  flex-direction: column;
  gap: 1.1rem;
}

.drawer-meta {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  padding-bottom: 0.8rem;
  border-bottom: 1px solid var(--aw-border);
}

.drawer-meta__row {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.82rem;
}

.drawer-desc,
.drawer-basis {
  margin: 0;
  font-size: 0.82rem;
  line-height: 1.4;
  color: var(--aw-ink);
}

.drawer-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  margin-top: 0.2rem;
}

.topdown-cell {
  width: 1%;
}

.topdown-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.2rem;
  border: none;
  background: transparent;
  padding: 0.1rem 0.2rem;
  border-radius: 4px;
  cursor: pointer;
  font: inherit;
  color: var(--aw-ink-soft);
}

.topdown-btn:hover,
.topdown-btn:focus-visible {
  background: var(--aw-raised);
}

.topdown-count {
  font-variant-numeric: tabular-nums;
}

.drivers-pop {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  width: min(24rem, 80vw);
  max-height: 60vh;
  overflow-y: auto;
}

.drivers-pop__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}

.drivers-pop__list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}

.drivers-pop__item {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  padding-bottom: 0.5rem;
  border-bottom: 1px solid var(--aw-border);
}

.drivers-pop__item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.drivers-pop__area {
  display: flex;
  align-items: flex-start;
  gap: 0.4rem;
  font-size: var(--aw-text-sm);
}

.drivers-pop__impact,
.drivers-pop__factors {
  margin: 0;
  font-size: var(--aw-text-sm);
  line-height: 1.4;
}

.drivers-pop__factors {
  color: var(--aw-ink-soft);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.drivers-pop__actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.4rem;
}

.drawer-section {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
}

.drawer-section h4 {
  margin: 0;
  font-size: 0.84rem;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--aw-muted);
}

.drawer-group {
  border: 1px solid var(--aw-border);
  border-radius: 6px;
  padding: 0.6rem 0.7rem;
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}

.drawer-group__head {
  display: flex;
  justify-content: space-between;
  font-size: 0.82rem;
  padding-bottom: 0.35rem;
  border-bottom: 1px solid var(--aw-border);
}

.drawer-factor {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
}

.drawer-factor__info {
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
  font-size: 0.82rem;
}

.drawer-factor__info small {
  font-size: 0.73rem;
  line-height: 1.3;
}

.drawer-num {
  width: 5.2rem;
  flex: none;
}

.drawer-num :deep(input) {
  width: 100%;
  text-align: center;
}

.override-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 0.6rem;
}

.drawer-save-row {
  display: flex;
  justify-content: flex-end;
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.mini-table th,
.mini-table td {
  padding: 0.3rem 0.4rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
}

.hist-add-row {
  display: flex;
  gap: 0.4rem;
  align-items: center;
}

.hist-year {
  width: 5.5rem;
}

.hist-year :deep(input) {
  width: 100%;
}

.hist-op {
  flex: 1;
}

.drawer-danger {
  padding-top: 0.6rem;
  border-top: 1px solid var(--aw-border);
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.82rem;
}
</style>
