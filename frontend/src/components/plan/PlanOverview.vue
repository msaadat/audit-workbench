<script setup lang="ts">
// The assessment's overview: whether the highest risks are covered, what is
// left out and why, and what moved since last year. The board slide stays as
// its own view; this one is for reviewing the plan. planOverview.ts derives
// everything shown here.
import { computed, ref } from 'vue'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'

import type { PlanAssessment, PlanComputedUnit } from '../../planTypes'
import PlanDirectionBadge from './PlanDirectionBadge.vue'
import { ratingTones, toneStyle } from './planTones'
import {
  buildOverview,
  unexplainedTopLater,
  type AttentionItem,
  type Focus,
  type OverviewRow,
  type OverviewUnit,
} from './planOverview'

const props = defineProps<{
  assessment: PlanAssessment
}>()

const emit = defineEmits<{
  'select-unit': [unit: PlanComputedUnit]
}>()

const search = ref('')
// '' is every group; the Select shows it as its placeholder.
const businessGroup = ref('')
const focus = ref<Focus | null>(null)

const groupOptions = computed(() => {
  const groups = [...new Set(props.assessment.units.map(u => u.business_group || 'Unassigned'))].sort()
  return [{ label: 'All business groups', value: '' }, ...groups.map(g => ({ label: g, value: g }))]
})

const view = computed(() =>
  buildOverview(props.assessment, { search: search.value, businessGroup: businessGroup.value || null }),
)

const tones = computed(() => ratingTones(props.assessment.methodology.ratings))

function rowStyle(rating: string) {
  const tone = toneStyle(tones.value[rating] ?? null)
  return { backgroundColor: tone.backgroundColor, color: tone.color }
}

function rowCount(row: OverviewRow): number {
  return view.value.columns.reduce((sum, col) => sum + row.cells[col.key].length, 0)
}

function toggleFocus(next: Focus) {
  focus.value = focus.value === next ? null : next
}

function dimmed(id: string): boolean {
  return focus.value !== null && !view.value.focusIds[focus.value].has(id)
}

const MOVEMENT_ICON: Record<string, string> = {
  up: 'aw-icon aw-icon-trending-up',
  down: 'aw-icon aw-icon-trending-down',
  changed: 'aw-icon aw-icon-arrow-left-right',
}

function movementLabel(item: OverviewUnit): string {
  if (item.movement === 'up') return 'Rating up'
  if (item.movement === 'down') return 'Rating down'
  return 'Rating changed'
}

function chipTitle(item: OverviewUnit): string {
  const u = item.unit
  return [
    u.name,
    u.engagement && u.engagement !== u.name ? `Engagement: ${u.engagement}` : null,
    u.final_rating ? `Rating: ${u.final_rating}${u.override ? ' (override)' : ''}` : 'Unrated',
    item.movement ? `${view.value.priorYear}: ${item.priorRating}` : null,
    u.last_audit_year ? `Last audit: ${u.last_audit_year}${u.last_audit_opinion ? ` (${u.last_audit_opinion})` : ''}` : 'Never audited',
    item.drivers ? `${item.drivers.count} top-down driver${item.drivers.count === 1 ? '' : 's'}: ${item.drivers.label.toLowerCase()}` : null,
    item.deferralReason ? `Deferred: ${item.deferralReason}` : null,
  ]
    .filter(Boolean)
    .join('\n')
}

function movedCause(item: OverviewUnit): string {
  const causes: string[] = []
  if (item.drivers) causes.push(`${item.drivers.count} driver${item.drivers.count === 1 ? '' : 's'}`)
  if (item.unit.override) causes.push('override')
  return causes.join(', ') || 'factor scores'
}

const ATTENTION_ICON: Record<AttentionItem['kind'], string> = {
  top_not_planned: 'aw-icon aw-icon-triangle-alert',
  deferred: 'aw-icon aw-icon-clock',
  never_audited: 'aw-icon aw-icon-circle-dashed',
  override_unjustified: 'aw-icon aw-icon-pencil',
}

const topCoveredTone = computed(() =>
  view.value.topTotal > 0 && view.value.topCovered < view.value.topTotal ? 'figure--warn' : '',
)
</script>

<template>
  <div class="ov">
    <div class="ov-filters">
      <InputText v-model="search" placeholder="Search units, group, engagement…" size="small" class="ov-search" />
      <Select
        v-model="businessGroup"
        :options="groupOptions"
        option-label="label"
        option-value="value"
        size="small"
        placeholder="All business groups"
        aria-label="Business group"
      />
      <button v-if="focus" type="button" class="ov-clear" @click="focus = null">Show all units</button>
    </div>

    <div class="ov-figures">
      <button
        type="button"
        class="figure"
        :class="[topCoveredTone, { 'figure--on': focus === 'top' }]"
        :aria-pressed="focus === 'top'"
        @click="toggleFocus('top')"
      >
        <span class="figure-label">{{ view.topLabel }} risks covered</span>
        <strong class="figure-value">{{ view.topCovered }} of {{ view.topTotal }}</strong>
        <span class="figure-note">this year or last</span>
      </button>
      <button
        type="button"
        class="figure"
        :class="[{ 'figure--danger': view.dueNotPlanned > 0 }, { 'figure--on': focus === 'due' }]"
        :aria-pressed="focus === 'due'"
        @click="toggleFocus('due')"
      >
        <span class="figure-label">Due, not planned</span>
        <strong class="figure-value">{{ view.dueNotPlanned }}</strong>
        <span class="figure-note">{{ view.neverAudited }} never audited</span>
      </button>
      <button
        type="button"
        class="figure"
        :class="{ 'figure--on': focus === 'moved' }"
        :aria-pressed="focus === 'moved'"
        :disabled="view.priorYear === null"
        @click="toggleFocus('moved')"
      >
        <span class="figure-label">Ratings moved</span>
        <strong class="figure-value">{{ view.priorYear === null ? '—' : view.moved.length }}</strong>
        <span class="figure-note">
          <template v-if="view.priorYear === null">no earlier year</template>
          <template v-else>{{ view.movedUp }} up · {{ view.movedDown }} down since {{ view.priorYear }}</template>
        </span>
      </button>
      <div class="figure figure--static">
        <span class="figure-label">Plan for {{ assessment.year }}</span>
        <strong class="figure-value">{{ view.plannedLines }}</strong>
        <span class="figure-note">engagements · {{ view.deferrals }} deferred</span>
      </div>
    </div>

    <div
      class="ov-grid"
      :style="{ gridTemplateColumns: `7.5rem repeat(${view.columns.length}, minmax(0, 1fr))` }"
      role="table"
      aria-label="Units by rating and coverage"
    >
      <div role="row" class="ov-grid-row">
        <div role="columnheader" class="ov-corner">Rating</div>
        <div v-for="col in view.columns" :key="col.key" role="columnheader" class="ov-colhead">
          <span>{{ col.label }}</span>
          <span class="ov-colcount">{{ col.count }}</span>
        </div>
      </div>
      <div v-for="row in view.rows" :key="row.rating" role="row" class="ov-grid-row">
        <div role="rowheader" class="ov-rowhead">
          <span class="ov-rating" :style="rowStyle(row.rating)">{{ row.label }}</span>
          <span class="ov-rowcount">{{ rowCount(row) }}</span>
        </div>
        <div
          v-for="col in view.columns"
          :key="col.key"
          role="cell"
          class="ov-cell"
          :class="{ 'ov-cell--alert': col.key === 'subsequent' && unexplainedTopLater(row) > 0 }"
        >
          <button
            v-for="item in row.cells[col.key]"
            :key="item.unit.id"
            type="button"
            class="chip"
            :class="{ 'chip--dim': dimmed(item.unit.id) }"
            :title="chipTitle(item)"
            @click="emit('select-unit', item.unit)"
          >
            <span class="chip-name">{{ item.unit.name }}</span>
            <span v-if="item.unit.override" class="chip-override" aria-label="Rating overridden">*</span>
            <i
              v-if="item.movement"
              :class="[MOVEMENT_ICON[item.movement], `chip-move--${item.movement}`]"
              :aria-label="movementLabel(item)"
            />
            <PlanDirectionBadge v-if="item.drivers" :meta="item.drivers" compact />
          </button>
          <span v-if="col.key === 'subsequent' && unexplainedTopLater(row) > 0" class="ov-cell-note">
            {{ unexplainedTopLater(row) }} without a recorded reason
          </span>
        </div>
      </div>
    </div>

    <div class="ov-lists">
      <section class="ov-card" aria-labelledby="ov-moved">
        <h3 id="ov-moved" class="ov-card-title">
          {{ view.priorYear === null ? 'Moved since last year' : `Moved since ${view.priorYear}` }}
        </h3>
        <p v-if="view.priorYear === null" class="ov-empty">There is no earlier assessment to compare with.</p>
        <p v-else-if="!view.moved.length" class="ov-empty">No unit's rating changed.</p>
        <ul v-else class="ov-list">
          <li v-for="item in view.moved" :key="item.unit.id">
            <button type="button" class="ov-item" @click="emit('select-unit', item.unit)">
              <i :class="[MOVEMENT_ICON[item.movement!], `chip-move--${item.movement}`]" aria-hidden="true" />
              <span class="ov-item-name">{{ item.unit.name }}</span>
              <span class="ov-item-detail">
                {{ item.priorRating }} → {{ item.unit.final_rating }} · {{ movedCause(item) }}
              </span>
              <PlanDirectionBadge v-if="item.drivers" :meta="item.drivers" compact />
            </button>
          </li>
        </ul>
      </section>

      <section class="ov-card" aria-labelledby="ov-attention">
        <h3 id="ov-attention" class="ov-card-title">Needs attention</h3>
        <p v-if="!view.attention.length" class="ov-empty">
          Every {{ view.topLabel.toLowerCase() }} risk is covered, nothing due is left out, and every override is justified.
        </p>
        <ul v-else class="ov-list">
          <li v-for="item in view.attention" :key="`${item.kind}-${item.unit.id}`">
            <button type="button" class="ov-item" @click="emit('select-unit', item.unit)">
              <i :class="[ATTENTION_ICON[item.kind], `att--${item.kind}`]" aria-hidden="true" />
              <span class="ov-item-name">{{ item.unit.name }}</span>
              <span class="ov-item-detail">{{ item.detail }}</span>
            </button>
          </li>
        </ul>
      </section>
    </div>
  </div>
</template>

<style scoped>
.ov {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
}

.ov-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aw-space-2);
}

.ov-search {
  min-width: 16rem;
}

.ov-clear {
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  font-size: var(--aw-text-sm);
  color: var(--aw-teal);
  text-decoration: underline;
  cursor: pointer;
}

.ov-figures {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--aw-space-3);
}

.figure {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.1rem;
  padding: var(--aw-space-3) var(--aw-space-4);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.figure:hover:not(:disabled):not(.figure--static) {
  border-color: var(--aw-border-strong);
}

.figure:disabled,
.figure--static {
  cursor: default;
}

.figure--on {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
}

.figure-label,
.figure-note {
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.figure-value {
  font-size: var(--aw-text-2xl);
  font-weight: var(--aw-weight-title);
  font-family: var(--aw-font-mono);
  color: var(--aw-ink-strong);
}

.figure--warn .figure-value {
  color: var(--aw-warn-ink);
}

.figure--danger .figure-value {
  color: var(--aw-danger-ink);
}

.ov-grid {
  display: grid;
  gap: var(--aw-space-1);
}

.ov-grid-row {
  display: contents;
}

.ov-corner,
.ov-colhead {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--aw-space-2);
  padding: var(--aw-space-1) var(--aw-space-2);
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  text-transform: uppercase;
}

.ov-colcount {
  font-family: var(--aw-font-mono);
}

.ov-rowhead {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--aw-space-2);
  padding: var(--aw-space-2) var(--aw-space-1);
}

.ov-rating {
  padding: 0.1rem 0.5rem;
  border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-sm);
  font-weight: var(--aw-weight-title);
}

.ov-rowcount {
  font-family: var(--aw-font-mono);
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.ov-cell {
  display: flex;
  flex-wrap: wrap;
  align-content: flex-start;
  gap: var(--aw-space-1);
  min-height: 3rem;
  padding: var(--aw-space-1);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}

.ov-cell--alert {
  border-color: var(--aw-danger-line);
  background: var(--aw-danger-soft);
}

.ov-cell-note {
  width: 100%;
  font-size: var(--aw-text-xs);
  color: var(--aw-danger-ink);
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  max-width: 100%;
  padding: 0.1rem 0.4rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
  cursor: pointer;
}

.chip:hover {
  border-color: var(--aw-teal-line);
}

.chip--dim {
  opacity: 0.3;
}

.chip-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chip-override {
  color: var(--aw-muted);
}

.chip-move--up {
  color: var(--aw-danger-ink);
}

.chip-move--down {
  color: var(--aw-ok);
}

.chip-move--changed {
  color: var(--aw-muted);
}

.ov-lists {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aw-space-3);
}

.ov-card {
  padding: var(--aw-space-3) var(--aw-space-4);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.ov-card-title {
  margin: 0 0 var(--aw-space-2);
  font-size: var(--aw-text-md);
  font-weight: var(--aw-weight-title);
  color: var(--aw-ink-strong);
}

.ov-empty {
  margin: 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.ov-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.ov-item {
  display: flex;
  align-items: center;
  gap: var(--aw-space-2);
  width: 100%;
  padding: var(--aw-space-1) 0;
  border: 0;
  border-bottom: 1px solid var(--aw-border);
  background: none;
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  text-align: left;
  cursor: pointer;
}

.ov-list li:last-child .ov-item {
  border-bottom: 0;
}

.ov-item:hover .ov-item-name {
  text-decoration: underline;
}

.ov-item-name {
  font-weight: var(--aw-weight-title);
  white-space: nowrap;
}

.ov-item-detail {
  flex: 1;
  min-width: 0;
  color: var(--aw-muted);
}

.att--top_not_planned {
  color: var(--aw-danger-ink);
}

.att--deferred {
  color: var(--aw-warn-ink);
}

.att--never_audited,
.att--override_unjustified {
  color: var(--aw-muted);
}

@media (max-width: 900px) {
  .ov-figures {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .ov-lists {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
