<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Textarea from 'primevue/textarea'

import { api, ApiError } from '../../api'
import type { WorkspaceListItem } from '../../types'
import { copyName } from './workspaceIndex'

/**
 * Edit a workspace's details, or duplicate it under a new name. One dialog,
 * two modes: both start from the workspace and end in a name.
 */

const props = defineProps<{
  workspace: WorkspaceListItem | null
  mode: 'edit' | 'duplicate'
  /** Names already in use, to offer a free copy name. */
  takenNames: string[]
}>()
const visible = defineModel<boolean>('visible', { required: true })
const emit = defineEmits<{ saved: [{ id: string; mode: 'edit' | 'duplicate' }] }>()

const name = ref('')
const description = ref('')
const entity = ref('')
const period = ref('')
const busy = ref(false)
const error = ref('')

const isEngagement = computed(() => props.workspace?.kind !== 'audit_plan')
const header = computed(() => {
  const label = isEngagement.value ? 'engagement' : 'audit plan'
  return props.mode === 'edit' ? `Edit ${label} details` : `Duplicate ${label}`
})
const canSave = computed(() => Boolean(name.value.trim()) && !busy.value)

watch(visible, open => {
  if (!open || !props.workspace) return
  const ws = props.workspace
  error.value = ''
  name.value = props.mode === 'edit' ? ws.name : copyName(ws.name, props.takenNames)
  description.value = ws.description || ''
  entity.value = ws.entity || ''
  period.value = ws.period || ''
})

async function save() {
  const ws = props.workspace
  if (!ws || !canSave.value) return
  busy.value = true
  error.value = ''
  try {
    if (props.mode === 'duplicate') {
      const created = await api.post<{ id: string }>(`/api/workspaces/${ws.id}/duplicate`, { name: name.value })
      emit('saved', { id: created.id, mode: 'duplicate' })
    } else {
      const body: Record<string, string> = { name: name.value, description: description.value }
      if (isEngagement.value) Object.assign(body, { entity: entity.value, period: period.value })
      await api.patch(`/api/workspaces/${ws.id}`, body)
      emit('saved', { id: ws.id, mode: 'edit' })
    }
    visible.value = false
  } catch (failure) {
    error.value = failure instanceof ApiError ? failure.message : String(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Dialog v-model:visible="visible" :header="header" modal :style="{ width: '30rem' }">
    <form class="dialog-form" @submit.prevent="save">
      <label class="field-label">
        <span>Name</span>
        <InputText v-model="name" maxlength="200" autofocus />
      </label>
      <template v-if="mode === 'edit'">
        <label class="field-label">
          <span>Description</span>
          <Textarea v-model="description" rows="2" autoResize />
        </label>
        <div v-if="isEngagement" class="field-pair">
          <label class="field-label">
            <span>Entity</span>
            <InputText v-model="entity" placeholder="e.g. Acme Ltd" />
          </label>
          <label class="field-label">
            <span>Period</span>
            <InputText v-model="period" placeholder="e.g. FY2026" />
          </label>
        </div>
      </template>
      <p v-else class="aw-type-meta note">
        The copy takes the data, documents, planning, matrices, tests, results, findings, report and files.
        Agent runs, chats and activity history stay with the original.
      </p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <button type="submit" hidden />
    </form>
    <template #footer>
      <Button label="Cancel" severity="secondary" outlined @click="visible = false" />
      <Button
        :label="mode === 'edit' ? 'Save' : 'Duplicate'"
        :icon="mode === 'edit' ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-copy'"
        :loading="busy"
        :disabled="!canSave"
        @click="save"
      />
    </template>
  </Dialog>
</template>

<style scoped>
.dialog-form { display: flex; flex-direction: column; gap: 0.9rem; }
.field-label { display: flex; flex-direction: column; gap: 0.35rem; font-size: var(--aw-text-sm); font-weight: 500; }
.field-pair { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0.75rem; }
.field-label :deep(input),
.field-label :deep(textarea) { width: 100%; min-width: 0; }
.note { margin: 0; }
.error { margin: 0; color: var(--aw-danger-ink); font-size: var(--aw-text-sm); }
</style>
