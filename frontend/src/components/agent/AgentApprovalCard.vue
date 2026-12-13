<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import Button from 'primevue/button'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { clearDecision, decisionDraft } from '../../composables/useAssistantChat'
import type { AgentApproval, AgentDecision } from '../../types'
import { diffLines, type DiffLine } from './textDiff'

// One editable approval batch. Every item starts approved (the agent only
// proposes what passed local validation); the auditor can reject items, request
// changes with feedback, or open an item's exact spec to edit as JSON.
const props = defineProps<{ approval: AgentApproval; busy: boolean; runId?: string; workspaceId?: string; hideFeedback?: boolean }>()
const emit = defineEmits<{ decide: [AgentDecision[]]; feedback: [string] }>()

const kindLabel: Record<string, string> = {
  join: 'Proposed joins',
  rules: 'Proposed validation rules',
  tests: 'Suggested tests',
  context: 'Planning context updates',
  apm: 'Audit planning memorandum',
  rcm: 'Risk and control matrix',
  rcm_revision: 'Matrix revision',
  apm_revision: 'Memorandum revision',
  work_program: 'Audit program',
  risk_revision: 'Risk assessment revision',
}

// A revision proposes one decision per item. The decision is the headline,
// so it is drawn as a tag beside the title rather than buried in the spec.
const decisionLabel: Record<string, string> = {
  revise: 'Revise',
  merge: 'Merge',
  retire: 'Retire',
  add: 'Add',
}

// Fields a revision item carries that the summary grid must not dump: section
// bodies run to pages, and the change list is drawn as its own diff below.
const REVISION_DETAIL_KEYS = new Set(['markdown', 'before', 'before_fields', 'changes', 'row', 'reason', 'decision'])

interface ItemState {
  action: 'approve' | 'reject'
  editing: boolean
  draft: string
  error: string | null
  original: string
  committed: Record<string, unknown> | null
}

const key = props.workspaceId && props.runId ? JSON.stringify([props.workspaceId, props.runId, 'batch', props.approval.id]) : ''
const { items, feedbackOpen, feedbackNote } = decisionDraft(key, () => ({
  items: reactive<Record<string, ItemState>>({}),
  feedbackOpen: ref(false),
  feedbackNote: ref(''),
}))
watch(() => props.approval, approval => {
  if (approval.status !== 'pending') clearDecision(key)
  const ids = new Set(approval.items.map(item => item.id))
  for (const id of Object.keys(items)) if (!ids.has(id)) delete items[id]
  for (const item of approval.items) {
    const original = JSON.stringify(item.spec, null, 2)
    if (items[item.id]?.original === original) continue
    items[item.id] = {
      action: 'approve', editing: false, draft: original, error: null, original, committed: null,
    }
  }
}, { immediate: true, deep: true })
const displayed = computed(() => props.approval.items.map(item => ({
  ...item, spec: items[item.id]?.committed ?? item.spec,
})))
const editing = computed(() => Object.values(items).some(state => state.editing))
const summary = computed(() => {
  const states = Object.values(items)
  const rejected = states.filter(s => s.action === 'reject').length
  const edited = states.filter(s => s.action === 'approve' && s.committed).length
  return [`${states.length - rejected - edited} approve`, `${edited} edited`, `${rejected} reject`].join(' · ')
})
function discard(id: string) {
  const state = items[id]
  state.draft = state.committed ? JSON.stringify(state.committed, null, 2) : state.original
  state.editing = false
  state.error = null
}
const submitting = ref(false)
// Reset the local loading state when the parent's busy flag clears, so a
// failed decide call doesn't leave the Apply button spinning forever.
watch(() => props.busy, (value) => { if (!value) submitting.value = false })

const resolved = computed(() => props.approval.status !== 'pending')
const resolvedSummary = computed(() => {
  const counts = { approved: 0, rejected: 0, edited: 0 }
  for (const item of props.approval.items) {
    if (item.decision && item.decision in counts) counts[item.decision as keyof typeof counts] += 1
  }
  const parts = Object.entries(counts).filter(([, value]) => value > 0).map(([key, value]) => `${value} ${key}`)
  return parts.length ? parts.join(', ') : 'Resolved'
})

function toggle(itemId: string) {
  const state = items[itemId]
  state.action = state.action === 'approve' ? 'reject' : 'approve'
}

function commitEdit(itemId: string) {
  const state = items[itemId]
  try {
    const value = JSON.parse(state.draft)
    if (!value || typeof value !== 'object' || Array.isArray(value) || !Object.keys(value).length) {
      throw new Error('Enter a non-empty object.')
    }
    state.committed = JSON.stringify(value, null, 2) === state.original ? null : value
    state.error = null
    state.editing = false
    state.action = 'approve'
  } catch (error) {
    state.error = `Not valid JSON: ${error}`
  }
}

function apply() {
  if (editing.value || submitting.value || props.busy || feedbackOpen.value) return
  const decisions: AgentDecision[] = props.approval.items.map((item) => {
    const state = items[item.id]
    if (state.action === 'reject') return { item_id: item.id, action: 'reject' }
    if (state.committed)
      return { item_id: item.id, action: 'edit', spec: state.committed }
    return { item_id: item.id, action: 'approve' }
  })
  submitting.value = true
  emit('decide', decisions)
}

function submitFeedback() {
  const note = feedbackNote.value.trim()
  if (!note) return
  const decisions: AgentDecision[] = props.approval.items.map((item) => ({
    item_id: item.id,
    action: 'reject',
  }))
  const kind = kindLabel[props.approval.kind] ?? props.approval.kind
  const titles = props.approval.items.map(item => item.title).filter(Boolean)
  const titleSummary = titles.length > 3
    ? `${titles.slice(0, 3).join(', ')} (+${titles.length - 3} more)`
    : titles.join(', ')
  const contextParts = [
    `Changes requested on ${kind}`,
    props.runId ? `run ${props.runId}` : '',
    titleSummary,
  ].filter(Boolean)
  submitting.value = true
  emit('decide', decisions)
  emit('feedback', `[${contextParts.join(' · ')}]: ${note}`)
}

function revisionKind(): boolean {
  return props.approval.kind === 'rcm_revision' || props.approval.kind === 'apm_revision'
}

interface RiskDriverSpec {
  action?: string
  area?: string
  risk_factors?: string
  assessment?: string
  impacted_units?: Array<{ unit_id?: string; unit_name?: string | null; impact?: string }>
}

interface RiskUnitChangeSpec {
  unit_id?: string
  name?: string
  business_group?: string
  before?: { score?: number | null; final_rating?: string | null; coverage?: string }
  after?: { score?: number | null; final_rating?: string | null; coverage?: string }
  coverage_movement?: string | null
  factor_changes?: Array<{ factor: string; factor_name?: string; from?: number | null; to: number; reason?: string }>
  override?: string | null
  override_justification?: string
  rationale?: string
}

function isRiskRevision(): boolean {
  return props.approval.kind === 'risk_revision'
}

function riskDriver(spec: Record<string, unknown>): RiskDriverSpec | null {
  if (!isRiskRevision() || spec.kind !== 'driver') return null
  const drv = spec.driver
  return drv && typeof drv === 'object' ? (drv as RiskDriverSpec) : null
}

function riskUnitChange(spec: Record<string, unknown>): RiskUnitChangeSpec | null {
  if (!isRiskRevision() || spec.kind !== 'unit_change') return null
  const uc = spec.unit_change
  return uc && typeof uc === 'object' ? (uc as RiskUnitChangeSpec) : null
}

// The fields a revise decision rewrites, or an added row's fields, paired with
// any prior field value so the auditor reads a before -> after diff.
function revisionChanges(spec: Record<string, unknown>): Array<{ label: string; before?: string; value: string }> {
  const source = (spec.changes ?? spec.row) as Record<string, unknown> | undefined
  const beforeFields = (spec.before_fields && typeof spec.before_fields === 'object'
    ? spec.before_fields
    : {}) as Record<string, unknown>
  if (!source || typeof source !== 'object') return []
  return Object.entries(source)
    .filter(([key, value]) => key !== 'control_attributes' && typeof value === 'string' && value)
    .map(([key, value]) => {
      const prev = typeof beforeFields[key] === 'string' && beforeFields[key] !== value
        ? String(beforeFields[key])
        : undefined
      return { label: key.replaceAll('_', ' '), before: prev, value: String(value) }
    })
}

function sectionDiff(spec: Record<string, unknown>): DiffLine[] {
  if (props.approval.kind !== 'apm_revision') return []
  if (typeof spec.before !== 'string' || typeof spec.markdown !== 'string') return []
  if (!spec.before.trim()) return []
  return diffLines(spec.before, spec.markdown)
}

function codePreview(spec: Record<string, unknown>): string {
  if (typeof spec.code === 'string' && spec.code.trim()) return spec.code
  const nested = spec.spec as Record<string, unknown> | undefined
  if (nested && typeof nested.code === 'string' && nested.code.trim()) return nested.code
  return ''
}

function readableSpec(spec: Record<string, unknown>): Array<{ label: string; value: string }> {
  if (isRiskRevision() && (spec.kind === 'driver' || spec.kind === 'unit_change')) return []
  return Object.entries(spec)
    .filter(([key]) => !revisionKind() || !REVISION_DETAIL_KEYS.has(key))
    .filter(([, value]) => value === null || ['string', 'number', 'boolean'].includes(typeof value) || (Array.isArray(value) && value.every(item => ['string', 'number'].includes(typeof item))))
    .slice(0, 6)
    .map(([key, value]) => ({
      label: key.replaceAll('_', ' '),
      value: Array.isArray(value) ? value.join(', ') : value === null ? 'Not set' : String(value),
    }))
}
</script>

<template>
  <div class="approval" :class="{ resolved }">
    <div class="head">
      <i :class="resolved ? 'aw-icon aw-icon-circle-check' : 'aw-icon aw-icon-circle-pause'" />
      <strong>{{ kindLabel[approval.kind] ?? approval.kind }}</strong>
      <span class="grow" />
      <Tag v-if="!resolved" :value="`${approval.items.length}`" severity="warn" />
    </div>

    <template v-if="resolved">
      <p class="hint">{{ resolvedSummary }}</p>
      <ul class="decided">
        <li v-for="item in approval.items" :key="item.id">
          <i :class="item.decision === 'rejected' ? 'aw-icon aw-icon-x' : 'aw-icon aw-icon-check'" />
          {{ item.title }}
        </li>
      </ul>
    </template>

    <template v-else>
    <div
      v-for="item in displayed"
      :key="item.id"
      class="item"
      :class="{ rejected: items[item.id].action === 'reject' }"
    >
      <div class="item-head">
        <Tag
          v-if="revisionKind() && decisionLabel[String(item.spec.decision)]"
          :value="decisionLabel[String(item.spec.decision)]"
          severity="secondary"
        />
        <span class="item-title">{{ item.title }}</span>
        <span class="grow" />
        <Button
          :icon="items[item.id].action === 'approve' ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-x'"
          :severity="items[item.id].action === 'approve' ? 'success' : 'danger'"
          :label="items[item.id].action === 'approve' ? 'Approve' : 'Rejected'"
          size="small"
          text
          :disabled="busy || submitting || items[item.id].editing"
          :aria-pressed="items[item.id].action === 'approve'"
          :title="items[item.id].action === 'approve' ? 'Reject this item' : 'Approve this item'"
          @click="toggle(item.id)"
        />
        <Button
          icon="aw-icon aw-icon-pencil"
          size="small"
          text
          severity="secondary"
          v-tooltip.left="'Edit JSON'"
          :aria-label="`Edit ${item.title}`" :disabled="busy || submitting"
          @click="items[item.id].editing ? discard(item.id) : items[item.id].editing = true"
        />
      </div>
      <small v-if="item.rationale" class="rationale">{{ item.rationale }}</small>
      <div v-if="riskDriver(item.spec)" class="risk-card">
        <div class="risk-meta">
          <Tag :value="riskDriver(item.spec)!.action === 'update' ? 'Update driver' : 'Add driver'" severity="secondary" />
          <span v-if="riskDriver(item.spec)!.area" class="risk-area">{{ riskDriver(item.spec)!.area }}</span>
        </div>
        <p v-if="riskDriver(item.spec)!.risk_factors" class="risk-text">{{ riskDriver(item.spec)!.risk_factors }}</p>
        <p v-if="riskDriver(item.spec)!.assessment" class="risk-text muted">{{ riskDriver(item.spec)!.assessment }}</p>
        <ul v-if="riskDriver(item.spec)!.impacted_units?.length" class="changes">
          <li v-for="(imp, idx) in riskDriver(item.spec)!.impacted_units" :key="imp.unit_id ?? idx">
            <span class="aw-label">{{ imp.unit_name || imp.unit_id }}</span>
            <span v-if="imp.impact">{{ imp.impact }}</span>
          </li>
        </ul>
      </div>
      <div v-else-if="riskUnitChange(item.spec)" class="risk-card">
        <div class="risk-meta">
          <span v-if="riskUnitChange(item.spec)!.business_group" class="risk-group">
            {{ riskUnitChange(item.spec)!.business_group }}
          </span>
          <span class="risk-delta">
            Score {{ riskUnitChange(item.spec)!.before?.score ?? '—' }} →
            <strong>{{ riskUnitChange(item.spec)!.after?.score ?? '—' }}</strong>
          </span>
          <span class="risk-delta">
            Rating {{ riskUnitChange(item.spec)!.before?.final_rating ?? '—' }} →
            <strong>{{ riskUnitChange(item.spec)!.after?.final_rating ?? '—' }}</strong>
          </span>
          <Tag
            v-if="riskUnitChange(item.spec)!.coverage_movement"
            :value="riskUnitChange(item.spec)!.coverage_movement!"
            severity="warn"
          />
        </div>
        <ul v-if="riskUnitChange(item.spec)!.factor_changes?.length" class="changes">
          <li v-for="(fc, idx) in riskUnitChange(item.spec)!.factor_changes" :key="idx">
            <span class="aw-label">{{ fc.factor_name || fc.factor }}</span>
            <span>
              <del class="diff-del-inline">{{ fc.from ?? 'blank' }}</del>
              <ins class="diff-add-inline">{{ fc.to }}</ins>
              <template v-if="fc.reason"> — {{ fc.reason }}</template>
            </span>
          </li>
        </ul>
        <p v-if="riskUnitChange(item.spec)!.override" class="risk-text">
          <strong>Override:</strong> {{ riskUnitChange(item.spec)!.override }}
          <span v-if="riskUnitChange(item.spec)!.override_justification" class="muted">
            — {{ riskUnitChange(item.spec)!.override_justification }}
          </span>
        </p>
        <p v-if="riskUnitChange(item.spec)!.rationale" class="risk-text muted">
          <strong>Rationale:</strong> {{ riskUnitChange(item.spec)!.rationale }}
        </p>
      </div>
      <dl v-if="readableSpec(item.spec).length" class="spec-summary">
        <div v-for="field in readableSpec(item.spec)" :key="field.label"><dt>{{ field.label }}</dt><dd>{{ field.value }}</dd></div>
      </dl>
      <ul v-if="revisionKind() && revisionChanges(item.spec).length" class="changes">
        <li v-for="change in revisionChanges(item.spec)" :key="change.label">
          <span class="aw-label">{{ change.label }}</span>
          <del v-if="change.before" class="diff-del-inline">{{ change.before }}</del>
          <ins v-if="change.before" class="diff-add-inline">{{ change.value }}</ins>
          <template v-else>{{ change.value }}</template>
        </li>
      </ul>
      <div v-if="sectionDiff(item.spec).length" class="diff-view" role="region" aria-label="Proposed text diff">
        <div v-for="(line, idx) in sectionDiff(item.spec)" :key="idx" class="diff-line" :class="line.kind">
          <span class="diff-mark" aria-hidden="true">{{ line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : line.kind === 'skip' ? '·' : ' ' }}</span>
          <span>{{ line.text }}</span>
        </div>
      </div>
      <pre v-else-if="approval.kind === 'apm_revision' && item.spec.markdown" class="section-preview">{{ item.spec.markdown }}</pre>
      <pre v-else-if="codePreview(item.spec)" class="code-preview">{{ codePreview(item.spec) }}</pre>
      <small v-if="items[item.id].committed" class="edited">
        <i class="aw-icon aw-icon-pencil" /> Edited
      </small>
      <div v-if="items[item.id].editing" class="editor">
        <Textarea v-model="items[item.id].draft" rows="6" autoResize spellcheck="false" />
        <small v-if="items[item.id].error" class="error">{{ items[item.id].error }}</small>
        <div class="editor-actions">
          <Button label="Apply JSON" size="small" @click="commitEdit(item.id)" />
          <Button
            label="Discard"
            size="small"
            text
            severity="secondary"
            @click="discard(item.id)"
          />
        </div>
      </div>
    </div>

    <form v-if="feedbackOpen" class="feedback-form" @submit.prevent="submitFeedback">
      <Textarea
        v-model="feedbackNote"
        rows="2"
        autoResize
        placeholder="What to change (rejects batch and sends feedback)…"
        :disabled="busy || submitting"
      />
      <div class="feedback-actions">
        <Button label="Cancel" severity="secondary" outlined size="small" :disabled="busy || submitting" @click="feedbackOpen = false" />
        <Button type="submit" label="Reject & send feedback" severity="secondary" outlined size="small" :loading="busy || submitting" :disabled="!feedbackNote.trim()" />
      </div>
    </form>

    <p class="decision-state" role="status">{{ editing ? 'Apply or discard open edits before submitting.' : summary }}</p>
    <div v-if="!feedbackOpen" class="footer-actions">
      <Button v-if="!hideFeedback"
        label="Request changes"
        icon="aw-icon aw-icon-pencil"
        severity="secondary"
        outlined
        size="small"
        :disabled="busy || submitting || editing"
        @click="feedbackOpen = !feedbackOpen"
      />
      <Button
        class="apply"
        label="Apply decisions"
        icon="aw-icon aw-icon-play"
        :loading="busy || submitting"
        :disabled="editing || !displayed.length"
        @click="apply"
      />
    </div>
    </template>
  </div>
</template>

<style scoped>
.decision-state { font-size:var(--aw-text-xs); margin:.5rem 0; color:var(--aw-ink-soft); }
.approval .item-head { flex-wrap:wrap; }
.approval .item-title { min-width:7rem; flex:1; overflow-wrap:anywhere; }
.approval .footer-actions { flex-wrap:wrap; }
.approval {
  border: 1px solid var(--aw-warn-line);
  background: var(--aw-warn-soft);
  border-radius: var(--aw-radius-control);
  padding: 0.7rem 0.8rem;
}
.approval.resolved { border-color: var(--aw-border); background: var(--aw-canvas); }
.approval.resolved .head i { color: var(--aw-teal); }
.decided { margin: 0.2rem 0 0; padding: 0; list-style: none; }
.decided li { display: flex; align-items: center; gap: 0.4rem; padding: 0.15rem 0; font-size: var(--aw-text-sm); }
.decided li i { font-size: var(--aw-text-2xs); color: var(--aw-muted); }
.decided li small { color: var(--aw-muted); }
.head { display: flex; align-items: center; gap: 0.5rem; }
.head i { color: var(--aw-warn); }
.head strong { font-size: var(--aw-text-base); }
.grow { flex: 1; }
.hint { margin: 0.3rem 0 0.6rem; font-size: var(--aw-text-xs); color: var(--aw-muted); }
.item {
  background: var(--aw-panel);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  padding: 0.45rem 0.6rem;
  margin-bottom: 0.45rem;
}
.item.rejected { opacity: 0.6; }
.item-head { display: flex; align-items: center; gap: 0.3rem; }
.item-title { font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.3; }
.rationale { display: block; color: var(--aw-muted); font-size: var(--aw-text-xs); margin-top: 0.15rem; }
.spec-summary { display: grid; grid-template-columns: 1fr 1fr; gap: .25rem .6rem; margin: .45rem 0 0; padding: .45rem; border-radius: var(--aw-radius-control); background: var(--aw-canvas); }
.spec-summary div { min-width: 0; }
.spec-summary dt { color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; text-transform: capitalize; }
.spec-summary dd { margin: .08rem 0 0; overflow: hidden; color: var(--aw-ink); font-size: var(--aw-text-xs); text-overflow: ellipsis; white-space: nowrap; }
.edited { display: block; color: var(--aw-teal); font-size: var(--aw-text-xs); margin-top: 0.15rem; }
.changes { margin: .4rem 0 0; padding: 0; list-style: none; font-size: var(--aw-text-xs); }
.changes li { display: grid; gap: .15rem; padding: .2rem 0; }
.changes .aw-label { margin-right: .3rem; color: var(--aw-muted); }
.risk-card { display: flex; flex-direction: column; gap: .3rem; margin-top: .35rem; }
.risk-meta { display: flex; flex-wrap: wrap; align-items: center; gap: .4rem; font-size: var(--aw-text-xs); }
.risk-area { font-weight: 600; color: var(--aw-ink); }
.risk-group { color: var(--aw-muted); }
.risk-delta { padding: .1rem .4rem; border-radius: var(--aw-radius-control); background: var(--aw-canvas); border: 1px solid var(--aw-border); color: var(--aw-ink); font-size: var(--aw-text-xs); }
.risk-text { margin: 0; font-size: var(--aw-text-xs); line-height: 1.4; color: var(--aw-ink); }
.risk-text.muted { color: var(--aw-muted); }
.diff-del-inline { padding: .15rem .3rem; border-radius: var(--aw-radius-control); background: var(--aw-danger-soft); color: var(--aw-danger); text-decoration: line-through; }
.diff-add-inline { padding: .15rem .3rem; border-radius: var(--aw-radius-control); background: var(--aw-teal-soft); color: var(--aw-ink-strong); text-decoration: none; }
.diff-view {
  max-height: 14rem;
  margin: .45rem 0 0;
  overflow: auto;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
  font-size: var(--aw-text-xs);
  line-height: 1.45;
}
.diff-line { display: grid; grid-template-columns: 1.1rem minmax(0, 1fr); gap: .3rem; padding: .1rem .45rem; white-space: pre-wrap; word-break: break-word; }
.diff-line.del { background: var(--aw-danger-soft); color: var(--aw-danger); }
.diff-line.add { background: var(--aw-teal-soft); color: var(--aw-ink-strong); }
.diff-line.skip { color: var(--aw-muted); font-style: italic; background: var(--aw-raised); }
.diff-mark { user-select: none; font-family: var(--aw-font-mono, ui-monospace, monospace); font-weight: 700; }
.section-preview, .code-preview {
  max-height: 12rem;
  margin: .45rem 0 0;
  padding: .45rem;
  overflow: auto;
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
  color: var(--aw-ink);
  font-family: inherit;
  font-size: var(--aw-text-xs);
  white-space: pre-wrap;
}
.code-preview { font-family: var(--aw-font-mono, ui-monospace, monospace); }
.editor { margin-top: 0.45rem; }
.editor :deep(textarea) { width: 100%; font-family: ui-monospace, monospace; font-size: var(--aw-text-sm); }
.editor-actions { display: flex; gap: 0.4rem; margin-top: 0.35rem; }
.error { color: var(--aw-danger); font-size: var(--aw-text-xs); }
.feedback-form { display: grid; gap: .4rem; margin: .45rem 0; }
.feedback-form :deep(textarea) { width: 100%; }
.feedback-actions { display: flex; justify-content: flex-end; gap: .4rem; }
.footer-actions { display: flex; align-items: center; gap: .45rem; margin-top: 0.35rem; }
.apply { flex: 1; }

/* Wide: what is being approved gets the room to be read — the spec's fields
   side by side, and diffs and previews tall enough to judge. */
@container thread (min-width: 44rem) {
  .approval { padding: 1rem 1.25rem; }
  .hint { font-size: var(--aw-text-sm); }
  .item { padding: .65rem .85rem; }
  .rationale, .edited, .changes { font-size: var(--aw-text-sm); }
  .spec-summary { grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr)); padding: .6rem .75rem; }
  .spec-summary dt { font-size: var(--aw-text-xs); }
  .spec-summary dd { font-size: var(--aw-text-sm); white-space: normal; }
  .diff-view { max-height: 26rem; font-size: var(--aw-text-sm); }
  .section-preview, .code-preview { max-height: 22rem; }
}
</style>
