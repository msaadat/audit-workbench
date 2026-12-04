<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { api } from '../../api'
import { TERMINAL_STATUSES } from '../../composables/useAgentRun'
import type {
  AgentRun,
  AuditDocument,
  RequirementMappingRow,
  RequirementMappingSummary,
  RequirementVerdict,
} from '../../types'

const props = defineProps<{
  workspaceId: string
  documents: AuditDocument[]
  launchMode?: 'auto' | 'permission'
}>()

const emit = defineEmits<{
  'open-document': [documentId: string, page: number]
  'run-started': [run: AgentRun]
  close: []
}>()

const toast = useToast()

const mappings = ref<RequirementMappingSummary[]>([])
const selectedBasis = ref('')
const sourceDocumentId = ref('')
const targetDocumentIds = ref<string[]>([])
const verdictFilter = ref<'all' | RequirementVerdict>('all')
const query = ref('')
const loading = ref(false)
const running = ref(false)
const activeRunId = ref<string | null>(null)
let pollTimer: number | null = null

const EVIDENCE_CATEGORIES = new Set(['evidence', 'voucher', 'transaction_evidence'])

const proseDocuments = computed(() =>
  props.documents.filter(doc => !EVIDENCE_CATEGORIES.has(String(doc.category || '').toLowerCase())),
)

const sourceOptions = computed(() =>
  props.documents.map(doc => ({
    label: doc.title || doc.source || doc.id,
    value: doc.id,
    category: doc.category || '',
  })),
)

const targetCandidates = computed(() =>
  proseDocuments.value.filter(doc => doc.id !== sourceDocumentId.value),
)

const activeMapping = computed<RequirementMappingSummary | null>(() => {
  if (!mappings.value.length) return null
  return mappings.value.find(item => item.basis === selectedBasis.value) ?? mappings.value[0]
})

const filteredRows = computed<RequirementMappingRow[]>(() => {
  const rows = activeMapping.value?.rows ?? []
  const q = query.value.trim().toLowerCase()
  return rows.filter(row => {
    if (verdictFilter.value !== 'all' && row.verdict !== verdictFilter.value) return false
    if (!q) return true
    const haystack = [
      row.actor,
      row.action,
      row.rationale,
      row.gap,
      ...(row.heading_path || []),
      ...(row.target_citations || []).map(c => `${c.title} ${c.excerpt}`),
    ]
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
})

function initDefaults() {
  if (!sourceDocumentId.value) {
    const reg = props.documents.find(d => String(d.category || '').toLowerCase() === 'regulation')
    sourceDocumentId.value = reg?.id || proseDocuments.value[0]?.id || props.documents[0]?.id || ''
  }
  if (!targetDocumentIds.value.length && sourceDocumentId.value) {
    targetDocumentIds.value = proseDocuments.value
      .filter(d => d.id !== sourceDocumentId.value)
      .map(d => d.id)
  }
}

function toggleTarget(docId: string) {
  if (targetDocumentIds.value.includes(docId)) {
    targetDocumentIds.value = targetDocumentIds.value.filter(id => id !== docId)
  } else {
    targetDocumentIds.value = [...targetDocumentIds.value, docId]
  }
}

watch(sourceDocumentId, (nextId) => {
  targetDocumentIds.value = targetDocumentIds.value.filter(id => id !== nextId)
  if (!targetDocumentIds.value.length) {
    targetDocumentIds.value = proseDocuments.value
      .filter(d => d.id !== nextId)
      .map(d => d.id)
  }
})

watch(() => props.documents, initDefaults, { immediate: true })

async function loadMappings() {
  loading.value = true
  try {
    const data = await api.get<{ items: RequirementMappingSummary[] }>(
      `/api/workspaces/${props.workspaceId}/documents/requirement-mappings?include_rows=true`,
    )
    mappings.value = data.items || []
    if (mappings.value.length && !mappings.value.some(m => m.basis === selectedBasis.value)) {
      selectedBasis.value = mappings.value[0].basis
      sourceDocumentId.value = mappings.value[0].source_document_id
      targetDocumentIds.value = [...mappings.value[0].target_document_ids]
    }
  } catch (error) {
    toast.add({
      severity: 'error',
      summary: 'Could not load requirement mappings',
      detail: String(error),
      life: 4000,
    })
  } finally {
    loading.value = false
  }
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

async function pollRun(runId: string) {
  try {
    const run = await api.get<AgentRun>(
      `/api/workspaces/${props.workspaceId}/agent/runs/${runId}`,
    )
    await loadMappings()
    if ([...TERMINAL_STATUSES, 'paused', 'interrupted'].includes(run.status)) {
      stopPolling()
      running.value = false
      activeRunId.value = null
      if (run.status === 'failed') {
        toast.add({
          severity: 'error',
          summary: 'Requirement mapping failed',
          detail: run.error || 'One or more requirements failed to map.',
          life: 5000,
        })
      } else {
        toast.add({
          severity: 'success',
          summary: 'Requirement mapping updated',
          life: 3000,
        })
      }
    }
  } catch {
    stopPolling()
    running.value = false
    activeRunId.value = null
  }
}

async function startMapping(force = false) {
  if (!sourceDocumentId.value || !targetDocumentIds.value.length) {
    toast.add({
      severity: 'warn',
      summary: 'Select source and target documents',
      detail: 'Choose one regulation document and at least one policy or procedure document.',
      life: 3500,
    })
    return
  }
  running.value = true
  try {
    const run = await api.post<AgentRun>(
      `/api/workspaces/${props.workspaceId}/documents/requirement-mappings/runs`,
      {
        source_document_id: sourceDocumentId.value,
        target_document_ids: targetDocumentIds.value,
        force,
        mode: props.launchMode || 'auto',
      },
    )
    activeRunId.value = run.id
    emit('run-started', run)
    stopPolling()
    pollTimer = window.setInterval(() => void pollRun(run.id), 1500)
    await pollRun(run.id)
  } catch (error) {
    running.value = false
    toast.add({
      severity: 'error',
      summary: 'Requirement mapping unavailable',
      detail: String(error),
      life: 5000,
    })
  }
}

async function removeMapping(basis: string) {
  try {
    await api.del(`/api/workspaces/${props.workspaceId}/documents/requirement-mappings/${basis}`)
    if (selectedBasis.value === basis) selectedBasis.value = ''
    await loadMappings()
    toast.add({ severity: 'info', summary: 'Mapping removed', life: 2200 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Delete failed', detail: String(error), life: 4000 })
  }
}

function verdictLabel(verdict: RequirementVerdict): string {
  if (verdict === 'covered') return 'Covered'
  if (verdict === 'partly_covered') return 'Partly covered'
  return 'Not found'
}

onMounted(() => {
  initDefaults()
  void loadMappings()
})

onUnmounted(stopPolling)
</script>

<template>
  <section class="req-map">
    <header class="req-map-head">
      <div>
        <h2>Regulation → Policy → Procedure Mapping</h2>
        <p class="req-map-sub">
          Compares every requirement extracted from the regulation's section notes against candidate clauses in your selected policy and procedure documents.
        </p>
      </div>
      <div class="req-map-head-actions">
        <Button
          label="Back to documents"
          icon="aw-icon aw-icon-arrow-left"
          size="small"
          severity="secondary"
          outlined
          @click="emit('close')"
        />
      </div>
    </header>

    <div class="req-map-controls">
      <div class="control-group">
        <label class="control-label">Source regulation</label>
        <Select
          v-model="sourceDocumentId"
          :options="sourceOptions"
          optionLabel="label"
          optionValue="value"
          placeholder="Select regulation"
          size="small"
          class="source-select"
        />
      </div>

      <div class="control-group targets-group">
        <label class="control-label">Target policy / procedure documents</label>
        <div class="target-chips">
          <button
            v-for="doc in targetCandidates"
            :key="doc.id"
            type="button"
            class="target-chip"
            :class="{ active: targetDocumentIds.includes(doc.id) }"
            @click="toggleTarget(doc.id)"
          >
            <i
              :class="targetDocumentIds.includes(doc.id) ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-plus'"
              aria-hidden="true"
            />
            <span>{{ doc.title || doc.source }}</span>
          </button>
          <span v-if="!targetCandidates.length" class="muted">
            Import at least one policy or procedure document to map against.
          </span>
        </div>
      </div>

      <div class="run-actions">
        <Button
          :label="running ? 'Mapping…' : 'Map requirements'"
          :icon="running ? 'aw-icon aw-icon-spin aw-icon-loader-circle' : 'aw-icon aw-icon-play'"
          size="small"
          :disabled="running || !sourceDocumentId || !targetDocumentIds.length"
          @click="startMapping(false)"
        />
        <Button
          v-if="activeMapping"
          label="Re-map"
          icon="aw-icon aw-icon-refresh-cw"
          size="small"
          severity="secondary"
          outlined
          :disabled="running"
          v-tooltip.bottom="'Re-evaluate all requirements against current documents'"
          @click="startMapping(true)"
        />
      </div>
    </div>

    <div v-if="mappings.length > 1" class="saved-bar">
      <span class="control-label">Saved mappings</span>
      <div class="saved-tabs">
        <button
          v-for="item in mappings"
          :key="item.basis"
          type="button"
          class="saved-tab"
          :class="{ active: activeMapping?.basis === item.basis }"
          @click="selectedBasis = item.basis"
        >
          <span>{{ item.source_title }}</span>
          <span class="muted">({{ item.judged }}/{{ item.total_requirements }})</span>
          <span v-if="!item.current" class="stale-badge">Stale</span>
        </button>
      </div>
    </div>

    <template v-if="activeMapping">
      <div class="summary-bar">
        <div class="summary-metrics">
          <button
            type="button"
            class="metric-pill"
            :class="{ active: verdictFilter === 'all' }"
            @click="verdictFilter = 'all'"
          >
            All <b class="aw-figure">{{ activeMapping.judged }}</b>
            <span v-if="activeMapping.pending" class="muted"> / {{ activeMapping.total_requirements }}</span>
          </button>
          <button
            type="button"
            class="metric-pill"
            data-verdict="not_found"
            :class="{ active: verdictFilter === 'not_found' }"
            @click="verdictFilter = 'not_found'"
          >
            Not found <b class="aw-figure">{{ activeMapping.counts.not_found }}</b>
          </button>
          <button
            type="button"
            class="metric-pill"
            data-verdict="partly_covered"
            :class="{ active: verdictFilter === 'partly_covered' }"
            @click="verdictFilter = 'partly_covered'"
          >
            Partly covered <b class="aw-figure">{{ activeMapping.counts.partly_covered }}</b>
          </button>
          <button
            type="button"
            class="metric-pill"
            data-verdict="covered"
            :class="{ active: verdictFilter === 'covered' }"
            @click="verdictFilter = 'covered'"
          >
            Covered <b class="aw-figure">{{ activeMapping.counts.covered }}</b>
          </button>
          <span class="status-tag" :data-current="activeMapping.current">
            {{ activeMapping.current ? 'Current' : 'Stale' }}
          </span>
        </div>
        <div class="summary-tools">
          <InputText
            v-model="query"
            size="small"
            placeholder="Filter requirements, gaps, citations…"
            class="filter-input"
          />
          <Button
            icon="aw-icon aw-icon-trash-2"
            size="small"
            text
            severity="secondary"
            aria-label="Delete mapping"
            v-tooltip.bottom="'Delete saved mapping'"
            @click="removeMapping(activeMapping.basis)"
          />
        </div>
      </div>

      <div class="table-wrap">
        <table class="req-table">
          <thead>
            <tr>
              <th class="col-idx">#</th>
              <th class="col-req">Regulatory requirement</th>
              <th class="col-verdict">Verdict</th>
              <th class="col-cov">Policy &amp; procedure coverage</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in filteredRows" :key="row.requirement_key">
              <td class="col-idx aw-figure">{{ row.requirement_index }}</td>
              <td class="col-req">
                <div v-if="row.heading_path?.length" class="req-path">
                  {{ row.heading_path.join(' › ') }}
                </div>
                <div class="req-action">
                  <strong v-if="row.actor">{{ row.actor }}:</strong> {{ row.action }}
                </div>
                <div
                  v-if="row.timing_or_frequency || row.threshold || row.evidence_expected"
                  class="req-meta"
                >
                  <span v-if="row.timing_or_frequency">Timing: {{ row.timing_or_frequency }}</span>
                  <span v-if="row.threshold">Threshold: {{ row.threshold }}</span>
                  <span v-if="row.evidence_expected">Evidence: {{ row.evidence_expected }}</span>
                </div>
                <div v-if="row.source_citations?.length" class="cite-row">
                  <button
                    v-for="cit in row.source_citations"
                    :key="cit.id"
                    type="button"
                    class="cite-chip"
                    :title="cit.excerpt"
                    @click="emit('open-document', activeMapping.source_document_id, cit.page)"
                  >
                    {{ activeMapping.source_title }} · p.{{ cit.page }}
                  </button>
                </div>
              </td>
              <td class="col-verdict">
                <span class="verdict-pill" :data-verdict="row.verdict">
                  {{ verdictLabel(row.verdict) }}
                </span>
              </td>
              <td class="col-cov">
                <p class="rationale">{{ row.rationale }}</p>
                <p v-if="row.gap" class="gap-note"><strong>Gap:</strong> {{ row.gap }}</p>
                <div v-if="row.target_citations?.length" class="cite-row">
                  <button
                    v-for="cit in row.target_citations"
                    :key="`${cit.candidate_id}-${cit.document_id}-${cit.page}`"
                    type="button"
                    class="cite-chip target"
                    :title="cit.excerpt"
                    @click="emit('open-document', cit.document_id, cit.page)"
                  >
                    {{ cit.title }} · p.{{ cit.page }}<template v-if="cit.heading_path?.length"> ({{ cit.heading_path[cit.heading_path.length - 1] }})</template>
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="!filteredRows.length">
              <td colspan="4" class="empty-row">
                No mapped requirements match the current filter.
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <div v-else class="req-map-empty">
      <p v-if="loading">Loading saved requirement mappings…</p>
      <template v-else>
        <p><strong>No requirement mapping yet.</strong></p>
        <p class="muted">
          Choose a source regulation and one or more policy or procedure documents above, then click <strong>Map requirements</strong>. Results are cached on disk against section-note hashes and automatically feed RCM criteria.
        </p>
      </template>
    </div>
  </section>
</template>

<style scoped>
.req-map {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
  min-height: 0;
  flex: 1;
  overflow: auto;
}
.req-map-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.req-map-head h2 {
  margin: 0 0 4px;
  font-size: 16px;
  font-weight: 600;
}
.req-map-sub {
  margin: 0;
  font-size: 13px;
  color: var(--aw-text-muted, #64748b);
}
.req-map-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 14px;
  padding: 12px 14px;
  border: 1px solid var(--aw-border, #e2e8f0);
  border-radius: 8px;
  background: var(--aw-surface-subtle, #f8fafc);
}
.control-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.targets-group {
  flex: 1;
  min-width: 240px;
}
.control-label {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--aw-text-muted, #64748b);
}
.source-select {
  min-width: 240px;
}
.target-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.target-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 999px;
  border: 1px solid var(--aw-border, #cbd5e1);
  background: var(--aw-surface, #fff);
  color: inherit;
  cursor: pointer;
}
.target-chip.active {
  border-color: var(--aw-accent, #2563eb);
  background: color-mix(in srgb, var(--aw-accent, #2563eb) 10%, transparent);
  font-weight: 500;
}
.run-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.saved-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.saved-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.saved-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 6px;
  border: 1px solid var(--aw-border, #e2e8f0);
  background: transparent;
  cursor: pointer;
}
.saved-tab.active {
  border-color: var(--aw-accent, #2563eb);
  font-weight: 600;
}
.stale-badge {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  background: #fef3c7;
  color: #92400e;
}
.summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.summary-metrics {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.metric-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 999px;
  border: 1px solid var(--aw-border, #e2e8f0);
  background: var(--aw-surface, #fff);
  cursor: pointer;
}
.metric-pill.active {
  border-color: var(--aw-accent, #2563eb);
  font-weight: 600;
}
.status-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
}
.status-tag[data-current='false'] {
  background: #fef3c7;
  color: #92400e;
}
.summary-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}
.filter-input {
  width: 240px;
}
.table-wrap {
  border: 1px solid var(--aw-border, #e2e8f0);
  border-radius: 8px;
  overflow: auto;
}
.req-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.req-table th {
  text-align: left;
  padding: 8px 10px;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--aw-text-muted, #64748b);
  border-bottom: 1px solid var(--aw-border, #e2e8f0);
  background: var(--aw-surface-subtle, #f8fafc);
}
.req-table td {
  padding: 10px;
  vertical-align: top;
  border-bottom: 1px solid var(--aw-border, #f1f5f9);
}
.col-idx {
  width: 40px;
  color: var(--aw-text-muted, #64748b);
}
.col-req {
  width: 42%;
}
.col-verdict {
  width: 120px;
  white-space: nowrap;
}
.req-path {
  font-size: 11px;
  color: var(--aw-text-muted, #64748b);
  margin-bottom: 3px;
}
.req-action {
  line-height: 1.45;
}
.req-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--aw-text-muted, #64748b);
}
.verdict-pill {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}
.verdict-pill[data-verdict='covered'] {
  background: #dcfce7;
  color: #166534;
}
.verdict-pill[data-verdict='partly_covered'] {
  background: #fef3c7;
  color: #92400e;
}
.verdict-pill[data-verdict='not_found'] {
  background: #fee2e2;
  color: #991b1b;
}
.rationale {
  margin: 0 0 6px;
  line-height: 1.45;
}
.gap-note {
  margin: 0 0 6px;
  font-size: 12px;
  color: #92400e;
}
.cite-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 6px;
}
.cite-chip {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 4px;
  border: 1px solid var(--aw-border, #cbd5e1);
  background: var(--aw-surface-subtle, #f8fafc);
  color: inherit;
  cursor: pointer;
}
.cite-chip.target {
  border-color: color-mix(in srgb, var(--aw-accent, #2563eb) 35%, transparent);
}
.cite-chip:hover {
  border-color: var(--aw-accent, #2563eb);
}
.empty-row,
.req-map-empty {
  text-align: center;
  padding: 32px 16px;
  color: var(--aw-text-muted, #64748b);
}
.muted {
  color: var(--aw-text-muted, #64748b);
}
</style>
