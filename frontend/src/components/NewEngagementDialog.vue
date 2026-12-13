<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import SelectButton from 'primevue/selectbutton'

import { api, ApiError } from '../api'
import type { AgentMode } from '../composables/useAgentRun'
import type { EngagementBrief, EngagementPlan } from '../types'
import UiAdvancedSection from './ui/UiAdvancedSection.vue'

/**
 * Create a new engagement: name, optional brief (entity/period), agent mode,
 * and where requests go. What the engagement becomes follows from the files
 * added to it — controls audit, checklist, gap assessment, or data review.
 */

const visible = defineModel<boolean>('visible', { required: true })
const emit = defineEmits<{ created: [{ id: string; withImport: boolean }] }>()

const name = ref('')
const brief = ref<EngagementBrief>({ entity: '', period: '' })
const mode = ref<AgentMode>('auto')
const plan = ref<EngagementPlan | null>(null)
const busy = ref(false)
const error = ref('')

const modeOptions = [
  { label: 'Auto', value: 'auto' },
  { label: 'Ask first', value: 'permission' },
]
const canCreate = computed(() => Boolean(name.value.trim()) && !busy.value)

async function loadPlan() {
  try {
    plan.value = await api.get<EngagementPlan>(`/api/engagement/plan?mode=${mode.value}`)
  } catch {
    plan.value = null
  }
}

watch(visible, open => {
  if (!open) return
  name.value = ''
  brief.value = { entity: '', period: '' }
  error.value = ''
  void loadPlan()
})
watch(mode, () => { if (visible.value) void loadPlan() })

async function create(withImport: boolean) {
  if (!canCreate.value) return
  busy.value = true
  error.value = ''
  try {
    const workspace = await api.post<{ id: string }>('/api/workspaces', {
      name: name.value,
    })
    // Optional engagement details are only written when supplied.
    if (brief.value.entity?.trim() || brief.value.period?.trim()) {
      await api.post(`/api/workspaces/${workspace.id}/engagement/brief`, brief.value)
    }
    visible.value = false
    emit('created', { id: workspace.id, withImport })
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
    header="New engagement"
    :closable="!busy"
    :style="{ width: 'min(34rem, 96vw)' }"
    :contentStyle="{ maxHeight: '80vh', overflow: 'auto' }"
  >
    <div class="brief">
      <section class="fields">
        <label class="field">
          <span>Engagement name</span>
          <InputText v-model="name" placeholder="e.g. FY26 Procurement Audit" autofocus />
        </label>

        <UiAdvancedSection title="More detail" description="Optional — the agent infers what it can">
          <div class="more">
            <label class="field"><span>Entity</span><InputText v-model="brief.entity" placeholder="Global Bank" /></label>
            <label class="field"><span>Period</span><InputText v-model="brief.period" placeholder="1 Apr 2025 – 31 Mar 2026" /></label>
          </div>
        </UiAdvancedSection>

        <label class="field">
          <span>How should the agent work?</span>
          <SelectButton v-model="mode" :options="modeOptions" optionLabel="label" optionValue="value" :allowEmpty="false" size="small" />
        </label>

        <p v-if="plan" class="destination" :class="{ warn: !plan.destination.configured }">
          <i :class="plan.destination.local ? 'aw-icon aw-icon-monitor' : 'aw-icon aw-icon-cloud'" />
          {{ plan.destination.summary }}
          <em v-if="plan.destination.model">{{ plan.destination.model }}</em>
        </p>

        <p v-if="error" class="error">{{ error }}</p>
      </section>
    </div>

    <template #footer>
      <div class="footer">
        <Button label="Cancel" severity="secondary" text :disabled="busy" @click="visible = false" />
        <span class="grow" />
        <Button label="Create only" severity="secondary" outlined size="small" :disabled="!canCreate" @click="create(false)" />
        <Button
          label="Create and add files"
          icon="aw-icon aw-icon-arrow-right"
          iconPos="right"
          size="small"
          :loading="busy"
          :disabled="!canCreate"
          @click="create(true)"
        />
      </div>
    </template>
  </Dialog>
</template>

<style scoped>
.brief { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.4rem; align-items: start; }
.destination { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0.35rem; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.destination.warn { color: var(--aw-warn); }
.destination i { padding-top: 0.15rem; color: var(--aw-muted); }
.destination em { display: block; width: 100%; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-style: normal; }
.fields { display: grid; gap: 0.85rem; }
.field { display: grid; gap: 0.3rem; }
.field > span { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 700; }
.field small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.field :deep(.p-inputtext), .field :deep(.p-textarea) { width: 100%; }
.more { display: grid; grid-template-columns: 1fr 1fr; gap: 0.7rem; }
.error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-sm); }

.footer { display: flex; align-items: center; gap: 0.5rem; width: 100%; }
.grow { flex: 1; }

@media (max-width: 860px) {
  .more { grid-template-columns: 1fr; }
}
</style>
