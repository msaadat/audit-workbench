<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'

import { ApiError, api } from '../../api'
import type { CriteriaSourcesPayload } from '../../types'

/**
 * Which criteria files the engagement reports against (framework 4e): the
 * matrix, its registers, or some of each. Undeclared, it is every one that
 * holds requirements. Declaring leaves the others out of the report, and
 * bringing the report up to date then never drafts a file of a kind left out
 * — a checklist engagement is not handed a matrix.
 */

const props = defineProps<{ workspaceId: string; refreshKey?: unknown }>()
const emit = defineEmits<{ changed: [] }>()

const payload = ref<CriteriaSourcesPayload | null>(null)
const open = ref(false)
const chosen = ref<string[]>([])
const busy = ref(false)
const error = ref('')

const url = computed(() => `/api/workspaces/${props.workspaceId}/engagement/criteria-sources`)

async function load() {
  try {
    payload.value = await api.get<CriteriaSourcesPayload>(url.value)
  } catch {
    payload.value = null
  }
}

onMounted(load)
defineExpose({ load })

const used = computed(() => (payload.value?.files ?? []).filter(file => file.used))
const line = computed(() => used.value.map(file => file.title).join(', ') || 'Risk and control matrix')

function edit() {
  chosen.value = [...(payload.value?.sources ?? [])]
  error.value = ''
  open.value = true
}

function toggle(id: string) {
  chosen.value = chosen.value.includes(id) ? chosen.value.filter(value => value !== id) : [...chosen.value, id]
}

async function save(sources: string[]) {
  busy.value = true
  error.value = ''
  try {
    payload.value = await api.put<CriteriaSourcesPayload>(url.value, { sources })
    open.value = false
    emit('changed')
  } catch (failure) {
    error.value = failure instanceof ApiError ? failure.message : String(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <p v-if="payload" class="sources aw-type-meta">
    <i class="aw-icon aw-icon-file-check" aria-hidden="true" />
    <span>
      The report draws its criteria from <strong>{{ line }}</strong>
      <template v-if="!payload.declared"> (every file holding requirements)</template>.
    </span>
    <Button label="Choose" size="small" text severity="secondary" @click="edit" />
  </p>

  <Dialog v-model:visible="open" modal header="Criteria for the report" :closable="!busy" :style="{ width: 'min(32rem, 96vw)' }">
    <div class="choose">
      <p class="aw-type-meta">
        Findings and the report are written against the files chosen. A file left out is kept, but not reported
        against, and bringing the report up to date will not draft one of its kind.
      </p>
      <button
        v-for="file in payload?.files ?? []"
        :key="file.id"
        type="button"
        class="file"
        :class="{ on: chosen.includes(file.id) }"
        :aria-pressed="chosen.includes(file.id)"
        @click="toggle(file.id)"
      >
        <i :class="chosen.includes(file.id) ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-plus'" aria-hidden="true" />
        <span>{{ file.title }}</span>
        <span class="file__count">{{ file.items }} {{ file.kind === 'rcm' ? 'rows' : 'requirements' }}</span>
      </button>
      <p v-if="error" class="error">{{ error }}</p>
    </div>
    <template #footer>
      <Button label="Use every file" size="small" severity="secondary" text :disabled="busy || !payload?.declared" @click="save([])" />
      <Button label="Save" size="small" :disabled="busy || !chosen.length" @click="save(chosen)" />
    </template>
  </Dialog>
</template>

<style scoped>
.sources { display: flex; align-items: center; gap: .5rem; margin: 0; }
.sources strong { color: var(--aw-ink); font-weight: 600; }
.choose { display: flex; flex-direction: column; gap: .375rem; }
.choose p { margin: 0 0 .5rem; }
.file {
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
.file.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); }
.file__count { margin-left: auto; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.error { color: var(--aw-danger); font-size: var(--aw-text-sm); }
</style>
