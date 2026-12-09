<script setup lang="ts">
import { computed, ref } from 'vue'
import Checkbox from 'primevue/checkbox'
import InputText from 'primevue/inputtext'

import type { PlanAssessment, PlanComputedUnit } from '../../planTypes'
import { ratingTones, toneStyle } from './planTones'

const props = defineProps<{
  assessment: PlanAssessment
}>()

const emit = defineEmits<{
  'select-unit': [unit: PlanComputedUnit]
}>()

const search = ref('')
const activeCoverage = ref<string | null>(null)
const includeOutOfScope = ref(false)

const ratingOrder = computed(() => {
  const map: Record<string, number> = {}
  props.assessment.methodology.ratings.forEach((r, idx) => {
    map[r.id] = idx
  })
  return map
})

// The board slide's rating tints, from the app's risk ladder so they hold in
// both themes and follow a methodology's own rating ids.
const ratingPalette = computed(() => ratingTones(props.assessment.methodology.ratings))

const COVERAGE_ORDER: Record<string, number> = {
  planned: 0,
  covered_last_year: 1,
  subsequent: 2,
  out_of_scope: 3,
}

const legendItems = computed(() => [
  {
    key: 'planned',
    label: `Planned for ${props.assessment.year}`,
    count: props.assessment.summary.coverage_counts.planned ?? 0,
    swatchClass: 'cov--planned',
  },
  {
    key: 'covered_last_year',
    label: `Covered in ${props.assessment.year - 1}`,
    count: props.assessment.summary.coverage_counts.covered_last_year ?? 0,
    swatchClass: 'cov--last-year',
  },
  {
    key: 'subsequent',
    label: 'Planned for subsequent years',
    count: props.assessment.summary.coverage_counts.subsequent ?? 0,
    swatchClass: 'cov--subsequent',
  },
])

const groupedUnits = computed(() => {
  const q = search.value.trim().toLowerCase()
  const groups = new Map<string, PlanComputedUnit[]>()

  for (const unit of props.assessment.units) {
    if (!includeOutOfScope.value && !unit.in_scope) continue
    if (q) {
      const hay = `${unit.name} ${unit.business_group} ${unit.engagement}`.toLowerCase()
      if (!hay.includes(q)) continue
    }
    const bg = unit.business_group || 'Unassigned'
    const list = groups.get(bg) || []
    list.push(unit)
    groups.set(bg, list)
  }

  const orderMap = ratingOrder.value
  return [...groups.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([businessGroup, units]) => ({
      businessGroup,
      units: units.sort((a, b) => {
        const ra = a.final_rating != null ? (orderMap[a.final_rating] ?? 99) : 99
        const rb = b.final_rating != null ? (orderMap[b.final_rating] ?? 99) : 99
        if (ra !== rb) return ra - rb
        const ca = COVERAGE_ORDER[a.coverage] ?? 9
        const cb = COVERAGE_ORDER[b.coverage] ?? 9
        if (ca !== cb) return ca - cb
        return a.name.localeCompare(b.name)
      }),
    }))
})

function toggleCoverage(key: string) {
  activeCoverage.value = activeCoverage.value === key ? null : key
}

function ratingStyle(ratingId: string | null) {
  const tone = toneStyle(ratingId ? ratingPalette.value[ratingId] : null)
  return { backgroundColor: tone.backgroundColor, color: tone.color }
}

function coverageClass(coverage: string): string {
  if (coverage === 'planned') return 'cov--planned'
  if (coverage === 'covered_last_year') return 'cov--last-year'
  if (coverage === 'out_of_scope') return 'cov--out'
  return 'cov--subsequent'
}

function unitTooltip(unit: PlanComputedUnit): string {
  const parts = [
    unit.name,
    unit.final_rating ? `Rating: ${unit.final_rating}${unit.override ? ' (override)' : ''}` : 'Unrated',
    unit.score != null ? `Score: ${unit.score}` : null,
    unit.engagement && unit.engagement !== unit.name ? `Engagement: ${unit.engagement}` : null,
    unit.last_audit_year ? `Last audit: ${unit.last_audit_year}${unit.last_audit_opinion ? ` (${unit.last_audit_opinion})` : ''}` : 'Never audited',
    unit.rationale ? `Rationale: ${unit.rationale}` : null,
  ].filter(Boolean)
  return parts.join('\n')
}

function isDimmed(unit: PlanComputedUnit): boolean {
  return activeCoverage.value !== null && unit.coverage !== activeCoverage.value
}
</script>

<template>
  <div class="glance-wrap">
    <!-- Top bar: search + out-of-scope toggle + executive coverage legend box -->
    <div class="glance-top">
      <div class="glance-filters">
        <InputText
          v-model="search"
          placeholder="Search universe or business group…"
          size="small"
          class="glance-search"
        />
        <label v-if="(assessment.summary.coverage_counts.out_of_scope ?? 0) > 0" class="glance-check">
          <Checkbox v-model="includeOutOfScope" binary />
          <span>Show out of scope ({{ assessment.summary.coverage_counts.out_of_scope }})</span>
        </label>
        <span v-if="activeCoverage" class="glance-clear" @click="activeCoverage = null">
          Showing filtered coverage · Clear
        </span>
      </div>

      <!-- BOD-style Coverage Legend Box -->
      <div class="legend-box" role="group" aria-label="Coverage legend">
        <button
          v-for="item in legendItems"
          :key="item.key"
          type="button"
          class="legend-row"
          :class="{
            'legend-row--active': activeCoverage === item.key,
            'legend-row--dim': activeCoverage !== null && activeCoverage !== item.key,
          }"
          @click="toggleCoverage(item.key)"
        >
          <span class="legend-label" :class="item.swatchClass">{{ item.label }}</span>
          <strong class="legend-count">{{ item.count }}</strong>
        </button>
      </div>
    </div>

    <!-- Empty state -->
    <div v-if="!groupedUnits.length" class="glance-empty">
      No units match the current filter.
    </div>

    <!-- Multi-column masonry of Business Group cards -->
    <div v-else class="glance-columns">
      <section
        v-for="group in groupedUnits"
        :key="group.businessGroup"
        class="group-block"
      >
        <header class="group-header">
          <span class="group-title">{{ group.businessGroup }}</span>
          <span class="group-count">{{ group.units.length }}</span>
        </header>

        <div class="group-rows">
          <button
            v-for="unit in group.units"
            :key="unit.id"
            type="button"
            class="glance-row"
            :class="{
              'glance-row--dim': isDimmed(unit),
              'glance-row--out': !unit.in_scope,
            }"
            :title="unitTooltip(unit)"
            @click="emit('select-unit', unit)"
          >
            <span class="row-rating" :style="ratingStyle(unit.final_rating)">
              {{ unit.final_rating || '—' }}
            </span>
            <span class="row-name">
              {{ unit.name }}
              <span v-if="unit.override" class="row-dot" title="Rating overridden">*</span>
            </span>
            <span class="row-cov" :class="coverageClass(unit.coverage)" />
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.glance-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}

.glance-top {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
}

.glance-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.65rem;
}

.glance-search {
  min-width: 16rem;
}

.glance-check {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.82rem;
  color: var(--aw-muted);
  cursor: pointer;
}

.glance-clear {
  font-size: 0.78rem;
  color: var(--aw-teal);
  cursor: pointer;
  text-decoration: underline;
}

/* Executive legend table matching BOD slide */
.legend-box {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--aw-border-strong);
  border-radius: 4px;
  overflow: hidden;
  min-width: 15.5rem;
  background: var(--aw-panel);
}

.legend-row {
  display: grid;
  grid-template-columns: 1fr 2.75rem;
  border: none;
  border-bottom: 1px solid var(--aw-border);
  padding: 0;
  background: transparent;
  cursor: pointer;
  text-align: left;
  font: inherit;
  transition: opacity 0.15s ease;
}

.legend-row:last-child {
  border-bottom: none;
}

.legend-row--dim {
  opacity: 0.45;
}

.legend-row--active {
  outline: 2px solid var(--aw-teal-600);
  outline-offset: -2px;
}

.legend-label {
  padding: 0.24rem 0.6rem;
  font-size: 0.76rem;
  font-weight: 500;
  color: var(--aw-ink);
}

.legend-count {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 0.24rem 0.55rem;
  font-size: 0.78rem;
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
  background: var(--aw-panel);
  color: var(--aw-ink-strong);
  border-left: 1px solid var(--aw-border);
}

/* Multi-column masonry layout matching the 3-column BOD deck */
.glance-columns {
  column-count: 3;
  column-gap: 0.9rem;
}

@media (max-width: 1180px) {
  .glance-columns {
    column-count: 2;
  }
}

@media (max-width: 720px) {
  .glance-columns {
    column-count: 1;
  }
}

.group-block {
  break-inside: avoid;
  margin-bottom: 0.85rem;
  border: 1px solid var(--aw-border);
  border-radius: 4px;
  overflow: hidden;
  background: var(--aw-panel);
  box-shadow: var(--aw-shadow-sm);
}

.group-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.34rem 0.65rem;
  /* The app's navy bar: the board slide's group band, in both themes. */
  background: var(--aw-navy-900);
  color: var(--aw-on-navy);
  font-size: 0.79rem;
  font-weight: 600;
  letter-spacing: 0.01em;
}

.group-count {
  font-size: 0.7rem;
  font-family: var(--aw-font-mono);
  opacity: 0.78;
}

.group-rows {
  display: flex;
  flex-direction: column;
}

.glance-row {
  display: grid;
  grid-template-columns: 2rem 1fr 2.4rem;
  align-items: stretch;
  width: 100%;
  border: none;
  border-bottom: 1px solid var(--aw-border);
  padding: 0;
  background: var(--aw-panel);
  text-align: left;
  font: inherit;
  cursor: pointer;
  transition: background-color 0.12s ease, opacity 0.15s ease;
}

.glance-row:last-child {
  border-bottom: none;
}

.glance-row:hover {
  background: var(--aw-raised);
}

.glance-row--dim {
  opacity: 0.25;
}

.glance-row--out {
  opacity: 0.55;
}

.row-rating {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.72rem;
  font-weight: 700;
  padding: 0.24rem 0.2rem;
}

.row-name {
  padding: 0.24rem 0.55rem;
  font-size: 0.77rem;
  line-height: 1.28;
  color: var(--aw-ink);
  display: flex;
  align-items: center;
  gap: 0.2rem;
}

.row-dot {
  font-weight: 700;
  color: var(--aw-warn);
}

.row-cov {
  display: block;
  border-left: 1px solid var(--aw-border);
}

/* BOD slide coverage palette */
.cov--planned {
  background: var(--aw-info-line);
}

.cov--last-year {
  background: var(--aw-ok-line);
}

.cov--subsequent {
  background: var(--aw-border-strong);
}

.cov--out {
  background: repeating-linear-gradient(
    -45deg,
    var(--aw-raised),
    var(--aw-raised) 3px,
    var(--aw-border) 3px,
    var(--aw-border) 6px
  );
}

.glance-empty {
  padding: 2rem 1rem;
  text-align: center;
  color: var(--aw-muted);
  font-size: 0.86rem;
}
</style>
