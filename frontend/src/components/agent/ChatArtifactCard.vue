<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Tag from 'primevue/tag'

import { api, ApiError } from '../../api'
import { useAssistantChat } from '../../composables/useAssistantChat'
import type { AssistantArtifact, SavedAnalysis } from '../../types'
import ChartView from '../ChartView.vue'
import TableActions from './TableActions.vue'
import CodeEditor from '../CodeEditor.vue'

const props = defineProps<{ workspaceId: string; artifact: AssistantArtifact }>()
const chat = useAssistantChat(props.workspaceId)
const toast = useToast()
const code = ref(props.artifact.code ?? '')
const exporting = ref(false)
async function exportResult() {
  const item = props.artifact
  if (!item.chat_id || exporting.value) return
  exporting.value = true
  try {
    await api.download(
      `/api/workspaces/${props.workspaceId}/assistant/chats/${item.chat_id}/artifacts/${item.id}/export`,
      { revision: item.revision }, `${item.title.replace(/[^a-z0-9_-]+/gi, '-').slice(0, 90) || 'result'}.xlsx`,
    )
  } catch (error) { fail('Could not export result', error) }
  finally { exporting.value = false }
}
const saving = ref(false)
const rerunning = ref(false)

watch(() => props.artifact.code, value => { code.value = value ?? '' })

const severity: Record<string, 'success' | 'warn' | 'danger' | 'info'> = {
  ok: 'success', warn: 'warn', fail: 'danger', info: 'info',
}

async function persistCode() {
  if (props.artifact.code === code.value) return props.artifact
  return chat.updateArtifact(props.artifact, { code: code.value })
}

async function rerun() {
  rerunning.value = true
  try {
    const saved = await persistCode() ?? props.artifact
    await chat.rerunArtifact(saved)
  } catch (error) { fail('Run failed', error) }
  finally { rerunning.value = false }
}

async function saveAnalysis() {
  saving.value = true
  try {
    const artifact = await persistCode() ?? props.artifact
    await api.post<SavedAnalysis>(`/api/workspaces/${props.workspaceId}/analyses`, {
      kind: artifact.kind, table: artifact.table, title: artifact.title,
      spec: artifact.kind === 'python' ? { code: artifact.code } : artifact.spec,
      viz: artifact.viz, source: 'ai',
    })
    toast.add({ severity: 'success', summary: 'Saved to analyses', life: 2200 })
  } catch (error) { fail('Save failed', error) }
  finally { saving.value = false }
}

/**
 * What a query computed, as one line: the query is this result's code. A
 * chart with no account of how it was made is an assertion, not evidence.
 */
const queryLine = computed(() => {
  if (props.artifact.kind !== 'query') return ''
  const spec = props.artifact.spec as {
    filters?: Array<{ column: string; op: string; value?: unknown }>
    group_by?: string[]
    aggs?: Array<{ column: string; func: string }>
    sort?: Array<{ column: string; desc?: boolean }>
  }
  const parts = [props.artifact.table ?? '']
  if (spec.filters?.length) parts.push(`where ${spec.filters.map(item => `${item.column} ${item.op} ${item.value ?? ''}`.trim()).join(' and ')}`)
  if (spec.group_by?.length) parts.push(`by ${spec.group_by.join(', ')}`)
  if (spec.aggs?.length) parts.push(spec.aggs.map(item => `${item.func}(${item.column})`).join(', '))
  if (spec.sort?.length) parts.push(`sorted by ${spec.sort.map(item => `${item.column}${item.desc ? ' desc' : ''}`).join(', ')}`)
  return parts.filter(Boolean).join(' · ')
})
const rows = computed(() => props.artifact.total_rows ?? props.artifact.frame?.rows.length ?? 0)

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}
</script>

<template>
  <article class="artifact-card">
    <header>
      <strong>{{ artifact.title }}</strong>
      <Tag v-if="artifact.verdict" :value="artifact.verdict" :severity="severity[artifact.verdict]" />
      <span class="grow" />
      <Button v-if="artifact.kind !== 'query'" icon="aw-icon aw-icon-save" text size="small" :loading="saving" v-tooltip.top="'Save to analyses'" @click="saveAnalysis" />
    </header>
    <div v-if="artifact.stats?.length" class="stats">
      <span v-for="stat in artifact.stats" :key="stat.label"><small>{{ stat.label }}</small><strong>{{ stat.value }}</strong></span>
    </div>
    <p v-if="queryLine" class="query"><i class="aw-icon aw-icon-database" /> <code>{{ queryLine }}</code> <span class="rows aw-figure">{{ rows }} rows</span></p>
    <!-- The code and what it returned, together: open while there is no chart
         to read instead, folded under one when there is. -->
    <details v-if="artifact.code !== undefined" class="code" :open="artifact.viz?.type === 'table' || undefined">
      <summary><span><i class="aw-icon aw-icon-code" /> Python</span><Button label="Run" icon="aw-icon aw-icon-play" text size="small" :loading="rerunning" @click.stop.prevent="rerun" /></summary>
      <CodeEditor v-model="code" />
      <pre v-if="artifact.stdout">{{ artifact.stdout }}</pre>
    </details>
    <p v-if="artifact.last_error" class="error"><i class="aw-icon aw-icon-triangle-alert" /> {{ artifact.last_error }}</p>
    <div v-if="artifact.frame" class="result-actions">
      <Button v-if="artifact.chat_id" text size="small" icon="aw-icon aw-icon-download" label="Recompute and export Excel"
        title="Run the saved calculation on current workspace data and download the full result"
        :loading="exporting" :disabled="rerunning || saving || (artifact.code ?? '') !== code" @click="exportResult" />
      <small v-if="(artifact.code ?? '') !== code">Run your edits before exporting the full result.</small>
      <small v-if="rows > artifact.frame.rows.length">Showing {{ artifact.frame.rows.length }} of {{ rows }} rows</small>
      <TableActions :rows="[artifact.frame.columns, ...artifact.frame.rows]" :name="artifact.title" :partial="rows > artifact.frame.rows.length" />
    </div>
    <ChartView v-if="artifact.frame" :frame="artifact.frame" :viz="artifact.viz" height="230px" />
  </article>
</template>

<style scoped>
.result-actions {
  display:flex; align-items:center; flex-wrap:wrap; gap:.2rem .6rem;
  padding:0 .65rem; color:var(--aw-muted);
}
.result-actions small { font-size:var(--aw-text-xs); }
.artifact-card header strong { overflow-wrap:anywhere; }
.artifact-card{margin-top:.55rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-panel);overflow:hidden}.artifact-card header{display:flex;align-items:center;gap:.4rem;padding:.5rem .65rem;border-bottom:1px solid var(--aw-raised);font-size:var(--aw-text-sm)}.grow{flex:1}.stats{display:flex;flex-wrap:wrap;gap:.4rem;padding:.55rem}.stats span{display:grid;gap:.1rem;padding:.35rem .5rem;border-radius:var(--aw-radius-control);background:var(--aw-canvas);font-size:var(--aw-text-xs)}.stats small{color:var(--aw-muted)}.code>summary{display:flex;align-items:center;justify-content:space-between;padding:.3rem .55rem;font-size:var(--aw-text-xs);color:var(--aw-muted);cursor:pointer}.query{display:flex;align-items:baseline;gap:.35rem;margin:0;padding:.35rem .65rem;color:var(--aw-muted);font-size:var(--aw-text-xs)}.query code{font-family:var(--aw-font-mono);overflow-wrap:anywhere}.query .rows{margin-left:auto;flex:none}.code pre{margin:0;padding:.5rem;white-space:pre-wrap;background:var(--aw-ink-strong);color:var(--aw-on-navy);font-size:var(--aw-text-xs)}.error{margin:.45rem;color:var(--aw-danger);font-size:var(--aw-text-xs)}
</style>
