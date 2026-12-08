<script setup lang="ts">
import { computed, ref } from 'vue'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Tag from 'primevue/tag'

import type { PlanChangeEntry } from '../../planTypes'

const props = defineProps<{
  changes: PlanChangeEntry[]
}>()

const sourceFilter = ref<string>('ALL')
const search = ref('')

const SOURCE_OPTIONS = [
  { label: 'All sources', value: 'ALL' },
  { label: 'Person', value: 'person' },
  { label: 'Import', value: 'import' },
  { label: 'Carried forward', value: 'carried_forward' },
  { label: 'Model', value: 'model' },
]

const filtered = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.changes.filter(entry => {
    if (sourceFilter.value !== 'ALL' && entry.source !== sourceFilter.value) return false
    if (!q) return true
    return (
      entry.entity_id.toLowerCase().includes(q)
      || entry.field.toLowerCase().includes(q)
      || entry.reason.toLowerCase().includes(q)
      || entry.actor.toLowerCase().includes(q)
    )
  })
})

function formatVal(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—'
  if (typeof val === 'object') return JSON.stringify(val)
  return String(val)
}
</script>

<template>
  <div class="changes-panel">
    <div class="changes-controls">
      <InputText v-model="search" placeholder="Filter by unit, field, reason…" class="search-box" />
      <Select v-model="sourceFilter" :options="SOURCE_OPTIONS" option-label="label" option-value="value" />
    </div>

    <div class="table-wrap">
      <table class="changes-table">
        <thead>
          <tr>
            <th>When</th>
            <th>Source</th>
            <th>Actor</th>
            <th>Target</th>
            <th>Field</th>
            <th>From → To</th>
            <th>Reason</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!filtered.length">
            <td colspan="7" class="empty-row">No change log entries match.</td>
          </tr>
          <tr v-for="entry in filtered" :key="entry.id">
            <td class="mono">{{ entry.at }}</td>
            <td><Tag :value="entry.source.replace('_', ' ')" severity="secondary" /></td>
            <td>{{ entry.actor }}</td>
            <td>{{ entry.entity_type }}: <strong>{{ entry.entity_id }}</strong></td>
            <td class="mono">{{ entry.field }}</td>
            <td>{{ formatVal(entry.from_value) }} → <strong>{{ formatVal(entry.to_value) }}</strong></td>
            <td>{{ entry.reason || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.changes-panel {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.changes-controls {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.search-box {
  min-width: 15rem;
}

.table-wrap {
  overflow-x: auto;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.changes-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-xs);
}

.changes-table th,
.changes-table td {
  padding: 0.4rem 0.55rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
}

.changes-table th {
  color: var(--aw-muted);
  font-weight: 600;
  background: var(--aw-panel-alt, #f6f8fb);
}

.mono {
  font-family: 'JetBrains Mono Variable', monospace;
}

.empty-row {
  padding: 1.5rem;
  text-align: center;
  color: var(--aw-muted);
}
</style>
