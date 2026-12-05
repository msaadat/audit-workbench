<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'

import { ApiError, api } from '../../api'
import type { AgentRun, AuditDocument } from '../../types'
import { assessableTargets, likelyChecklistSource } from './registerStatus'

/**
 * Make a checklist from a document: the requirements its analysis extracted,
 * as a register with a Response column for the auditor to answer.
 *
 * Nothing judges the requirements. Where the document has been analysed the
 * run takes them as they stand; where it has not, the run reads it first,
 * which is the one model cost. A document a register was already made from
 * keeps that register, and gains a Response column if it has none.
 */

const props = defineProps<{
  workspaceId: string
  documents: AuditDocument[]
  mode: 'auto' | 'permission'
}>()
const visible = defineModel<boolean>('visible', { required: true })
const emit = defineEmits<{ started: [run: AgentRun] }>()

const sourceId = ref('')
const busy = ref(false)
const error = ref('')

const sources = computed(() => assessableTargets(props.documents, undefined))

watch(visible, open => {
  if (!open) return
  error.value = ''
  sourceId.value = likelyChecklistSource(props.documents)?.id ?? ''
}, { immediate: true })

async function start() {
  busy.value = true
  error.value = ''
  try {
    const run = await api.post<AgentRun>(`/api/workspaces/${props.workspaceId}/registers/checklists`, {
      document_id: sourceId.value,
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
    header="Checklist from a document"
    :closable="!busy"
    :style="{ width: 'min(36rem, 96vw)' }"
  >
    <div class="checklist">
      <p class="aw-type-meta">
        Lists every requirement the document states — who, what, when, and the evidence expected — with a Response
        column for you to answer. A document not yet analysed is read first.
      </p>
      <label class="field">
        <span class="aw-label">Document</span>
        <select v-model="sourceId" class="checklist-select" aria-label="Document">
          <option v-for="document in sources" :key="document.id" :value="document.id">
            {{ document.title || document.source }}<template v-if="document.category"> · {{ document.category }}</template>
          </option>
        </select>
      </label>
      <span v-if="!sources.length" class="aw-type-meta">Import a policy, procedure or regulation first.</span>
      <p v-if="error" class="error">{{ error }}</p>
    </div>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="visible = false" />
      <Button
        label="Make checklist"
        :icon="busy ? 'aw-icon aw-icon-spin aw-icon-loader-circle' : 'aw-icon aw-icon-list-checks'"
        size="small"
        :disabled="busy || !sourceId"
        @click="start"
      />
    </template>
  </Dialog>
</template>

<style scoped>
.checklist { display: flex; flex-direction: column; gap: 1rem; }
.checklist p { margin: 0; }
.field { display: flex; flex-direction: column; gap: .375rem; }
.checklist-select {
  height: var(--aw-control-height);
  padding: 0 .5rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
}
.error { color: var(--aw-danger); font-size: var(--aw-text-sm); }
</style>
