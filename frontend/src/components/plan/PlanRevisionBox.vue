<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Message from 'primevue/message'
import MultiSelect from 'primevue/multiselect'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type { PlanApprovalItem, PlanRevisionRun } from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  year: number
  locked: boolean
  documents: Array<{ id: string; title: string }>
}>()

const emit = defineEmits<{
  committed: []
}>()

const toast = useToast()

const instruction = ref('')
const selectedDocs = ref<string[]>([])
const expanded = ref(false)
const submitting = ref(false)
const deciding = ref(false)
const activeRun = ref<PlanRevisionRun | null>(null)
const selectedItemIds = ref<Record<string, boolean>>({})

let pollHandle: ReturnType<typeof setTimeout> | null = null

// A run is never 'running': between its statuses it is queued, interpreting,
// executing or verifying (backend agent/store.py ACTIVE_STATUSES). Waiting on
// 'running' stopped polling mid-run, and after a decision reported the commit
// applied before it had landed.
const IN_FLIGHT = ['queued', 'interpreting', 'executing', 'verifying']
const inFlight = (status: string) => IN_FLIGHT.includes(status)

const docOptions = computed(() =>
  props.documents.map(d => ({ label: d.title, value: d.id })),
)

const isRunning = computed(() =>
  activeRun.value !== null && inFlight(activeRun.value.status),
)

const isOpen = computed(() =>
  expanded.value
  || isRunning.value
  || Boolean(activeRun.value)
  || Boolean(instruction.value.trim())
  || selectedDocs.value.length > 0,
)

const pendingItems = computed<PlanApprovalItem[]>(() =>
  activeRun.value?.pending_approval?.items || [],
)

const driverItems = computed(() =>
  pendingItems.value.filter(i => i.spec?.kind === 'driver'),
)

const unitItems = computed(() =>
  pendingItems.value.filter(i => i.spec?.kind === 'unit_change'),
)

const acceptedCount = computed(() =>
  pendingItems.value.filter(i => selectedItemIds.value[i.id]).length,
)

function stopPolling() {
  if (pollHandle !== null) {
    clearTimeout(pollHandle)
    pollHandle = null
  }
}

function initSelection(run: PlanRevisionRun | null) {
  const next: Record<string, boolean> = {}
  for (const item of run?.pending_approval?.items || []) {
    next[item.id] = true
  }
  selectedItemIds.value = next
}

async function pollRun(runId: string) {
  stopPolling()
  try {
    const run = await api.get<PlanRevisionRun>(
      `/api/plan/${props.workspaceId}/assessments/${props.year}/revisions/${runId}`,
    )
    activeRun.value = run
    if (run.status === 'awaiting_approval') {
      initSelection(run)
      return
    }
    if (inFlight(run.status)) {
      pollHandle = setTimeout(() => { void pollRun(runId) }, 900)
      return
    }
    if (run.status === 'completed' || run.status === 'completed_with_open_items') {
      emit('committed')
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not check revision status', detail: String(error), life: 5000 })
  }
}

async function loadLatestPending() {
  stopPolling()
  try {
    const res = await api.get<{ revisions: PlanRevisionRun[] }>(
      `/api/plan/${props.workspaceId}/assessments/${props.year}/revisions`,
    )
    const pending = res.revisions.find(r =>
      inFlight(r.status) || r.status === 'awaiting_approval',
    )
    activeRun.value = pending || null
    if (pending?.status === 'awaiting_approval') {
      initSelection(pending)
    } else if (pending) {
      void pollRun(pending.run_id)
    }
  } catch {
    activeRun.value = null
  }
}

async function startRevision() {
  const text = instruction.value.trim()
  if (!text || props.locked) return
  submitting.value = true
  try {
    const run = await api.post<PlanRevisionRun>(
      `/api/plan/${props.workspaceId}/assessments/${props.year}/revisions`,
      {
        instruction: text,
        document_ids: selectedDocs.value,
        mode: 'permission',
      },
    )
    activeRun.value = run
    if (run.status === 'awaiting_approval') {
      initSelection(run)
    } else if (inFlight(run.status)) {
      void pollRun(run.run_id)
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not start revision', detail: String(error), life: 5000 })
  } finally {
    submitting.value = false
  }
}

async function decide(acceptSelected: boolean) {
  if (!activeRun.value) return
  deciding.value = true
  try {
    const acceptedIds = acceptSelected
      ? pendingItems.value.filter(i => selectedItemIds.value[i.id]).map(i => i.id)
      : []
    const run = await api.post<PlanRevisionRun>(
      `/api/plan/${props.workspaceId}/assessments/${props.year}/revisions/${activeRun.value.run_id}/decide`,
      { accepted_item_ids: acceptedIds },
    )
    activeRun.value = run
    if (inFlight(run.status)) {
      void pollRun(run.run_id)
    } else {
      instruction.value = ''
      selectedDocs.value = []
      emit('committed')
      toast.add({
        severity: 'success',
        summary: acceptSelected ? 'Selected revisions applied' : 'Proposal rejected',
        life: 3000,
      })
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not apply decision', detail: String(error), life: 5000 })
  } finally {
    deciding.value = false
  }
}

function dismissCompleted() {
  activeRun.value = null
}

watch(() => [props.workspaceId, props.year], () => {
  void loadLatestPending()
})

onMounted(() => {
  void loadLatestPending()
})

onUnmounted(stopPolling)
</script>

<template>
  <div class="revision-box" :class="{ 'revision-box--compact': !isOpen }">
    <button
      v-if="!isOpen"
      type="button"
      class="revision-compact-bar"
      :disabled="locked"
      @click="expanded = true"
    >
      <span class="compact-icon" aria-hidden="true"><i class="aw-icon aw-icon-sparkles" /></span>
      <span class="compact-text">
        <span class="compact-title">What changed this year?</span>
        <span class="compact-hint">
          {{ locked
            ? 'The year is locked. Unlock it to propose score revisions.'
            : 'Describe a change, or attach a strategy or regulatory document, and the assistant proposes score and driver updates for you to review.' }}
        </span>
      </span>
      <span v-if="!locked" class="compact-cta">Describe a change</span>
    </button>

    <template v-else>
      <div class="revision-input-row">
        <div class="revision-prompt">
          <div class="prompt-head">
            <label class="prompt-label">What changed this year?</label>
            <Button
              v-if="!isRunning && activeRun?.status !== 'awaiting_approval'"
              icon="aw-icon aw-icon-chevron-up"
              size="small"
              text
              severity="secondary"
              aria-label="Collapse"
              @click="expanded = false; instruction = ''; selectedDocs = []"
            />
          </div>
          <Textarea
            v-model="instruction"
            rows="2"
            :disabled="locked || submitting || isRunning"
            placeholder="e.g. Branch network grew by 20% (1,482 to 1,818) and headcount rose from 19.8k to 23.8k. Or: Rescore Basel Unit; key staff have left."
          />
        </div>
        <div class="revision-controls">
          <MultiSelect
            v-if="docOptions.length"
            v-model="selectedDocs"
            :options="docOptions"
            option-label="label"
            option-value="value"
            placeholder="Attach documents"
            :disabled="locked || submitting || isRunning"
            class="doc-picker"
          />
          <Button
            label="Propose changes"
            icon="aw-icon aw-icon-sparkles"
            size="small"
            :loading="submitting || isRunning"
            :disabled="locked || !instruction.trim() || isRunning"
            @click="startRevision"
          />
        </div>
      </div>

    <!-- Running indicator -->
    <Message v-if="isRunning" severity="info">
      Evaluating universe against your instruction…
    </Message>

    <!-- Error state -->
    <Message v-else-if="activeRun && activeRun.status === 'failed'" severity="error">
      Revision failed: {{ activeRun.error || 'Model returned an invalid proposal.' }}
      <Button label="Dismiss" size="small" text @click="dismissCompleted" />
    </Message>

    <!-- Proposal Review Screen (§5.2) -->
    <div v-else-if="activeRun && activeRun.status === 'awaiting_approval' && activeRun.preview" class="proposal-review">
      <div class="review-header">
        <div>
          <h3>Proposed changes — review before applying</h3>
          <p v-if="activeRun.preview.summary" class="review-summary">{{ activeRun.preview.summary }}</p>
        </div>
        <div class="review-actions">
          <Button
            label="Reject all"
            size="small"
            severity="secondary"
            outlined
            :loading="deciding"
            @click="decide(false)"
          />
          <Button
            :label="`Apply selected (${acceptedCount})`"
            icon="aw-icon aw-icon-check"
            size="small"
            :loading="deciding"
            :disabled="acceptedCount === 0"
            @click="decide(true)"
          />
        </div>
      </div>

      <Message v-if="activeRun.preview.units_not_seen?.length" severity="warn">
        {{ activeRun.preview.units_not_seen.length }} unit(s) did not fit the context budget and were not seen:
        {{ activeRun.preview.units_not_seen.slice(0, 6).map(u => u.name).join(', ') }}
        <span v-if="activeRun.preview.units_not_seen.length > 6">…</span>
      </Message>

      <!-- Proposed top-down drivers -->
      <div v-if="driverItems.length" class="review-group">
        <h4>Top-down drivers ({{ driverItems.length }})</h4>
        <div v-for="item in driverItems" :key="item.id" class="proposal-item">
          <Checkbox v-model="selectedItemIds[item.id]" binary />
          <div class="proposal-item__body">
            <div class="proposal-item__title">
              <strong>{{ item.spec.driver?.area }}</strong>
              <Tag :value="item.spec.driver?.action || 'add'" severity="info" />
            </div>
            <p v-if="item.spec.driver?.risk_factors" class="item-text">{{ item.spec.driver.risk_factors }}</p>
            <p v-if="item.spec.driver?.assessment" class="item-text muted">{{ item.spec.driver.assessment }}</p>
          </div>
        </div>
      </div>

      <!-- Proposed unit changes with before -> after score, rating & coverage -->
      <div v-if="unitItems.length" class="review-group">
        <h4>Unit score &amp; rationale changes ({{ unitItems.length }})</h4>
        <div v-for="item in unitItems" :key="item.id" class="proposal-item">
          <Checkbox v-model="selectedItemIds[item.id]" binary />
          <div class="proposal-item__body">
            <div class="proposal-item__title">
              <strong>{{ item.spec.unit_change?.name }}</strong>
              <span class="muted">({{ item.spec.unit_change?.business_group || 'Unassigned' }})</span>
              <span class="delta-pill">
                Score {{ item.spec.unit_change?.before.score ?? '—' }} →
                <strong>{{ item.spec.unit_change?.after.score ?? '—' }}</strong>
              </span>
              <span class="delta-pill">
                Rating {{ item.spec.unit_change?.before.final_rating ?? '—' }} →
                <strong>{{ item.spec.unit_change?.after.final_rating ?? '—' }}</strong>
              </span>
              <Tag
                v-if="item.spec.unit_change?.coverage_movement"
                :value="item.spec.unit_change.coverage_movement"
                severity="warn"
              />
            </div>

            <ul v-if="item.spec.unit_change?.factor_changes?.length" class="factor-changes">
              <li v-for="(fc, idx) in item.spec.unit_change.factor_changes" :key="idx">
                <code>{{ fc.factor }}</code>:
                {{ fc.from ?? 'blank' }} → <strong>{{ fc.to }}</strong>
                — {{ fc.reason }}
              </li>
            </ul>
            <p v-if="item.spec.unit_change?.override" class="item-text">
              <strong>Override:</strong> {{ item.spec.unit_change.override }}
              <span v-if="item.spec.unit_change.override_justification" class="muted">
                — {{ item.spec.unit_change.override_justification }}
              </span>
            </p>
            <p v-if="item.spec.unit_change?.rationale" class="item-text muted">
              <strong>Rationale:</strong> {{ item.spec.unit_change.rationale }}
            </p>
          </div>
        </div>
      </div>

      <p v-if="!driverItems.length && !unitItems.length" class="muted">
        The model proposed no changes for this instruction.
      </p>
    </div>

    <!-- Completed banner -->
    <Message
      v-else-if="activeRun && (activeRun.status === 'completed' || activeRun.status === 'completed_with_open_items') && activeRun.committed"
      severity="success"
    >
      Applied {{ activeRun.committed.change_count ?? 0 }} change(s)
      ({{ activeRun.committed.drivers_applied?.length ?? 0 }} driver(s),
      {{ activeRun.committed.units_updated?.length ?? 0 }} unit(s)).
      <Button label="Dismiss" size="small" text @click="dismissCompleted" />
    </Message>
    </template>
  </div>
</template>

<style scoped>
.revision-box {
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
  padding: 0.85rem 1rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.revision-input-row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: flex-end;
}

.revision-prompt {
  flex: 1;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}

.prompt-label {
  font-size: var(--aw-text-xs);
  font-weight: 600;
  color: var(--aw-muted);
}

.revision-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
  align-items: center;
}

.doc-picker {
  max-width: 14rem;
}

.proposal-review {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding-top: 0.75rem;
  border-top: 1px solid var(--aw-border);
}

.review-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 0.75rem;
}

.review-header h3 {
  margin: 0;
  font-size: var(--aw-text-md);
}

.review-summary {
  margin: 0.2rem 0 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-ink-soft);
}

.review-actions {
  display: flex;
  gap: 0.45rem;
}

.review-group {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
}

.review-group h4 {
  margin: 0;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  text-transform: uppercase;
  letter-spacing: 0.03em;
}

.proposal-item {
  display: flex;
  align-items: flex-start;
  gap: 0.6rem;
  padding: 0.55rem 0.7rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
}

.proposal-item__body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.proposal-item__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
  font-size: var(--aw-text-sm);
}

.delta-pill {
  padding: 0.08rem 0.45rem;
  border-radius: 999px;
  border: 1px solid var(--aw-border);
  background: var(--aw-panel);
  font-size: var(--aw-text-xs);
}

.factor-changes {
  margin: 0.15rem 0 0;
  padding-left: 1.1rem;
  font-size: var(--aw-text-xs);
}

.item-text {
  margin: 0;
  font-size: var(--aw-text-xs);
}

.muted {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}

.revision-box--compact {
  padding: 0;
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
}

.revision-compact-bar {
  display: flex;
  align-items: center;
  gap: 0.85rem;
  width: 100%;
  border: none;
  border-radius: inherit;
  background: transparent;
  padding: 0.85rem 1rem;
  text-align: left;
  font: inherit;
  cursor: pointer;
  color: var(--aw-ink);
}

.revision-compact-bar:disabled {
  cursor: default;
}

.revision-box--compact:has(.revision-compact-bar:disabled) {
  border-color: var(--aw-border);
  background: var(--aw-panel);
}

.compact-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 2.25rem;
  height: 2.25rem;
  border-radius: 999px;
  background: var(--aw-panel);
  color: var(--aw-teal);
  font-size: 1.05rem;
}

.revision-compact-bar:disabled .compact-icon {
  background: var(--aw-raised);
  color: var(--aw-muted);
}

.compact-text {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 0.15rem;
}

.compact-title {
  font-weight: 650;
  font-size: var(--aw-text-base);
  color: var(--aw-ink-strong);
}

.compact-hint {
  font-size: var(--aw-text-sm);
  color: var(--aw-ink-soft);
}

.compact-cta {
  flex: none;
  padding: 0.4rem 0.85rem;
  border: 1px solid var(--aw-teal-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-teal);
  font-size: var(--aw-text-sm);
  font-weight: 600;
}

.revision-compact-bar:hover:not(:disabled) .compact-cta {
  border-color: var(--aw-teal);
}

.prompt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
</style>
