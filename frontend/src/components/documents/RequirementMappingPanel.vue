<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { api } from '../../api'
import { TERMINAL_STATUSES } from '../../composables/useAgentRun'
import UiTriageCounts, { type TriageCount } from '../ui/UiTriageCounts.vue'
import UiEmptyState from '../ui/UiEmptyState.vue'
import type {
  AgentRun,
  AuditDocument,
  RequirementMappingRow,
  RequirementMappingSummary,
  RequirementTargetCitation,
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

const VERDICT_ICON: Record<RequirementVerdict, string> = {
  covered: 'aw-icon aw-icon-circle-check',
  partly_covered: 'aw-icon aw-icon-circle-alert',
  not_found: 'aw-icon aw-icon-circle-x',
}

/** The notes say "Not stated" where a requirement names no one; shown in bold
 *  beside the action, a placeholder reads as a role. */
const PLACEHOLDER_ACTOR = /^(not stated|not specified|unspecified|none|n\/a|unknown)\.?$/i
function actorOf(row: RequirementMappingRow): string {
  const actor = (row.actor || '').trim()
  return PLACEHOLDER_ACTOR.test(actor) ? '' : actor
}

function verdictLabel(verdict: RequirementVerdict): string {
  if (verdict === 'covered') return 'Covered'
  if (verdict === 'partly_covered') return 'Partly covered'
  return 'Not found'
}

/* ------------------------------------------------------------- overview */
const judgedTotal = computed(() => activeMapping.value?.judged ?? 0)
function share(count: number): number {
  return judgedTotal.value ? (count / judgedTotal.value) * 100 : 0
}
const coveredShare = computed(() => Math.round(share(activeMapping.value?.counts.covered ?? 0)))
const multipleTargets = computed(() => (activeMapping.value?.target_documents.length ?? 0) > 1)
const targetTitles = computed(() =>
  (activeMapping.value?.target_documents ?? []).map(item => item.title || item.document_id),
)
const updatedLabel = computed(() => {
  const value = activeMapping.value?.updated_at
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
})

/* ------------------------------------------------------------- sections
   Requirements are grouped by the first heading level at which they differ.
   Every requirement of one regulation usually shares the document's title,
   so grouping on the top of the path would put them all in one group. */
const sharedDepth = computed(() => {
  const paths = (activeMapping.value?.rows ?? [])
    .map(row => row.heading_path || [])
    .filter(path => path.length)
  if (!paths.length) return 0
  let depth = 0
  while (paths.every(path => path.length > depth + 1 && path[depth] === paths[0][depth])) depth += 1
  return depth
})

function sectionOf(row: RequirementMappingRow): string {
  const path = row.heading_path || []
  return path[sharedDepth.value] || path[path.length - 1] || 'Other requirements'
}

interface SectionGroup {
  name: string
  rows: RequirementMappingRow[]
  counts: Record<RequirementVerdict, number>
}

function groupRows(rows: RequirementMappingRow[]): SectionGroup[] {
  const groups: SectionGroup[] = []
  const byName = new Map<string, SectionGroup>()
  for (const row of rows) {
    const name = sectionOf(row)
    let group = byName.get(name)
    if (!group) {
      group = { name, rows: [], counts: { covered: 0, partly_covered: 0, not_found: 0 } }
      byName.set(name, group)
      groups.push(group)
    }
    group.rows.push(row)
    group.counts[row.verdict] += 1
  }
  return groups
}

const allSections = computed(() => groupRows(activeMapping.value?.rows ?? []))
const sectionFilter = ref<string | null>(null)
const showSections = ref(false)
function toggleSection(name: string) {
  sectionFilter.value = sectionFilter.value === name ? null : name
}

const triageCounts = computed<TriageCount[]>(() => {
  const counts = activeMapping.value?.counts ?? { covered: 0, partly_covered: 0, not_found: 0 }
  return [
    { key: 'all', label: 'All', value: judgedTotal.value },
    { key: 'not_found', label: 'Not found', value: counts.not_found, tone: 'danger' },
    { key: 'partly_covered', label: 'Partly covered', value: counts.partly_covered, tone: 'warn' },
    { key: 'covered', label: 'Covered', value: counts.covered, tone: 'ok' },
  ]
})
function selectVerdict(key: string) {
  verdictFilter.value = key as 'all' | RequirementVerdict
}

const visibleSections = computed(() =>
  groupRows(
    filteredRows.value.filter(row => !sectionFilter.value || sectionOf(row) === sectionFilter.value),
  ),
)
const visibleCount = computed(() =>
  visibleSections.value.reduce((sum, group) => sum + group.rows.length, 0),
)

/* ------------------------------------------------------------ expansion */
const expanded = ref<Set<string>>(new Set())
function toggleRow(key: string) {
  const next = new Set(expanded.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expanded.value = next
}
const allExpanded = computed(() =>
  visibleCount.value > 0
  && visibleSections.value.every(group => group.rows.every(row => expanded.value.has(row.requirement_key))),
)
function toggleAll() {
  expanded.value = allExpanded.value
    ? new Set()
    : new Set(visibleSections.value.flatMap(group => group.rows.map(row => row.requirement_key)))
}

/** Where a policy clause sits: the id the reasoning cites it by (`[T2]`), its
 *  page and section, and its document only when more than one is mapped — one
 *  name repeated on every clause is noise. */
function clauseLabel(cit: RequirementTargetCitation): string {
  const section = cit.heading_path?.length ? cit.heading_path[cit.heading_path.length - 1] : ''
  const where = `p.${cit.page}${section ? ` · ${section}` : ''}`
  const located = multipleTargets.value ? `${cit.title} · ${where}` : where
  return cit.candidate_id ? `${cit.candidate_id} · ${located}` : located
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
      <div class="req-map-title">
        <h2 class="aw-type-section">Regulation mapping</h2>
        <p v-if="!activeMapping" class="aw-type-meta">
          Each requirement in a regulation's section notes, judged against the clauses retrieved from the policies and procedures you choose.
        </p>
      </div>
      <Button
        label="Back to documents"
        icon="aw-icon aw-icon-arrow-left"
        size="small"
        severity="secondary"
        text
        @click="emit('close')"
      />
    </header>

    <div class="setup">
      <div class="setup-field">
        <span class="aw-label">Regulation</span>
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
      <div class="setup-field setup-targets">
        <span class="aw-label">against</span>
        <div class="target-toggles">
          <button
            v-for="doc in targetCandidates"
            :key="doc.id"
            type="button"
            class="target-toggle"
            :class="{ on: targetDocumentIds.includes(doc.id) }"
            :aria-pressed="targetDocumentIds.includes(doc.id)"
            @click="toggleTarget(doc.id)"
          >
            <i
              :class="targetDocumentIds.includes(doc.id) ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-plus'"
              aria-hidden="true"
            />
            <span>{{ doc.title || doc.source }}</span>
          </button>
          <span v-if="!targetCandidates.length" class="aw-type-meta">
            Import a policy or procedure to map against.
          </span>
        </div>
      </div>
      <div class="setup-actions">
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
          v-tooltip.bottom="'Judge every requirement again against the current documents'"
          @click="startMapping(true)"
        />
      </div>
    </div>

    <div v-if="mappings.length > 1" class="saved">
      <span class="aw-label">Saved mappings</span>
      <button
        v-for="item in mappings"
        :key="item.basis"
        type="button"
        class="saved-tab"
        :class="{ on: activeMapping?.basis === item.basis }"
        @click="selectedBasis = item.basis"
      >
        <span>{{ item.source_title }}</span>
        <span class="aw-figure muted">{{ item.judged }}/{{ item.total_requirements }}</span>
        <span v-if="!item.current" class="tag tag-warn">Out of date</span>
      </button>
    </div>

    <template v-if="activeMapping">
      <section class="overview" aria-label="Coverage overview">
        <div class="overview-row">
          <div class="headline">
            <span class="headline-figure aw-figure">{{ coveredShare }}%</span>
            <span class="headline-words">
              fully covered ·
              <span class="aw-figure">{{ activeMapping.counts.covered }}</span> of
              <span class="aw-figure">{{ judgedTotal }}</span><template v-if="activeMapping.pending">
                · <span class="aw-figure">{{ activeMapping.pending }}</span> to judge</template>
            </span>
          </div>
          <div
            class="coverage-bar"
            role="img"
            :aria-label="`${activeMapping.counts.covered} covered, ${activeMapping.counts.partly_covered} partly covered, ${activeMapping.counts.not_found} not found`"
          >
            <span class="seg seg-ok" :style="{ width: `${share(activeMapping.counts.covered)}%` }" />
            <span class="seg seg-warn" :style="{ width: `${share(activeMapping.counts.partly_covered)}%` }" />
            <span class="seg seg-danger" :style="{ width: `${share(activeMapping.counts.not_found)}%` }" />
          </div>
          <div class="legend">
            <span><i class="dot dot-ok" />Covered <b class="aw-figure">{{ activeMapping.counts.covered }}</b></span>
            <span><i class="dot dot-warn" />Partly <b class="aw-figure">{{ activeMapping.counts.partly_covered }}</b></span>
            <span><i class="dot dot-danger" />Not found <b class="aw-figure">{{ activeMapping.counts.not_found }}</b></span>
          </div>
        </div>
        <div class="overview-meta aw-type-meta">
          <span class="doc-name">{{ activeMapping.source_title }}</span>
          <i class="aw-icon aw-icon-arrow-right" aria-hidden="true" />
          <span class="doc-name">{{ targetTitles.join(', ') }}</span>
          <span :class="['tag', activeMapping.current ? 'tag-ok' : 'tag-warn']">
            {{ activeMapping.current ? 'Current' : 'Out of date' }}
          </span>
          <template v-if="updatedLabel"><span class="sep">·</span>Updated {{ updatedLabel }}</template>
          <template v-if="activeMapping.model"><span class="sep">·</span>{{ activeMapping.model }}</template>
          <span class="meta-spacer" />
          <Button
            v-if="allSections.length > 1"
            :label="showSections ? 'Hide sections' : `By section (${allSections.length})`"
            :icon="showSections ? 'aw-icon aw-icon-chevron-up' : 'aw-icon aw-icon-chevron-down'"
            iconPos="right"
            size="small"
            text
            severity="secondary"
            :aria-expanded="showSections"
            @click="showSections = !showSections"
          />
          <Button
            icon="aw-icon aw-icon-trash-2"
            size="small"
            text
            severity="secondary"
            aria-label="Delete this mapping"
            v-tooltip.bottom="'Delete this mapping'"
            @click="removeMapping(activeMapping.basis)"
          />
        </div>

        <div v-if="showSections && allSections.length > 1" class="sections">
          <button
            v-for="group in allSections"
            :key="group.name"
            type="button"
            class="section-line"
            :class="{ on: sectionFilter === group.name, dim: sectionFilter && sectionFilter !== group.name }"
            :aria-pressed="sectionFilter === group.name"
            @click="toggleSection(group.name)"
          >
            <span class="section-name" :title="group.name">{{ group.name }}</span>
            <span class="mini-bar" aria-hidden="true">
              <span class="seg seg-ok" :style="{ flexGrow: group.counts.covered }" />
              <span class="seg seg-warn" :style="{ flexGrow: group.counts.partly_covered }" />
              <span class="seg seg-danger" :style="{ flexGrow: group.counts.not_found }" />
            </span>
            <span class="section-count aw-figure">{{ group.rows.length }}</span>
          </button>
        </div>
      </section>

      <div class="toolbar">
        <UiTriageCounts :counts="triageCounts" :active="verdictFilter" @select="selectVerdict" />
        <button v-if="sectionFilter" type="button" class="tag tag-filter" @click="sectionFilter = null">
          {{ sectionFilter }}
          <i class="aw-icon aw-icon-x" aria-hidden="true" />
        </button>
        <span class="toolbar-spacer" />
        <Button
          :label="allExpanded ? 'Collapse all' : 'Expand all'"
          :icon="allExpanded ? 'aw-icon aw-icon-chevrons-down-up' : 'aw-icon aw-icon-chevrons-up-down'"
          size="small"
          text
          severity="secondary"
          :disabled="!visibleCount"
          @click="toggleAll"
        />
        <InputText
          v-model="query"
          size="small"
          placeholder="Search requirements, gaps, clauses"
          class="filter-input"
        />
      </div>

      <div class="req-list">
        <section v-for="group in visibleSections" :key="group.name" class="req-group">
          <header class="group-head">
            <span class="group-name">{{ group.name }}</span>
            <span class="group-counts aw-type-meta">
              <span v-if="group.counts.not_found" class="count-danger"><b class="aw-figure">{{ group.counts.not_found }}</b> not found</span>
              <span v-if="group.counts.partly_covered" class="count-warn"><b class="aw-figure">{{ group.counts.partly_covered }}</b> partly</span>
              <span v-if="group.counts.covered" class="count-ok"><b class="aw-figure">{{ group.counts.covered }}</b> covered</span>
            </span>
          </header>

          <article
            v-for="row in group.rows"
            :key="row.requirement_key"
            class="req"
            :data-verdict="row.verdict"
            :class="{ open: expanded.has(row.requirement_key) }"
          >
            <button
              type="button"
              class="req-line"
              :aria-expanded="expanded.has(row.requirement_key)"
              @click="toggleRow(row.requirement_key)"
            >
              <span class="req-index aw-figure">{{ row.requirement_index }}</span>
              <i :class="['verdict-icon', VERDICT_ICON[row.verdict]]" aria-hidden="true" />
              <span class="req-body">
                <span class="req-text">
                  <strong v-if="actorOf(row)">{{ actorOf(row) }}</strong>
                  {{ row.action }}
                </span>
                <span v-if="row.gap && !expanded.has(row.requirement_key)" class="req-gap">
                  {{ row.gap }}
                </span>
              </span>
              <span class="verdict-word">{{ verdictLabel(row.verdict) }}</span>
              <i class="aw-icon aw-icon-chevron-right req-chevron" aria-hidden="true" />
            </button>

            <div v-if="expanded.has(row.requirement_key)" class="req-detail">
              <div class="detail-col">
                <span class="aw-label">Regulation says</span>
                <p v-if="row.timing_or_frequency || row.threshold || row.evidence_expected" class="req-facts">
                  <span v-if="row.timing_or_frequency"><em>When</em> {{ row.timing_or_frequency }}</span>
                  <span v-if="row.threshold"><em>Threshold</em> {{ row.threshold }}</span>
                  <span v-if="row.evidence_expected"><em>Evidence</em> {{ row.evidence_expected }}</span>
                </p>
                <button
                  v-for="cit in row.source_citations"
                  :key="cit.id"
                  type="button"
                  class="quote"
                  @click="emit('open-document', activeMapping.source_document_id, cit.page)"
                >
                  <span class="quote-where aw-figure">p.{{ cit.page }}</span>
                  <span class="quote-text">{{ cit.excerpt }}</span>
                </button>
              </div>
              <div class="detail-col">
                <span class="aw-label">Policy coverage</span>
                <p class="rationale">{{ row.rationale }}</p>
                <p v-if="row.gap" class="gap"><strong>Gap</strong> {{ row.gap }}</p>
                <button
                  v-for="cit in row.target_citations"
                  :key="`${cit.candidate_id}-${cit.document_id}-${cit.page}`"
                  type="button"
                  class="quote quote-target"
                  @click="emit('open-document', cit.document_id, cit.page)"
                >
                  <span class="quote-where">{{ clauseLabel(cit) }}</span>
                  <span class="quote-text">{{ cit.excerpt }}</span>
                </button>
              </div>
            </div>
          </article>
        </section>

        <UiEmptyState
          v-if="!visibleCount"
          compact
          icon="aw-icon aw-icon-search-x"
          title="No requirement matches"
          description="Clear the search, the verdict filter or the section to see more."
        />
      </div>
    </template>

    <UiEmptyState
      v-else-if="loading"
      icon="aw-icon aw-icon-loader-circle"
      title="Loading saved mappings"
    />
    <UiEmptyState
      v-else
      icon="aw-icon aw-icon-scale"
      title="No regulation mapped yet"
      description="Choose a regulation and the policies or procedures to map it against, then Map requirements. Verdicts are kept against the section notes they read, so a repeat costs nothing, and they feed the RCM's criteria."
    />
  </section>
</template>

<style scoped>
.req-map {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-3);
  min-height: 0;
  flex: 1;
  overflow: auto;
  padding: var(--aw-space-4) var(--aw-space-5);
}
.req-map-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aw-space-4);
}
.req-map-title { display: grid; gap: var(--aw-space-1); }
.req-map-title .aw-type-meta { max-width: var(--aw-measure); margin: 0; }

/* --------------------------------------------------------------- setup
   One row: what is mapped against what, and the two actions. Labels sit
   beside their controls rather than over them, so the bar is one control
   high. */
.setup {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aw-space-2) var(--aw-space-3);
  padding: var(--aw-space-2) var(--aw-space-3);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.setup-field { display: flex; align-items: center; gap: var(--aw-space-2); }
.setup-targets { flex: 1; min-width: 16rem; }
.source-select { min-width: 13rem; }
.target-toggles { display: flex; flex-wrap: wrap; gap: var(--aw-space-1) var(--aw-space-2); }
.target-toggle {
  display: inline-flex;
  align-items: center;
  gap: .35rem;
  height: var(--aw-control-height-sm);
  padding: 0 .65rem;
  border: 1px dashed var(--aw-border-strong);
  border-radius: var(--aw-radius-pill);
  background: transparent;
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}
.target-toggle:hover { border-color: var(--aw-accent-line); color: var(--aw-ink); }
.target-toggle.on {
  border-style: solid;
  border-color: var(--aw-accent-line);
  background: var(--aw-accent-soft);
  color: var(--aw-ink-strong);
  font-weight: 600;
}
.setup-actions { display: flex; gap: var(--aw-space-2); margin-left: auto; }

.saved { display: flex; flex-wrap: wrap; align-items: center; gap: var(--aw-space-2); }
.saved-tab {
  display: inline-flex;
  align-items: center;
  gap: .4rem;
  padding: .2rem .6rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}
.saved-tab.on { border-color: var(--aw-accent-line); color: var(--aw-ink-strong); font-weight: 600; }

/* ------------------------------------------------------------ overview
   Two lines: the figure, the bar and the legend; then what was mapped, when,
   and the section breakdown on request. */
.overview {
  display: grid;
  gap: var(--aw-space-2);
  padding: var(--aw-space-3) var(--aw-space-4);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.overview-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aw-space-2) var(--aw-space-5);
}
.headline { display: flex; align-items: baseline; gap: var(--aw-space-2); white-space: nowrap; }
.headline-figure {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-2xl);
  font-weight: 650;
  letter-spacing: -0.02em;
  line-height: 1;
}
.headline-words { color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.coverage-bar {
  display: flex;
  flex: 1;
  min-width: 12rem;
  height: .6rem;
  overflow: hidden;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel-wash);
}
.seg { display: block; height: 100%; min-width: 0; transition: width .3s ease; }
.seg-ok { background: var(--aw-ok); }
.seg-warn { background: var(--aw-warn); }
.seg-danger { background: var(--aw-danger); }
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aw-space-3);
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-sm);
  white-space: nowrap;
}
.legend span { display: inline-flex; align-items: center; gap: .35rem; }
.legend b { color: var(--aw-ink-strong); }
.dot { display: inline-block; width: .55rem; height: .55rem; border-radius: 50%; }
.dot-ok { background: var(--aw-ok); }
.dot-warn { background: var(--aw-warn); }
.dot-danger { background: var(--aw-danger); }
.overview-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .4rem;
  margin: 0;
}
.overview-meta .doc-name { color: var(--aw-ink); font-weight: 600; }
.overview-meta .sep { color: var(--aw-border-strong); }
.meta-spacer { flex: 1; }

.tag {
  display: inline-flex;
  align-items: center;
  gap: .3rem;
  padding: .05rem .5rem;
  border: 1px solid transparent;
  border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.tag-ok { border-color: var(--aw-ok-line); background: var(--aw-ok-soft); color: var(--aw-ok); }
.tag-warn { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.tag-filter {
  border-color: var(--aw-accent-line);
  background: var(--aw-accent-soft);
  color: var(--aw-ink-strong);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}

.sections {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(19rem, 1fr));
  gap: .1rem var(--aw-space-4);
  max-height: 11rem;
  overflow: auto;
  padding-top: var(--aw-space-2);
  border-top: 1px solid var(--aw-border);
}
.section-line {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 4.5rem 1.5rem;
  align-items: center;
  gap: var(--aw-space-2);
  padding: .2rem .4rem;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  text-align: left;
  cursor: pointer;
}
.section-line:hover { background: var(--aw-panel-wash); }
.section-line.on { background: var(--aw-accent-soft); }
.section-line.dim { opacity: .55; }
.section-name { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.mini-bar {
  display: flex;
  height: .4rem;
  overflow: hidden;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel-wash);
}
.section-count { color: var(--aw-muted); text-align: right; }

/* ------------------------------------------------------------- toolbar */
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--aw-space-2); }
.toolbar-spacer { flex: 1; }
.filter-input { width: 16rem; }

/* -------------------------------------------------------- requirements */
.req-list { display: grid; gap: var(--aw-space-4); }
.req-group {
  overflow: hidden;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-raised);
}
.group-head {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--aw-space-3);
  padding: .55rem var(--aw-space-4);
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-panel);
}
.group-name { color: var(--aw-ink-strong); font-weight: 600; }
.group-counts { display: flex; gap: var(--aw-space-3); }
.count-ok b { color: var(--aw-ok); }
.count-warn b { color: var(--aw-warn-ink); }
.count-danger b { color: var(--aw-danger-ink); }

.req { border-bottom: 1px solid var(--aw-border); }
.req:last-child { border-bottom: 0; }
.req-line {
  display: grid;
  grid-template-columns: 2rem 1.1rem minmax(0, 1fr) auto 1rem;
  align-items: start;
  gap: var(--aw-space-3);
  width: 100%;
  padding: .65rem var(--aw-space-4);
  border: 0;
  background: transparent;
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.req-line:hover,
.req.open .req-line { background: var(--aw-panel-wash); }
.req-index { padding-top: .1rem; color: var(--aw-muted); font-size: var(--aw-text-sm); }
.verdict-icon { margin-top: .2rem; }
.req[data-verdict='covered'] .verdict-icon { color: var(--aw-ok); }
.req[data-verdict='partly_covered'] .verdict-icon { color: var(--aw-warn); }
.req[data-verdict='not_found'] .verdict-icon { color: var(--aw-danger); }
.req-body { display: grid; gap: .2rem; min-width: 0; }
.req-text { line-height: 1.45; }
.req-text strong { margin-right: .25rem; color: var(--aw-ink-strong); }
.req-gap {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  line-clamp: 1;
  color: var(--aw-warn-ink);
  font-size: var(--aw-text-sm);
}
.req[data-verdict='not_found'] .req-gap { color: var(--aw-danger-ink); }
.verdict-word { padding-top: .1rem; color: var(--aw-muted); font-size: var(--aw-text-sm); white-space: nowrap; }
.req-chevron { margin-top: .25rem; color: var(--aw-muted); transition: transform .15s ease; }
.req.open .req-chevron { transform: rotate(90deg); }

.req-detail {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aw-space-5);
  padding: var(--aw-space-2) var(--aw-space-4) var(--aw-space-4) calc(var(--aw-space-4) + 3.1rem + 2 * var(--aw-space-3));
  background: var(--aw-panel-wash);
}
.detail-col { display: grid; gap: var(--aw-space-2); align-content: start; min-width: 0; }
.req-facts {
  display: flex;
  flex-wrap: wrap;
  gap: .3rem var(--aw-space-3);
  margin: 0;
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
}
.req-facts em { margin-right: .25rem; color: var(--aw-muted); font-style: normal; }
.rationale { margin: 0; color: var(--aw-ink); line-height: 1.5; }
.gap { margin: 0; color: var(--aw-warn-ink); line-height: 1.5; }
.gap strong { margin-right: .3rem; }
.req[data-verdict='not_found'] .gap { color: var(--aw-danger-ink); }

.quote {
  display: grid;
  gap: .2rem;
  width: 100%;
  padding: .5rem .7rem;
  border: 0;
  border-left: 3px solid var(--aw-border-strong);
  border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0;
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.quote:hover { border-left-color: var(--aw-accent); }
.quote-target { border-left-color: var(--aw-accent-line); }
.quote-where { color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.quote-text {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 4;
  line-clamp: 4;
  font-size: var(--aw-text-sm);
  line-height: 1.5;
}

.muted { color: var(--aw-muted); }

@media (max-width: 1000px) {
  .req-detail { grid-template-columns: 1fr; padding-left: var(--aw-space-4); }
}
</style>
