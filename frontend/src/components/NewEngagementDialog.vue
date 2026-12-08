<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import SelectButton from 'primevue/selectbutton'

import { api, ApiError } from '../api'
import type { AgentMode } from '../composables/useAgentRun'
import { useShellLayout } from '../composables/useShellLayout'
import type { EngagementBrief, EngagementPlan } from '../types'
import UiAdvancedSection from './ui/UiAdvancedSection.vue'

/**
 * Brief the agent instead of naming a folder.
 *
 * Start with the engagement name and add evidence. Planning context is then
 * assembled from the engagement material instead of requiring an auditor to
 * define an objective or scope before the workspace exists.
 *
 * The panel underneath states what the agent will do, where it will stop, where
 * requests go, and what past runs cost. Every line is read from the backend;
 * nothing here is illustrative.
 */

const visible = defineModel<boolean>('visible', { required: true })
/**
 * The binder layout (docs/ui-redesign.md §8, Phase 1) states no plan: the plan
 * here is a full controls audit's, and an engagement there is whatever its
 * files make it — a checklist, a gap assessment, a data review. Where the
 * agent's requests go is still said, since it holds for any of them.
 */
const { binder } = useShellLayout()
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
    :style="{ width: binder ? 'min(34rem, 96vw)' : 'min(56rem, 96vw)' }"
    :contentStyle="{ maxHeight: '80vh', overflow: 'auto' }"
  >
    <div class="brief" :class="{ 'brief--single': binder }">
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

        <p v-if="binder && plan" class="destination" :class="{ warn: !plan.destination.configured }">
          <i :class="plan.destination.local ? 'aw-icon aw-icon-monitor' : 'aw-icon aw-icon-cloud'" />
          {{ plan.destination.summary }}
          <em v-if="plan.destination.model">{{ plan.destination.model }}</em>
        </p>

        <p v-if="error" class="error">{{ error }}</p>
      </section>

      <aside v-if="plan && !binder" class="proposal">
        <h4>Here's what I'd do</h4>

        <!-- Grouped, because the twenty capability titles underneath are the
             pipeline's vocabulary: read as one flat list they are a build log.
             The steps stay one disclosure away for anyone who wants them. -->
        <ol class="phases">
          <li v-for="phase in plan.phases" :key="phase.id">
            <p class="phase-head">
              <strong>{{ phase.title }}</strong>
              <small>{{ phase.steps.length }} steps</small>
            </p>
            <p class="phase-summary">{{ phase.summary }}</p>
          </li>
        </ol>

        <UiAdvancedSection :title="`All ${plan.outcomes.length} steps`" description="In the order they would run" icon="aw-icon aw-icon-list">
          <ol class="outcomes">
            <li v-for="outcome in plan.outcomes" :key="outcome.capability">{{ outcome.title }}</li>
          </ol>
        </UiAdvancedSection>

        <p class="gate"><i class="aw-icon aw-icon-circle-pause" />{{ plan.gates.summary }}</p>

        <div class="facts">
          <p :class="{ warn: !plan.destination.configured }">
            <i :class="plan.destination.local ? 'aw-icon aw-icon-monitor' : 'aw-icon aw-icon-cloud'" />
            {{ plan.destination.summary }}
            <em v-if="plan.destination.model">{{ plan.destination.model }}</em>
          </p>

          <p v-if="plan.estimate.state === 'measured'">
            <i class="aw-icon aw-icon-clock" />
            About {{ plan.estimate.median_minutes }} minutes and
            {{ plan.estimate.median_model_calls }} model calls, from
            {{ plan.estimate.runs_observed }} {{ plan.estimate.basis }}.
            <em>{{ plan.estimate.caveat }}</em>
          </p>
          <p v-else>
            <i class="aw-icon aw-icon-clock" />
            {{ plan.estimate.reason }}
          </p>
        </div>
      </aside>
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
.brief { display: grid; grid-template-columns: minmax(0, 1fr) 19rem; gap: 1.4rem; align-items: start; }
.brief--single { grid-template-columns: minmax(0, 1fr); }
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

.proposal { padding: 0.9rem 1rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-canvas); }
.proposal h4 { margin: 0 0 0.6rem; font-size: var(--aw-text-sm); }
.phases { display: grid; gap: 0.6rem; margin: 0 0 0.8rem; padding: 0; list-style: none; }
.phase-head { display: flex; align-items: baseline; gap: 0.4rem; margin: 0; }
.phase-head strong { font-size: var(--aw-text-sm); }
.phase-head small { margin-left: auto; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-variant-numeric: tabular-nums; }
.phase-summary { margin: 0.1rem 0 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.45; }

.outcomes { margin: 0; padding-left: 1.1rem; display: grid; gap: 0.15rem; }
.outcomes li { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.4; }
.outcomes li::marker { color: var(--aw-teal); font-variant-numeric: tabular-nums; }

.gate { display: flex; align-items: flex-start; gap: 0.35rem; margin: 0.8rem 0 0; padding: 0.5rem 0.6rem; border-left: 3px solid var(--aw-warn); border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0; background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-xs); line-height: 1.45; }
.gate i { padding-top: 0.1rem; }

.facts { display: grid; gap: 0.5rem; margin-top: 0.8rem; padding-top: 0.7rem; border-top: 1px solid var(--aw-border); }
.facts p { display: flex; align-items: flex-start; gap: 0.35rem; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.facts p.warn { color: var(--aw-warn); }
.facts i { padding-top: 0.15rem; color: var(--aw-muted); }
.facts em { display: block; width: 100%; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-style: normal; }

.footer { display: flex; align-items: center; gap: 0.5rem; width: 100%; }
.grow { flex: 1; }

@media (max-width: 860px) {
  .brief { grid-template-columns: minmax(0, 1fr); }
  .more { grid-template-columns: 1fr; }
}
</style>
