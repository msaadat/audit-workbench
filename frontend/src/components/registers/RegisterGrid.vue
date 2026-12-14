<script setup lang="ts">
import { useScrollMemory } from '../../composables/usePageMemory'
import { computed, nextTick, ref } from 'vue'

import type { RegisterColumn, RegisterItem, RegisterPayload, RequirementTargetCitation } from '../../types'
import {
  STATE_LABEL,
  cellAuthorship,
  cellTitle,
  isAnswered,
  isAssessmentColumn,
  itemState,
  sectionRuns,
  stateTone,
  valueLabel,
  valueState,
} from './registerStatus'

/**
 * A register as a grid: each requirement on the left, a cell per column on
 * the right, and the requirement's result last.
 *
 * A result cell is chosen from its column's scale; a text cell is typed in
 * place. A cell the gap assessment filled carries a mark — and a warning one
 * when the documents or the wording have changed since — and opening the row
 * shows what the model read: its reasoning, the clauses it cited, and the gap
 * it named. Changing a model's cell makes it the auditor's; the model's
 * reasoning stays beside it.
 */

const props = defineProps<{ register: RegisterPayload; items: RegisterItem[]; busy?: boolean }>()
const emit = defineEmits<{
  'set-cell': [itemId: string, columnId: string, values: { value?: string; note?: string }]
  'edit-item': [item: RegisterItem]
  'remove-item': [item: RegisterItem]
  'open-document': [documentId: string, page: number]
}>()

const vRememberScroll = useScrollMemory()
const columns = computed(() => props.register.content.columns)
const runs = computed(() => sectionRuns(props.items))
const multipleTargets = (column: RegisterColumn) => (column.assessment?.target_document_ids?.length ?? 0) > 1

/* ---------------------------------------------------------------- expansion */
const expanded = ref<Set<string>>(new Set())
function toggle(id: string) {
  const next = new Set(expanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expanded.value = next
}

/* ------------------------------------------------------------- text editing */
const editing = ref<{ itemId: string; columnId: string } | null>(null)
const draft = ref('')
const editor = ref<HTMLInputElement[] | null>(null)

async function startEdit(item: RegisterItem, column: RegisterColumn) {
  if (props.busy) return
  editing.value = { itemId: item.id, columnId: column.id }
  draft.value = item.cells?.[column.id]?.value ?? ''
  await nextTick()
  editor.value?.[0]?.focus()
}

function commitEdit() {
  const target = editing.value
  if (!target) return
  editing.value = null
  const item = props.items.find(entry => entry.id === target.itemId)
  if ((item?.cells?.[target.columnId]?.value ?? '') === draft.value.trim()) return
  emit('set-cell', target.itemId, target.columnId, { value: draft.value.trim() })
}

function isEditing(item: RegisterItem, column: RegisterColumn) {
  return editing.value?.itemId === item.id && editing.value.columnId === column.id
}

function chooseValue(item: RegisterItem, column: RegisterColumn, event: Event) {
  const value = (event.target as HTMLSelectElement).value
  emit('set-cell', item.id, column.id, { value })
}

/* -------------------------------------------------------------------- notes */
const notes = ref<Record<string, string>>({})
function noteKey(item: RegisterItem, column: RegisterColumn) {
  return `${item.id}::${column.id}`
}
function noteDraft(item: RegisterItem, column: RegisterColumn): string {
  const key = noteKey(item, column)
  return key in notes.value ? notes.value[key] : item.cells?.[column.id]?.note ?? ''
}
function setNote(item: RegisterItem, column: RegisterColumn, event: Event) {
  notes.value = { ...notes.value, [noteKey(item, column)]: (event.target as HTMLTextAreaElement).value }
}
function noteChanged(item: RegisterItem, column: RegisterColumn): boolean {
  const key = noteKey(item, column)
  return key in notes.value && notes.value[key].trim() !== (item.cells?.[column.id]?.note ?? '')
}
function saveNote(item: RegisterItem, column: RegisterColumn) {
  const key = noteKey(item, column)
  const note = notes.value[key]?.trim() ?? ''
  const next = { ...notes.value }
  delete next[key]
  notes.value = next
  emit('set-cell', item.id, column.id, { note })
}

/* ----------------------------------------------------------------- display */
function facts(item: RegisterItem): Array<[string, string]> {
  return ([
    ['Actor', item.actor],
    ['Timing', item.timing],
    ['Threshold', item.threshold],
    ['Evidence', item.evidence_expected],
  ] as Array<[string, string | undefined]>)
    .filter((entry): entry is [string, string] => !!entry[1]?.trim())
}

function clauseLabel(column: RegisterColumn, citation: RequirementTargetCitation): string {
  const section = citation.heading_path?.length ? citation.heading_path[citation.heading_path.length - 1] : ''
  const where = `p.${citation.page}${section ? ` · ${section}` : ''}`
  return multipleTargets(column) ? `${citation.title} · ${where}` : where
}

const answerColumns = computed(() => columns.value.filter(column => column.type === 'result'))

function detailColumns(item: RegisterItem): RegisterColumn[] {
  return answerColumns.value.filter(column => item.cells?.[column.id]?.value || isAssessmentColumn(column))
}

function resultTitle(item: RegisterItem): string {
  if (isAnswered(item)) return 'Worst answer across result columns'
  if (item.procedures?.length) return 'Derived from linked tests'
  return 'Unanswered'
}
</script>

<template>
  <div :key="register.id" v-remember-scroll="`register.${register.id}`" class="register-grid" role="table" :aria-label="`${register.title} requirements`" :style="{ '--rg-columns': columns.length }">
    <div class="rg-head" role="row">
      <span role="columnheader" class="rg-col-id">Ref</span>
      <span role="columnheader">Requirement</span>
      <span v-for="column in columns" :key="column.id" role="columnheader" class="rg-col-cell" :title="column.title">
        <i v-if="isAssessmentColumn(column)" class="aw-icon aw-icon-sparkles" aria-hidden="true" />
        {{ column.title }}
      </span>
      <span role="columnheader" class="rg-col-result">Result</span>
    </div>

    <template v-for="(run, runIndex) in runs" :key="`${runIndex}-${run.section}`">
      <div v-if="run.section" class="rg-section" role="row">
        <span role="cell" class="aw-label">{{ run.section }}</span>
      </div>
      <div v-for="item in run.items" :key="item.id" class="rg-item" :class="{ open: expanded.has(item.id) }">
        <div class="rg-row" role="row">
          <button
            type="button"
            class="rg-col-id rg-toggle"
            :aria-expanded="expanded.has(item.id)"
            :aria-label="`${expanded.has(item.id) ? 'Close' : 'Open'} ${item.id}`"
            @click="toggle(item.id)"
          >
            <i :class="expanded.has(item.id) ? 'aw-icon aw-icon-chevron-down' : 'aw-icon aw-icon-chevron-right'" aria-hidden="true" />
            <span class="rg-ref">{{ item.id }}</span>
          </button>
          <div role="cell" class="rg-requirement" @click="toggle(item.id)">
            <span>{{ item.requirement }}</span>
            <span v-if="item.actor" class="rg-actor">{{ item.actor }}</span>
          </div>
          <div
            v-for="column in columns"
            :key="column.id"
            role="cell"
            class="rg-col-cell rg-cell"
            :data-authorship="cellAuthorship(item, column)"
            :data-tone="column.type === 'result' ? stateTone(valueState(register, column, item.cells?.[column.id]?.value ?? '')) : undefined"
            :title="cellTitle(item.cells?.[column.id], cellAuthorship(item, column))"
          >
            <template v-if="column.type === 'result'">
              <select
                class="rg-select"
                :value="item.cells?.[column.id]?.value ?? ''"
                :disabled="busy"
                :aria-label="`${column.title} for ${item.id}`"
                @change="chooseValue(item, column, $event)"
              >
                <option value="">—</option>
                <option v-for="option in register.scales[column.scale ?? 'response']" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
              <i
                v-if="cellAuthorship(item, column) === 'model'"
                class="aw-icon aw-icon-sparkles rg-mark"
                aria-label="AI-assessed"
              />
              <i
                v-else-if="cellAuthorship(item, column) === 'model_stale'"
                class="aw-icon aw-icon-triangle-alert rg-mark rg-mark--stale"
                aria-label="AI-assessed (stale)"
              />
              <i v-if="item.cells?.[column.id]?.note" class="aw-icon aw-icon-message-square-text rg-mark" aria-label="Has a note" />
            </template>
            <template v-else>
              <input
                v-if="isEditing(item, column)"
                ref="editor"
                v-model="draft"
                class="rg-input"
                :aria-label="`${column.title} for ${item.id}`"
                @keydown.enter.prevent="commitEdit"
                @keydown.escape.prevent="editing = null"
                @blur="commitEdit"
              >
              <button
                v-else
                type="button"
                class="rg-text"
                :class="{ empty: !item.cells?.[column.id]?.value }"
                :disabled="busy"
                @click="startEdit(item, column)"
              >
                {{ item.cells?.[column.id]?.value || 'Add' }}
              </button>
            </template>
          </div>
          <div role="cell" class="rg-col-result" :title="resultTitle(item)">
            <span class="rg-result" :data-tone="stateTone(itemState(item))" :data-source="item.result.source">
              {{ STATE_LABEL[itemState(item)] }}
            </span>
          </div>
        </div>

        <div v-if="expanded.has(item.id)" class="rg-detail">
          <div class="rg-detail__left">
            <dl v-if="facts(item).length || item.section || item.citation" class="rg-facts">
              <template v-for="[label, value] in facts(item)" :key="label">
                <dt>{{ label }}</dt><dd>{{ value }}</dd>
              </template>
              <template v-if="item.citation"><dt>Citation</dt><dd>{{ item.citation }}</dd></template>
            </dl>
            <div v-if="item.origin?.citations?.length" class="rg-quotes">
              <span class="aw-label">In the regulation</span>
              <button
                v-for="citation in item.origin.citations"
                :key="citation.id"
                type="button"
                class="rg-quote"
                @click="item.origin?.document_id && emit('open-document', item.origin.document_id, citation.page)"
              >
                <span class="rg-quote__where">p.{{ citation.page }}</span>
                <span class="rg-quote__text">{{ citation.excerpt }}</span>
              </button>
            </div>
            <div v-if="item.procedures?.length" class="rg-procedures">
              <span class="aw-label">Tests</span>
              <span v-for="procedure in item.procedures" :key="procedure.ref" class="rg-procedure">
                {{ procedure.id }} — {{ procedure.title }} <em>{{ procedure.status }}</em>
              </span>
            </div>
            <div class="rg-item-actions">
              <button type="button" class="rg-link" :disabled="busy" @click="emit('edit-item', item)">Edit requirement</button>
              <button type="button" class="rg-link rg-link--danger" :disabled="busy" @click="emit('remove-item', item)">Remove</button>
            </div>
          </div>

          <div class="rg-detail__right">
            <section v-for="column in detailColumns(item)" :key="column.id" class="rg-answer">
              <header>
                <span class="rg-answer__title">{{ column.title }}</span>
                <span
                  v-if="item.cells?.[column.id]?.value"
                  class="rg-result"
                  :data-tone="stateTone(valueState(register, column, item.cells[column.id].value))"
                >{{ valueLabel(register, column, item.cells[column.id].value) }}</span>
                <span v-else class="aw-type-meta">Not answered</span>
                <span class="grow" />
                <span v-if="cellAuthorship(item, column) === 'model'" class="aw-type-meta">AI</span>
                <span v-else-if="cellAuthorship(item, column) === 'model_stale'" class="rg-stale">Stale</span>
                <span v-else-if="cellAuthorship(item, column) === 'auditor'" class="aw-type-meta">Auditor</span>
              </header>
              <p v-if="item.cells?.[column.id]?.detail?.rationale" class="rg-rationale">
                {{ item.cells[column.id].detail?.rationale }}
              </p>
              <ul v-if="item.cells?.[column.id]?.detail?.target_citations?.length" class="rg-clauses">
                <li v-for="citation in item.cells[column.id].detail?.target_citations" :key="`${citation.document_id}-${citation.candidate_id}-${citation.page}`">
                  <button type="button" class="rg-quote" @click="emit('open-document', citation.document_id, citation.page)">
                    <span class="rg-quote__where">{{ clauseLabel(column, citation) }}</span>
                    <span class="rg-quote__text">{{ citation.excerpt }}</span>
                  </button>
                </li>
              </ul>
              <label class="rg-note">
                <span class="aw-label">{{ isAssessmentColumn(column) ? 'Gap' : 'Note' }}</span>
                <textarea
                  :value="noteDraft(item, column)"
                  rows="2"
                  :disabled="busy || !item.cells?.[column.id]?.value"
                  :placeholder="item.cells?.[column.id]?.value ? 'Add note…' : 'Answer first'"
                  @input="setNote(item, column, $event)"
                />
              </label>
              <div v-if="noteChanged(item, column)" class="rg-note-actions">
                <button type="button" class="rg-link" @click="saveNote(item, column)">Save note</button>
              </div>
            </section>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.register-grid {
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  overflow: auto;
  max-height: 70vh;
  scroll-padding-top: var(--aw-row-height);
}
/* Give every row the full width of the tracks, including offscreen cells. */
.register-grid > * { min-width: calc(35rem + var(--rg-columns) * 10.25rem); }
.rg-head,
.rg-row {
  display: grid;
  grid-template-columns: 6.5rem minmax(18rem, 1fr) repeat(var(--rg-columns), minmax(9.5rem, 12rem)) 7.5rem;
  align-items: center;
  gap: 0 .75rem;
  padding: 0 .75rem;
}
.rg-head {
  position: sticky; top: 0; z-index: 1;
  min-height: 2.25rem;
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-raised);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  letter-spacing: .04em;
  text-transform: uppercase;
}
.rg-head .rg-col-cell { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rg-head .aw-icon { color: var(--aw-teal); }
.rg-section {
  padding: .75rem .75rem .25rem;
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-canvas);
}
.rg-item { border-bottom: 1px solid var(--aw-border); }
.rg-item:last-child { border-bottom: 0; }
.rg-item.open { background: var(--aw-row-hover); box-shadow: inset 3px 0 var(--aw-teal); }
.rg-item:not(.open) .rg-row:hover { background: var(--aw-row-hover); }
.rg-row { min-height: var(--aw-row-height, 2.75rem); padding-block: .375rem; }
.rg-toggle {
  display: inline-flex;
  align-items: center;
  gap: .25rem;
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-muted);
  cursor: pointer;
}
.rg-ref { color: var(--aw-ink-strong); font-family: var(--aw-font-mono); font-size: var(--aw-text-sm); }
.rg-requirement { display: flex; flex-direction: column; gap: .125rem; color: var(--aw-ink); cursor: pointer; line-height: 1.4; }
.rg-actor { color: var(--aw-muted); font-size: var(--aw-text-sm); }
.rg-cell { display: flex; align-items: center; gap: .375rem; min-width: 0; }
.rg-select {
  min-width: 0;
  flex: 1;
  height: var(--aw-control-height-sm, 1.75rem);
  padding: 0 .375rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
}
.rg-cell[data-tone='ok'] .rg-select { border-color: var(--aw-ok-line); background: var(--aw-ok-soft); }
.rg-cell[data-tone='warn'] .rg-select { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); }
.rg-cell[data-tone='danger'] .rg-select { border-color: var(--aw-danger-line); background: var(--aw-danger-soft); }
.rg-mark { color: var(--aw-teal); font-size: var(--aw-text-sm); }
.rg-mark--stale { color: var(--aw-warn); }
.rg-input {
  width: 100%;
  height: var(--aw-control-height-sm, 1.75rem);
  padding: 0 .375rem;
  border: 1px solid var(--aw-accent-line);
  border-radius: var(--aw-radius-control);
  font: inherit;
  font-size: var(--aw-text-sm);
}
.rg-text {
  width: 100%;
  overflow: hidden;
  padding: .25rem .375rem;
  border: 1px solid transparent;
  border-radius: var(--aw-radius-control);
  background: none;
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: text;
}
.rg-text:hover { border-color: var(--aw-border); }
.rg-text.empty { color: var(--aw-muted); }
.rg-result {
  display: inline-flex;
  align-items: center;
  padding: .125rem .5rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-pill);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  white-space: nowrap;
}
.rg-result[data-tone='ok'] { border-color: var(--aw-ok-line); background: var(--aw-ok-soft); color: var(--aw-ok); }
.rg-result[data-tone='warn'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.rg-result[data-tone='danger'] { border-color: var(--aw-danger-line); background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
/* A result the tests decided is drawn outlined: nothing was answered. */
.rg-result[data-source='tests'] { background: none; }

.rg-detail {
  display: grid;
  grid-template-columns: minmax(16rem, 2fr) minmax(20rem, 3fr);
  gap: 1.25rem;
  padding: .5rem 1rem 1rem 7.25rem;
}
.rg-detail__left,
.rg-detail__right { display: flex; flex-direction: column; gap: .75rem; min-width: 0; }
.rg-facts { display: grid; grid-template-columns: max-content 1fr; gap: .25rem .75rem; margin: 0; font-size: var(--aw-text-sm); }
.rg-facts dt { color: var(--aw-muted); }
.rg-facts dd { margin: 0; color: var(--aw-ink); }
.rg-quotes,
.rg-procedures { display: flex; flex-direction: column; gap: .375rem; }
.rg-procedure { font-size: var(--aw-text-sm); }
.rg-procedure em { color: var(--aw-muted); font-style: normal; }
.rg-quote {
  display: flex;
  flex-direction: column;
  gap: .125rem;
  width: 100%;
  padding: .375rem .5rem;
  border: 0;
  border-left: 2px solid var(--aw-border-strong);
  background: none;
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.rg-quote:hover { border-left-color: var(--aw-accent); background: var(--aw-panel); }
.rg-quote__where { color: var(--aw-muted); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); }
.rg-quote__text { font-size: var(--aw-text-sm); line-height: 1.45; }
.rg-answer {
  display: flex;
  flex-direction: column;
  gap: .5rem;
  padding: .75rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.rg-answer header { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }
.rg-answer__title { color: var(--aw-ink-strong); font-weight: 600; }
.rg-stale { color: var(--aw-warn-ink); font-size: var(--aw-text-sm); }
.rg-rationale { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.5; }
.rg-clauses { display: flex; flex-direction: column; gap: .25rem; margin: 0; padding: 0; list-style: none; }
.rg-note { display: flex; flex-direction: column; gap: .25rem; }
.rg-note textarea {
  width: 100%;
  padding: .375rem .5rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  resize: vertical;
}
.rg-note-actions,
.rg-item-actions { display: flex; gap: .75rem; }
.rg-link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-accent);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}
.rg-link--danger { color: var(--aw-danger); }
.rg-link:disabled { color: var(--aw-muted); cursor: default; }
.grow { flex: 1; }
</style>
