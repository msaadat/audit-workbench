<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useToast } from 'primevue/usetoast'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Select from 'primevue/select'
import SelectButton from 'primevue/selectbutton'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type {
  PlanAssessment,
  PlanDriver,
  PlanDriverImpact,
  PlanDriverIndicator,
} from '../../planTypes'
import { ratingTones, toneStyle } from './planTones'
import { DIRECTION_OPTIONS, directionMeta } from './planDirections'
import PlanDirectionBadge from './PlanDirectionBadge.vue'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
  documents: Array<{ id: string; title: string; source?: string }>
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
  'open-document': [docId: string]
}>()

const toast = useToast()
const confirm = useConfirm()

const showDialog = ref(false)
const editingId = ref<string | null>(null)
const saving = ref(false)

const form = ref<{
  area: string
  risk_factors: string
  assessment: string
  indicators: PlanDriverIndicator[]
  impacted_units: PlanDriverImpact[]
  sources: string[]
}>({
  area: '',
  risk_factors: '',
  assessment: '',
  indicators: [],
  impacted_units: [],
  sources: [],
})

// What the form held when it opened, so closing it with edits asks first.
const opened = ref('')
const dirty = computed(() => JSON.stringify(form.value) !== opened.value)

const unitNameById = computed(() => {
  const map: Record<string, string> = {}
  for (const u of props.assessment.units) map[u.id] = u.name
  return map
})

const unitById = computed(() => new Map(props.assessment.units.map(u => [u.id, u])))
const ratingPalette = computed(() => ratingTones(props.assessment.methodology?.ratings ?? []))

function ratingStyle(rating: string | null | undefined) {
  const tone = rating ? ratingPalette.value[rating] : null
  return tone ? toneStyle(tone) : {}
}

const docTitleById = computed(() => {
  const map: Record<string, string> = {}
  for (const d of props.documents) map[d.id] = d.title
  return map
})

// --- Read view -------------------------------------------------------------

// Where a driver lands, read as a conclusion: raised first, unstated last.
// The stored order is the author's; it is kept within each direction.
const DIRECTION_ORDER: Record<string, number> = { increased: 0, decreased: 1, unchanged: 2, '': 3 }
const directionRank = (direction?: string | null) => DIRECTION_ORDER[direction || ''] ?? 3

function sortedImpacts(drv: PlanDriver): PlanDriverImpact[] {
  return (drv.impacted_units || [])
    .map((imp, idx) => ({ imp, idx }))
    .sort((a, b) => directionRank(a.imp.direction) - directionRank(b.imp.direction) || a.idx - b.idx)
    .map(({ imp }) => imp)
}

/** One entry per direction present, in reading order: what the driver does. */
function directionTally(drv: PlanDriver) {
  const counts = new Map<string, number>()
  for (const imp of drv.impacted_units || []) {
    const key = imp.direction || ''
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return [...counts.entries()]
    .sort((a, b) => directionRank(a[0]) - directionRank(b[0]))
    .map(([direction, count]) => {
      const meta = directionMeta(direction)
      return { direction, count, meta, word: direction || 'not stated' }
    })
}

function unitName(unitId: string) {
  return unitNameById.value[unitId] || unitId
}

/** The impact as written, without a leading "Unit name:" the row already shows. */
function impactText(imp: PlanDriverImpact) {
  const text = (imp.impact || '').trim()
  const name = unitNameById.value[imp.unit_id]
  if (name && text.toLowerCase().startsWith(`${name.toLowerCase()}:`)) {
    const rest = text.slice(name.length + 1).trim()
    return rest.charAt(0).toUpperCase() + rest.slice(1)
  }
  return text
}

function hostOf(url: string) {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

const sourceCount = (drv: PlanDriver) => (drv.sources?.length || 0) + (drv.external_sources?.length || 0)

// Units not already on the driver, grouped by business group, for the picker
// that adds one. A unit is impacted once: its impact is one piece of prose.
const addableUnits = computed(() => {
  const taken = new Set(form.value.impacted_units.map(imp => imp.unit_id))
  const groups = new Map<string, Array<{ label: string; value: string }>>()
  for (const u of props.assessment.units) {
    if (taken.has(u.id)) continue
    const group = u.business_group || 'Unassigned'
    const items = groups.get(group) ?? []
    items.push({ label: u.name, value: u.id })
    groups.set(group, items)
  }
  return [...groups.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([label, items]) => ({ label, items }))
})
const anyAddable = computed(() => addableUnits.value.some(group => group.items.length))
const unitToAdd = ref<string | null>(null)
const impactFields = new Map<string, HTMLTextAreaElement>()

function setImpactField(unitId: string, el: unknown) {
  const node = (el as { $el?: unknown } | null)?.$el ?? el
  if (node instanceof HTMLTextAreaElement) impactFields.set(unitId, node)
  else impactFields.delete(unitId)
}

const docOptions = computed(() =>
  props.documents.map(d => ({ label: d.title, value: d.id })),
)

function openWith(value: typeof form.value, id: string | null) {
  editingId.value = id
  form.value = value
  opened.value = JSON.stringify(value)
  unitToAdd.value = null
  showDialog.value = true
}

function openAdd() {
  openWith({ area: '', risk_factors: '', assessment: '', indicators: [], impacted_units: [], sources: [] }, null)
}

function openEdit(drv: PlanDriver) {
  openWith(
    {
      area: drv.area || '',
      risk_factors: drv.risk_factors || '',
      assessment: drv.assessment || '',
      indicators: (drv.indicators || []).map(i => ({ ...i })),
      impacted_units: (drv.impacted_units || []).map(u => ({ ...u })),
      sources: [...(drv.sources || [])],
    },
    drv.id,
  )
}

function closeDialog() {
  if (!dirty.value) {
    showDialog.value = false
    return
  }
  confirm.require({
    header: 'Discard changes?',
    message: 'Your edits to this driver have not been saved.',
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Discard', severity: 'danger', outlined: true },
    rejectProps: { label: 'Keep editing', severity: 'secondary', outlined: true },
    accept: () => {
      showDialog.value = false
    },
  })
}

function onVisible(value: boolean) {
  if (value) showDialog.value = true
  else closeDialog()
}

function addIndicator() {
  form.value.indicators.push({ metric: '', prior: '', current: '', note: '' })
}
function removeIndicator(idx: number) {
  form.value.indicators.splice(idx, 1)
}

async function addImpact(unitId: string | null) {
  if (!unitId) return
  form.value.impacted_units.push({ unit_id: unitId, impact: '', direction: '' })
  unitToAdd.value = null
  await nextTick()
  const field = impactFields.get(unitId)
  field?.scrollIntoView({ block: 'nearest' })
  field?.focus()
}
function removeImpact(idx: number) {
  form.value.impacted_units.splice(idx, 1)
}

async function saveDriver() {
  if (!form.value.area.trim()) return
  saving.value = true
  try {
    const year = props.assessment.year
    const updated = editingId.value
      ? await api.patch<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/drivers/${editingId.value}`,
          form.value,
        )
      : await api.post<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/drivers`,
          form.value,
        )
    showDialog.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save driver', detail: String(error), life: 5000 })
  } finally {
    saving.value = false
  }
}

function deleteDriver(drv: PlanDriver) {
  confirm.require({
    header: 'Delete driver',
    message: `Delete "${drv.area}"? Its impacted units and indicators go with it.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        const updated = await api.del<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/drivers/${drv.id}`,
        )
        emit('updated', updated)
      } catch (error) {
        toast.add({ severity: 'error', summary: 'Could not delete driver', detail: String(error), life: 5000 })
      }
    },
  })
}
</script>

<template>
  <div class="drivers-panel">
    <div class="drivers-bar">
      <div>
        <h2>Top-down risk drivers</h2>
        <p class="sub">External, regulatory, and strategic themes shaping the {{ assessment.year }} assessment.</p>
      </div>
      <Button
        label="Add driver"
        icon="aw-icon aw-icon-plus"
        size="small"
        outlined
        severity="secondary"
        :disabled="assessment.locked"
        @click="openAdd"
      />
    </div>

    <div v-if="!assessment.drivers.length" class="empty-box">
      No top-down drivers recorded for {{ assessment.year }} yet. Ask the assistant to revise the risk assessment
      from what changed this year (<code>/revise risk</code>), or add one by hand with Add driver.
    </div>

    <div v-else class="drivers-list">
      <article v-for="drv in assessment.drivers" :key="drv.id" class="driver-card">
        <header class="driver-head">
          <div class="driver-title">
            <h3>{{ drv.area }}</h3>
            <div class="driver-meta">
              <span v-if="drv.impacted_units?.length" class="tally">
                <span class="tally__total">{{ drv.impacted_units.length }} {{ drv.impacted_units.length === 1 ? 'unit' : 'units' }}</span>
                <span
                  v-for="t in directionTally(drv)"
                  :key="t.direction"
                  class="tally__item"
                  :class="`dir--${t.meta.tone}`"
                  :title="t.meta.label"
                >
                  <i :class="t.meta.icon" aria-hidden="true" />
                  {{ t.count }} {{ t.word }}
                </span>
              </span>
              <span v-else class="tally__none">No units linked</span>
              <span class="driver-id" title="Driver id">{{ drv.id }}</span>
            </div>
          </div>
          <div class="driver-actions">
            <Button
              icon="aw-icon aw-icon-pencil"
              size="small"
              text
              severity="secondary"
              :aria-label="`Edit ${drv.area}`"
              :disabled="assessment.locked"
              @click="openEdit(drv)"
            />
            <Button
              icon="aw-icon aw-icon-trash-2"
              size="small"
              text
              severity="danger"
              :aria-label="`Delete ${drv.area}`"
              :disabled="assessment.locked"
              @click="deleteDriver(drv)"
            />
          </div>
        </header>

        <div class="driver-body" :class="{ 'driver-body--solo': !drv.indicators?.length }">
          <!-- The argument: what is happening, then what internal audit makes of it. -->
          <div class="driver-narrative">
            <section v-if="drv.risk_factors" class="driver-section">
              <h4 class="aw-label">Risk factors</h4>
              <p class="prose prose--lead">{{ drv.risk_factors }}</p>
            </section>
            <section v-if="drv.assessment" class="driver-section">
              <h4 class="aw-label">Internal audit assessment</h4>
              <p class="prose">{{ drv.assessment }}</p>
            </section>
          </div>

          <!-- The evidence beside it: each measure as a figure, its note under it. -->
          <section v-if="drv.indicators?.length" class="driver-section driver-indicators">
            <h4 class="aw-label">Indicators <span class="count">{{ drv.indicators.length }}</span></h4>
            <ul class="indicator-list">
              <li v-for="(ind, idx) in drv.indicators" :key="idx" class="indicator">
                <span class="indicator__metric">{{ ind.metric }}</span>
                <span class="indicator__value">
                  <template v-if="ind.prior">
                    <span class="indicator__prior">{{ ind.prior }}</span>
                    <i class="aw-icon aw-icon-arrow-right indicator__arrow" aria-label="to" />
                  </template>
                  <span v-if="ind.current" class="indicator__current">{{ ind.current }}</span>
                  <span v-else class="indicator__missing">—</span>
                </span>
                <p v-if="ind.note || ind.source" class="indicator__note">
                  {{ ind.note }}
                  <a
                    v-if="ind.source?.startsWith('http')"
                    :href="ind.source"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="indicator-source"
                    :title="ind.source"
                  >
                    <i class="aw-icon aw-icon-external-link" aria-hidden="true" />{{ hostOf(ind.source) }}
                  </a>
                  <button
                    v-else-if="ind.source && docTitleById[ind.source]"
                    type="button"
                    class="indicator-source"
                    :title="docTitleById[ind.source]"
                    @click="emit('open-document', ind.source)"
                  >
                    <i class="aw-icon aw-icon-file-text" aria-hidden="true" />Source
                  </button>
                </p>
              </li>
            </ul>
          </section>
        </div>

        <section v-if="drv.impacted_units?.length" class="driver-section">
          <h4 class="aw-label">Impacted units <span class="count">{{ drv.impacted_units.length }}</span></h4>
          <ul class="impact-table">
            <li v-for="imp in sortedImpacts(drv)" :key="imp.unit_id" class="impact-line">
              <span class="impact-line__dir"><PlanDirectionBadge :direction="imp.direction" /></span>
              <span class="impact-line__unit">
                <span class="impact-line__name-row">
                  <span
                    v-if="unitById.get(imp.unit_id)?.final_rating"
                    class="rating-pill"
                    :style="ratingStyle(unitById.get(imp.unit_id)?.final_rating)"
                    :title="`Rated ${unitById.get(imp.unit_id)?.final_rating}`"
                  >{{ unitById.get(imp.unit_id)?.final_rating }}</span>
                  <strong class="impact-line__name">{{ unitName(imp.unit_id) }}</strong>
                </span>
                <span v-if="unitById.get(imp.unit_id)?.business_group" class="impact-line__group">
                  {{ unitById.get(imp.unit_id)?.business_group }}
                </span>
              </span>
              <span class="impact-line__text">
                <template v-if="impactText(imp)">{{ impactText(imp) }}</template>
                <span v-else class="impact-line__empty">No impact written</span>
              </span>
            </li>
          </ul>
        </section>

        <footer v-if="sourceCount(drv)" class="driver-section driver-sources-block">
          <h4 class="aw-label">Sources <span class="count">{{ sourceCount(drv) }}</span></h4>
          <div class="driver-sources">
            <button
              v-for="docId in drv.sources"
              :key="docId"
              type="button"
              class="ext-source-link"
              :disabled="!docTitleById[docId]"
              :title="docTitleById[docId] ? 'Open document' : 'This document is no longer in the plan'"
              @click="emit('open-document', docId)"
            >
              <i class="aw-icon aw-icon-file-text" aria-hidden="true" />
              <span class="ext-source-title">{{ docTitleById[docId] || docId }}</span>
            </button>
            <a
              v-for="(ext, idx) in drv.external_sources || []"
              :key="`ext-${idx}`"
              :href="ext.url"
              target="_blank"
              rel="noopener noreferrer"
              class="ext-source-link"
              :title="ext.retrieved_at ? `${ext.url}\nRetrieved ${ext.retrieved_at}` : ext.url"
            >
              <i class="aw-icon aw-icon-external-link" aria-hidden="true" />
              <span class="ext-source-title">{{ ext.title || ext.url }}</span>
              <span v-if="ext.publisher || ext.published_date" class="ext-source-meta">
                {{ [ext.publisher, ext.published_date].filter(Boolean).join(' · ') }}
              </span>
            </a>
          </div>
        </footer>
      </article>
    </div>

    <Dialog
      :visible="showDialog"
      :header="editingId ? 'Edit top-down driver' : 'Add top-down driver'"
      modal
      :draggable="false"
      :style="{ width: 'min(78rem, 96vw)' }"
      @update:visible="onVisible"
    >
      <div class="driver-editor">
        <!-- What the driver is: the prose an auditor writes and rereads. -->
        <section class="editor-col" aria-label="Driver">
          <label class="field-label">
            <span>Area</span>
            <InputText
              v-model="form.area"
              autofocus
              placeholder="Bank strategy, regulatory environment, external environment…"
            />
          </label>
          <label class="field-label">
            <span>Risk factors</span>
            <Textarea
              v-model="form.risk_factors"
              auto-resize
              rows="5"
              class="prose-field"
              placeholder="What is happening externally or strategically"
            />
          </label>
          <label class="field-label">
            <span>Internal audit assessment</span>
            <Textarea
              v-model="form.assessment"
              auto-resize
              rows="5"
              class="prose-field"
              placeholder="How internal audit responds"
            />
          </label>

          <div class="sub-section">
            <div class="sub-head">
              <span>Indicators</span>
              <Button label="Add indicator" icon="aw-icon aw-icon-plus" size="small" text @click="addIndicator" />
            </div>
            <div v-if="form.indicators.length" class="indicator-grid">
              <span class="col-head">Metric</span>
              <span class="col-head">Prior</span>
              <span class="col-head">Current</span>
              <span class="col-head">Note</span>
              <span />
              <template v-for="(ind, idx) in form.indicators" :key="idx">
                <InputText v-model="ind.metric" placeholder="Metric" aria-label="Metric" />
                <InputText v-model="ind.prior" placeholder="Prior" aria-label="Prior" />
                <InputText v-model="ind.current" placeholder="Current" aria-label="Current" />
                <InputText v-model="ind.note" placeholder="Note" aria-label="Note" />
                <Button
                  icon="aw-icon aw-icon-trash-2"
                  size="small"
                  text
                  severity="danger"
                  :aria-label="`Remove indicator ${ind.metric || idx + 1}`"
                  @click="removeIndicator(idx)"
                />
              </template>
            </div>
            <p v-else class="hint">A measure that shows the change, with last year's and this year's value.</p>
          </div>

          <label v-if="docOptions.length" class="field-label">
            <span>Source documents</span>
            <MultiSelect
              v-model="form.sources"
              :options="docOptions"
              option-label="label"
              option-value="value"
              placeholder="Link supporting documents"
              display="chip"
              filter
            />
          </label>
        </section>

        <!-- Where it lands: one row per unit, its impact in full. -->
        <section class="editor-col units-col" aria-label="Impacted units">
          <div class="sub-head">
            <span>Impacted units <span class="count">{{ form.impacted_units.length }}</span></span>
          </div>
          <Select
            v-model="unitToAdd"
            :options="addableUnits"
            option-label="label"
            option-value="value"
            option-group-label="label"
            option-group-children="items"
            filter
            filter-placeholder="Search units"
            placeholder="Add a unit…"
            :disabled="!anyAddable"
            class="unit-picker"
            @change="addImpact($event.value)"
          />

          <p v-if="!form.impacted_units.length" class="hint">
            Pick the units this driver bears on, and say how for each.
          </p>
          <ol v-else class="impact-rows">
            <li v-for="(imp, idx) in form.impacted_units" :key="imp.unit_id" class="impact-row">
              <div class="impact-row__head">
                <span
                  v-if="unitById.get(imp.unit_id)?.final_rating"
                  class="rating-pill"
                  :style="ratingStyle(unitById.get(imp.unit_id)?.final_rating)"
                >{{ unitById.get(imp.unit_id)?.final_rating }}</span>
                <strong class="impact-row__name">{{ unitNameById[imp.unit_id] || imp.unit_id }}</strong>
                <span class="impact-row__group">{{ unitById.get(imp.unit_id)?.business_group || '' }}</span>
                <Button
                  icon="aw-icon aw-icon-x"
                  size="small"
                  text
                  severity="secondary"
                  class="impact-row__remove"
                  :aria-label="`Remove ${unitNameById[imp.unit_id] || imp.unit_id}`"
                  @click="removeImpact(idx)"
                />
              </div>
              <div class="impact-row__direction">
                <span class="impact-row__direction-label">Inherent risk</span>
                <SelectButton
                  v-model="imp.direction"
                  :options="DIRECTION_OPTIONS"
                  option-label="label"
                  option-value="value"
                  size="small"
                  :aria-label="`Risk direction for ${unitNameById[imp.unit_id] || imp.unit_id}`"
                />
              </div>
              <Textarea
                :ref="el => setImpactField(imp.unit_id, el)"
                v-model="imp.impact"
                auto-resize
                rows="2"
                class="prose-field"
                :aria-label="`Impact on ${unitNameById[imp.unit_id] || imp.unit_id}`"
                placeholder="How this driver bears on the unit"
              />
            </li>
          </ol>
        </section>
      </div>
      <template #footer>
        <span v-if="dirty" class="unsaved">Unsaved changes</span>
        <Button label="Cancel" severity="secondary" outlined @click="closeDialog" />
        <Button label="Save driver" :loading="saving" :disabled="!form.area.trim() || !dirty" @click="saveDriver" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.drivers-panel {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}

.drivers-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
}

.drivers-bar h2 {
  margin: 0;
  font-size: var(--aw-text-lg);
}

.sub {
  margin: 0.15rem 0 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.empty-box {
  padding: 1.5rem;
  border: 1px dashed var(--aw-border);
  border-radius: var(--aw-radius-surface);
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.empty-box code {
  font-family: var(--aw-font-mono);
  font-size: 0.95em;
}

.drivers-list {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
}

.driver-card {
  container-type: inline-size;
  padding: var(--aw-space-4) var(--aw-space-5) var(--aw-space-5);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-5);
}

/* --- Head: the driver, and what it does to the universe at a glance. --- */
.driver-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: var(--aw-space-3);
  padding-bottom: var(--aw-space-3);
  border-bottom: 1px solid var(--aw-border);
}

.driver-title {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  min-width: 0;
}

.driver-head h3 {
  margin: 0;
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-lg);
  font-weight: var(--aw-weight-title);
  letter-spacing: -0.01em;
  line-height: 1.3;
}

.driver-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 0.75rem;
  font-size: var(--aw-text-xs);
}

.tally {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.3rem 0.6rem;
}

.tally__total,
.tally__none {
  color: var(--aw-ink-soft);
  font-weight: 600;
}

.tally__item {
  display: inline-flex;
  align-items: center;
  gap: 0.2rem;
  font-variant-numeric: tabular-nums;
}

.tally__item.dir--up { color: var(--aw-danger-ink); }
.tally__item.dir--down { color: var(--aw-ok); }
.tally__item.dir--flat,
.tally__item.dir--unknown { color: var(--aw-muted); }

.driver-id {
  color: var(--aw-muted);
  font-family: var(--aw-font-mono);
}

.driver-actions {
  display: flex;
  gap: 0.15rem;
  flex-shrink: 0;
}

/* --- Body: the argument at reading width, the indicators beside it. --- */
.driver-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--aw-space-5);
}

@container (min-width: 62rem) {
  .driver-body {
    grid-template-columns: minmax(0, var(--aw-measure)) minmax(17rem, 1fr);
    gap: var(--aw-space-5) 2rem;
  }

  .driver-body--solo {
    grid-template-columns: minmax(0, var(--aw-measure));
  }
}

.driver-narrative {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
}

.driver-section {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  min-width: 0;
}

.driver-section h4 {
  display: flex;
  align-items: baseline;
  gap: 0.35rem;
}

.prose {
  margin: 0;
  max-width: var(--aw-measure);
  color: var(--aw-ink);
  font-size: var(--aw-text-base);
  line-height: 1.6;
  white-space: pre-wrap;
}

.prose--lead {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-md);
  line-height: 1.55;
}

/* --- Indicators: a figure per measure, the note in small under it. --- */
/* A ruled list: the metric and its figure on one line, the note and its
   source in small under them. */
.indicator-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(18rem, 1fr));
  column-gap: var(--aw-space-5);
  margin: 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--aw-border);
}

@container (min-width: 62rem) {
  .indicator-list {
    grid-template-columns: minmax(0, 1fr);
  }
}

.indicator {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: baseline;
  gap: 0.1rem var(--aw-space-3);
  padding: 0.45rem 0.1rem;
  border-bottom: 1px solid var(--aw-border);
  min-width: 0;
}

.indicator__metric {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
  font-weight: 600;
  line-height: 1.35;
}

.indicator__value {
  display: inline-flex;
  align-items: baseline;
  gap: 0.3rem;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.indicator__current {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
  font-weight: 650;
}

.indicator__prior {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}

.indicator__arrow {
  align-self: center;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}

.indicator__missing {
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.indicator__note {
  grid-column: 1 / -1;
  margin: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  line-height: 1.4;
}

.indicator-source {
  display: inline-flex;
  align-items: center;
  gap: 0.2rem;
  margin-left: 0.3rem;
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-teal);
  font: inherit;
  white-space: nowrap;
  cursor: pointer;
  text-decoration: none;
}

.indicator-source:hover { text-decoration: underline; }

/* --- Impacted units: direction, unit, impact, each in its own column so the
   eye can run down any one of them. --- */
.impact-table {
  margin: 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--aw-border);
}

.impact-line {
  display: grid;
  grid-template-columns: 8.5rem minmax(10rem, 15rem) minmax(0, 1fr);
  gap: 0.25rem var(--aw-space-4);
  align-items: baseline;
  padding: 0.55rem 0.25rem;
  border-bottom: 1px solid var(--aw-border);
  font-size: var(--aw-text-sm);
}

.impact-line:hover {
  background: var(--aw-raised);
}

.impact-line__unit {
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
  min-width: 0;
}

.impact-line__name-row {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  min-width: 0;
}

.impact-line__name {
  color: var(--aw-ink-strong);
  font-weight: 600;
}

.impact-line__group {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}

.impact-line__text {
  color: var(--aw-ink);
  line-height: 1.5;
  max-width: var(--aw-measure);
}

.impact-line__empty {
  color: var(--aw-muted);
  font-style: italic;
}

@container (max-width: 44rem) {
  .impact-line {
    grid-template-columns: auto minmax(0, 1fr);
  }

  .impact-line__text {
    grid-column: 1 / -1;
  }
}

/* --- Sources --- */
.driver-sources-block {
  padding-top: var(--aw-space-3);
  border-top: 1px solid var(--aw-border);
}

.driver-sources {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}

button.ext-source-link {
  font: inherit;
  font-size: var(--aw-text-xs);
  cursor: pointer;
}

button.ext-source-link:disabled {
  cursor: default;
  color: var(--aw-muted);
}

.ext-source-link {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.25rem 0.6rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-canvas);
  color: var(--aw-teal);
  font-size: var(--aw-text-xs);
  font-weight: 500;
  text-decoration: none;
  max-width: 100%;
  min-width: 0;
}

.ext-source-link:hover {
  border-color: var(--aw-teal);
}

.ext-source-link:hover .ext-source-title {
  text-decoration: underline;
}

.ext-source-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ext-source-meta {
  flex-shrink: 0;
  color: var(--aw-muted);
  font-weight: 400;
}

/* --- Editor: two columns that scroll on their own, so a long list of
   impacted units never pushes the driver's own prose off screen. --- */
.driver-editor {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: var(--aw-space-5);
  height: min(70vh, 48rem);
}

.editor-col {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
  min-height: 0;
  overflow-y: auto;
  padding: 0.15rem 0.35rem 0.5rem 0.1rem;
}

.units-col {
  padding-left: var(--aw-space-5);
  border-left: 1px solid var(--aw-border);
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  font-size: var(--aw-text-sm);
  font-weight: 500;
  color: var(--aw-ink-strong);
}

.prose-field {
  width: 100%;
  line-height: 1.5;
}

.sub-section {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
}

.sub-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  min-height: 2rem;
  font-size: var(--aw-text-sm);
  font-weight: 500;
  color: var(--aw-ink-strong);
}

.count {
  margin-left: 0.3rem;
  color: var(--aw-muted);
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
  font-weight: 400;
}

.hint {
  margin: 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.indicator-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(0, 0.7fr) minmax(0, 0.7fr) minmax(0, 1.3fr) auto;
  gap: 0.35rem;
  align-items: center;
}

.indicator-grid :deep(.p-inputtext) {
  width: 100%;
  min-width: 0;
}

.col-head {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.unit-picker {
  width: 100%;
  flex-shrink: 0;
}

.impact-rows {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-3);
  margin: 0;
  padding: 0;
  list-style: none;
}

.impact-row {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.impact-row__head {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-width: 0;
  font-size: var(--aw-text-sm);
}

.impact-row__direction {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: var(--aw-text-sm);
}

.impact-row__direction-label {
  color: var(--aw-ink-soft);
}

.impact-row__name {
  color: var(--aw-ink-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.impact-row__group {
  flex: 1;
  min-width: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.impact-row__remove {
  flex-shrink: 0;
}

.rating-pill {
  display: inline-flex;
  justify-content: center;
  min-width: 1.5rem;
  padding: 0.05rem 0.35rem;
  border: 1px solid;
  border-radius: var(--aw-radius-control);
  font-size: var(--aw-text-xs);
  font-weight: 650;
}

.unsaved {
  margin-right: auto;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

@media (max-width: 900px) {
  .driver-editor {
    grid-template-columns: minmax(0, 1fr);
    height: auto;
  }

  .editor-col {
    overflow: visible;
  }

  .units-col {
    padding-left: 0;
    border-left: 0;
    border-top: 1px solid var(--aw-border);
    padding-top: var(--aw-space-4);
  }
}
</style>
