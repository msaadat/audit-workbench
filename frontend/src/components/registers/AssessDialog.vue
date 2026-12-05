<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'

import { ApiError, api } from '../../api'
import type { AgentRun, AuditDocument, RegisterPayload } from '../../types'
import { assessableTargets, likelyRegulation } from './registerStatus'

/**
 * Start a gap assessment: the model fills a coverage column against the
 * policies or procedures chosen, at design level, citing their clauses.
 *
 * Over a register already open, it assesses that register's requirements.
 * With none, it starts from a regulation: the run makes the regulation's
 * register from its extracted requirements, then fills the column. A cell the
 * auditor answered is never overwritten; `force` judges the model's cells
 * again even where nothing they rest on has changed.
 */

const props = defineProps<{
  workspaceId: string
  documents: AuditDocument[]
  register: RegisterPayload | null
  /** Targets to start with: an existing assessment's, when redoing it. */
  initialTargets?: string[]
  force?: boolean
  mode: 'auto' | 'permission'
}>()
const visible = defineModel<boolean>('visible', { required: true })
const emit = defineEmits<{ started: [run: AgentRun] }>()

const sourceId = ref('')
const targets = ref<string[]>([])
const busy = ref(false)
const error = ref('')

const registerSource = computed(() => props.register?.source?.document_id ?? '')
const candidates = computed(() => assessableTargets(props.documents, props.register ? registerSource.value : sourceId.value))
const regulations = computed(() => props.documents)

watch(visible, open => {
  if (!open) return
  error.value = ''
  sourceId.value = props.register ? '' : likelyRegulation(props.documents)?.id ?? props.documents[0]?.id ?? ''
  targets.value = props.initialTargets?.length
    ? [...props.initialTargets]
    : candidates.value.filter(document => document.category === 'policy').map(document => document.id)
}, { immediate: true })

watch(sourceId, value => {
  targets.value = targets.value.filter(id => id !== value)
})

function toggle(id: string) {
  targets.value = targets.value.includes(id) ? targets.value.filter(value => value !== id) : [...targets.value, id]
}

const title = computed(() => {
  if (props.force) return 'Assess again'
  return props.register ? `Gap assessment of ${props.register.title}` : 'Gap assessment of a regulation'
})

async function start() {
  busy.value = true
  error.value = ''
  try {
    const run = await api.post<AgentRun>(`/api/workspaces/${props.workspaceId}/registers/assessments`, {
      ...(props.register ? { register_id: props.register.id } : { source_document_id: sourceId.value }),
      target_document_ids: targets.value,
      force: !!props.force,
      mode: props.mode,
    })
    visible.value = false
    emit('started', run)
  } catch (failure) {
    error.value = failure instanceof ApiError ? failure.message : String(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Dialog
    v-model:visible="visible"
    modal
    :header="title"
    :closable="!busy"
    :style="{ width: 'min(40rem, 96vw)' }"
  >
    <div class="assess">
      <p class="aw-type-meta">
        The model judges each requirement against the clauses it finds in the documents you choose, at design level,
        and fills a coverage column with its verdict and the passages it relied on. Your own answers are never overwritten.
      </p>
      <label v-if="!register" class="field">
        <span class="aw-label">Regulation</span>
        <select v-model="sourceId" class="assess-select" aria-label="Regulation">
          <option v-for="document in regulations" :key="document.id" :value="document.id">
            {{ document.title || document.source }}
          </option>
        </select>
      </label>
      <div class="field">
        <span class="aw-label">Against</span>
        <div class="targets">
          <button
            v-for="document in candidates"
            :key="document.id"
            type="button"
            class="target"
            :class="{ on: targets.includes(document.id) }"
            :aria-pressed="targets.includes(document.id)"
            @click="toggle(document.id)"
          >
            <i :class="targets.includes(document.id) ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-plus'" aria-hidden="true" />
            <span>{{ document.title || document.source }}</span>
            <span class="target__category">{{ document.category }}</span>
          </button>
          <span v-if="!candidates.length" class="aw-type-meta">Import a policy or procedure to assess against.</span>
        </div>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
    </div>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="visible = false" />
      <Button
        :label="force ? 'Assess again' : 'Start assessment'"
        :icon="busy ? 'aw-icon aw-icon-spin aw-icon-loader-circle' : 'aw-icon aw-icon-play'"
        size="small"
        :disabled="busy || !targets.length || (!register && !sourceId)"
        @click="start"
      />
    </template>
  </Dialog>
</template>

<style scoped>
.assess { display: flex; flex-direction: column; gap: 1rem; }
.assess p { margin: 0; }
.field { display: flex; flex-direction: column; gap: .375rem; }
.assess-select {
  height: var(--aw-control-height);
  padding: 0 .5rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
}
.targets { display: flex; flex-direction: column; gap: .25rem; max-height: 18rem; overflow: auto; }
.target {
  display: flex;
  align-items: center;
  gap: .5rem;
  padding: .375rem .5rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.target.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); }
.target__category { margin-left: auto; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.error { color: var(--aw-danger); font-size: var(--aw-text-sm); }
</style>
