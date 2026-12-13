<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import SelectButton from 'primevue/selectbutton'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { plural } from '../../format'
import type { AgentRun, WorkspaceSummary } from '../../types'
import SkillPanel from '../files/SkillPanel.vue'
import UiEmptyState from '../ui/UiEmptyState.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'

/**
 * First-class Skills surface (docs/ui-redesign.md §4.4, Phase 3): browse,
 * author, edit, accept, run, and delete workspace and reusable skills, lifted
 * out of the Files browser into its own destination under Toolkit & setup.
 */

interface SkillListItem {
  name: string
  scope: 'workspace' | 'reusable' | string
  description: string
  mode: 'single' | 'script' | 'over_notes'
  output_kind?: string
  inputs?: Array<{ name: string; kind: string; description?: string }>
  version: string
  versions: number
  status: 'draft' | 'accepted'
  updated?: string | null
}

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()

const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)

const skills = ref<SkillListItem[]>([])
const loading = ref(true)
const busy = ref(false)
const search = ref('')

const base = computed(() => `/api/workspaces/${props.workspace.id}`)
const selectedName = computed(() => String(route.query.skill ?? '').trim())
const selected = computed(() => skills.value.find(item => item.name === selectedName.value) ?? null)

const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  if (!term) return skills.value
  return skills.value.filter(item =>
    `${item.name} ${item.description} ${item.mode} ${item.scope}`.toLowerCase().includes(term),
  )
})

const draftCount = computed(() => skills.value.filter(item => item.status === 'draft').length)

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  loading.value = true
  try {
    const data = await api.get<{ items: SkillListItem[] }>(`${base.value}/skills`)
    if (seq === loadSeq) skills.value = data.items ?? []
  } catch (error) {
    if (seq === loadSeq) fail('Could not load skills', error)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function selectSkill(name: string) {
  void nav.push('skills', { skill: name })
}

function closeSkill() {
  void nav.replace('skills', {})
}

async function skillChanged(name: string) {
  await load()
  emit('changed')
  if (name && name !== selectedName.value) void nav.replace('skills', { skill: name })
}

onMounted(load)
watch(() => [props.workspace.id, props.workspace.revision], load)

/* --- create a new skill -------------------------------------------------- */
const createOpen = ref(false)
const newName = ref('')
const newDescription = ref('')
const newMode = ref<'single' | 'script' | 'over_notes'>('single')
const newScope = ref<'workspace' | 'reusable'>('workspace')
const modeOptions = [
  { label: 'Single prompt', value: 'single' },
  { label: 'Over notes', value: 'over_notes' },
  { label: 'Python script', value: 'script' },
]
const scopeOptions = [
  { label: 'This engagement', value: 'workspace' },
  { label: 'Reusable', value: 'reusable' },
]

function openCreate() {
  newName.value = ''
  newDescription.value = ''
  newMode.value = 'single'
  newScope.value = 'workspace'
  createOpen.value = true
}

function slug(raw: string): string {
  return raw.trim().toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '')
}

async function submitCreate() {
  const name = slug(newName.value)
  const description = newDescription.value.trim()
  if (!name || !description) return
  busy.value = true
  try {
    const inputsBlock = newMode.value === 'over_notes'
      ? 'inputs:\n  - name: source\n    kind: document\n    description: Documents to review\n'
      : ''
    const skillMd = `---\nname: ${name}\ndescription: ${description}\nmode: ${newMode.value}\n${inputsBlock}---\n\nWrite clear instructions for what this skill should produce.\n`
    const starterSchema = {
      type: 'object',
      properties: { summary: { type: 'string' } },
      required: ['summary'],
      additionalProperties: false,
    }
    const starterScript = 'import polars as pl\n\ndef run(tables, context):\n    return pl.DataFrame({"note": ["Replace with skill logic"]})\n'
    const saved = await api.put<{ name: string }>(`${base.value}/skills`, {
      skill_md: skillMd,
      schema: newMode.value === 'script' ? null : starterSchema,
      script: newMode.value === 'script' ? starterScript : null,
      scope: newScope.value,
    })
    createOpen.value = false
    await load()
    emit('changed')
    selectSkill(saved.name)
  } catch (error) {
    fail('Could not create skill', error)
  } finally {
    busy.value = false
  }
}

/* --- run a skill --------------------------------------------------------- */
const runOpen = ref(false)
const runInstruction = ref('')
const runInputs = ref('')

function openRun() {
  runInstruction.value = ''
  runInputs.value = ''
  runOpen.value = true
}

async function submitRun() {
  if (!selected.value) return
  busy.value = true
  try {
    const inputs = runInputs.value
      .split(/[\n,]+/)
      .map(value => value.trim())
      .filter(Boolean)
    const run = await api.post<AgentRun>(`${base.value}/skills/${encodeURIComponent(selected.value.name)}/run`, {
      instruction: runInstruction.value.trim() || undefined,
      inputs,
    })
    runOpen.value = false
    await agent.openRun(run.id)
    agent.openPanel()
    toast.add({ severity: 'info', summary: `Started ${selected.value.name}`, life: 3500 })
  } catch (error) {
    fail('Could not run skill', error)
  } finally {
    busy.value = false
  }
}

/* --- delete a skill ------------------------------------------------------ */
function deleteSkill() {
  const item = selected.value
  if (!item) return
  confirm.require({
    header: 'Delete skill',
    message: `Delete ${item.name} (${item.scope})? Its past outputs stay in Working files.`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      busy.value = true
      try {
        await api.del(`${base.value}/skills/${encodeURIComponent(item.name)}?scope=${encodeURIComponent(item.scope)}`)
        await load()
        emit('changed')
        closeSkill()
      } catch (error) {
        fail('Could not delete skill', error)
      } finally {
        busy.value = false
      }
    },
  })
}

const MODE_LABEL: Record<string, string> = {
  single: 'Single prompt',
  over_notes: 'Over notes',
  script: 'Script',
}
</script>

<template>
  <section class="skills-view">
    <template v-if="!selectedName">
      <header class="page-head">
        <h1>Skills</h1>
        <span v-if="!loading" class="aw-type-meta">
          {{ plural(skills.length, 'skill') }}<template v-if="draftCount"> · {{ draftCount }} awaiting acceptance</template>
        </span>
        <span class="grow" />
        <InputText v-model="search" type="search" size="small" class="search" placeholder="Search skills" aria-label="Search skills" />
        <Button icon="aw-icon aw-icon-refresh-cw" size="small" text severity="secondary" aria-label="Refresh skills" :loading="loading" @click="load" />
        <Button label="New skill" icon="aw-icon aw-icon-plus" size="small" @click="openCreate" />
      </header>

      <div v-if="loading && !skills.length" class="aw-type-meta">
        <i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading skills…
      </div>
      <UiEmptyState
        v-else-if="!skills.length"
        icon="aw-icon aw-icon-wand-sparkles"
        title="No skills yet"
        description="Author reusable audit procedures or ask the assistant to draft one for this engagement."
      >
        <Button label="New skill" icon="aw-icon aw-icon-plus" @click="openCreate" />
      </UiEmptyState>
      <p v-else-if="!filtered.length" class="aw-type-meta">No skills match your search.</p>
      <ul v-else class="skill-list">
        <li v-for="item in filtered" :key="`${item.scope}:${item.name}`">
          <button type="button" class="skill-row" @click="selectSkill(item.name)">
            <i class="aw-icon aw-icon-wand-sparkles skill-row__icon" aria-hidden="true" />
            <div class="skill-row__copy">
              <div class="skill-row__head">
                <strong class="skill-row__name">{{ item.name }}</strong>
                <Tag :value="MODE_LABEL[item.mode] ?? item.mode" severity="secondary" />
                <Tag :value="item.scope === 'reusable' ? 'Reusable' : 'Workspace'" severity="info" />
              </div>
              <p v-if="item.description" class="skill-row__desc">{{ item.description }}</p>
            </div>
            <UiStateIcon
              :state="item.status === 'accepted' ? 'done' : 'not_started'"
              :label="item.status === 'accepted' ? 'Accepted' : 'Draft, awaits acceptance'"
              show-label
            />
            <i class="aw-icon aw-icon-chevron-right skill-row__chev" aria-hidden="true" />
          </button>
        </li>
      </ul>
    </template>

    <div v-else class="detail">
      <div class="detail__nav">
        <button type="button" class="back" @click="closeSkill">
          <i class="aw-icon aw-icon-arrow-left" aria-hidden="true" />
          <span>Skills</span>
        </button>
      </div>

      <header class="detail__head">
        <i class="aw-icon aw-icon-wand-sparkles detail__icon" aria-hidden="true" />
        <div class="detail__copy">
          <div class="detail__title-row">
            <h2 class="aw-type-section">{{ selectedName }}</h2>
            <Tag v-if="selected" :value="MODE_LABEL[selected.mode] ?? selected.mode" severity="secondary" />
            <Tag v-if="selected" :value="selected.scope === 'reusable' ? 'Reusable' : 'Workspace'" severity="info" />
          </div>
        </div>
        <span class="grow" />
        <Button
          v-if="selected"
          label="Run skill"
          icon="aw-icon aw-icon-play"
          size="small"
          :disabled="busy || agent.isActive.value"
          @click="openRun"
        />
        <Button
          v-if="selected"
          label="Delete"
          icon="aw-icon aw-icon-trash-2"
          size="small"
          outlined
          severity="danger"
          :disabled="busy"
          @click="deleteSkill"
        />
      </header>

      <SkillPanel :workspace-id="workspace.id" :name="selectedName" @changed="skillChanged" />
    </div>

    <Dialog v-model:visible="createOpen" modal header="New skill" :closable="!busy" :style="{ width: 'min(30rem, 96vw)' }">
      <form class="form" @submit.prevent="submitCreate">
        <label class="field">
          <span class="aw-label">Name</span>
          <InputText v-model="newName" placeholder="e.g. approval-limits" autofocus :disabled="busy" />
          <small class="aw-type-meta">Lower-case letters, digits, and hyphens.</small>
        </label>
        <label class="field">
          <span class="aw-label">Description</span>
          <Textarea v-model="newDescription" rows="2" auto-resize placeholder="What question does this skill answer?" :disabled="busy" />
        </label>
        <div class="field">
          <span class="aw-label">Mode</span>
          <SelectButton v-model="newMode" :options="modeOptions" option-label="label" option-value="value" :allow-empty="false" size="small" />
        </div>
        <div class="field">
          <span class="aw-label">Scope</span>
          <SelectButton v-model="newScope" :options="scopeOptions" option-label="label" option-value="value" :allow-empty="false" size="small" />
        </div>
        <div class="form__actions">
          <Button label="Cancel" size="small" outlined severity="secondary" :disabled="busy" @click="createOpen = false" />
          <Button type="submit" label="Create" size="small" :loading="busy" :disabled="!slug(newName) || !newDescription.trim()" />
        </div>
      </form>
    </Dialog>

    <Dialog v-model:visible="runOpen" modal :header="`Run ${selectedName}`" :closable="!busy" :style="{ width: 'min(30rem, 96vw)' }">
      <form class="form" @submit.prevent="submitRun">
        <label class="field">
          <span class="aw-label">Instruction (optional)</span>
          <Textarea v-model="runInstruction" rows="3" auto-resize placeholder="Any specific focus or scope for this run…" :disabled="busy" autofocus />
        </label>
        <label class="field">
          <span class="aw-label">Target refs (optional)</span>
          <InputText v-model="runInputs" placeholder="e.g. document:D1, table:claims" :disabled="busy" />
          <small class="aw-type-meta">Comma-separated artifact refs, or leave blank to let the run choose.</small>
        </label>
        <div class="form__actions">
          <Button label="Cancel" size="small" outlined severity="secondary" :disabled="busy" @click="runOpen = false" />
          <Button type="submit" label="Run" icon="aw-icon aw-icon-play" size="small" :loading="busy" />
        </div>
      </form>
    </Dialog>
  </section>
</template>

<style scoped>
.skills-view { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.search { width: 14rem; }
.skill-list {
  margin: 0; padding: 0; list-style: none;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  overflow: hidden;
}
.skill-list li + li { border-top: 1px solid var(--aw-border); }
.skill-row {
  display: flex; align-items: center; gap: 0.75rem;
  width: 100%; padding: 0.75rem 0.9rem;
  border: 0; background: transparent; color: inherit;
  font: inherit; text-align: left; cursor: pointer;
}
.skill-row:hover { background: var(--aw-panel-wash); }
.skill-row:hover .skill-row__name { color: var(--aw-teal-strong); }
.skill-row__icon { color: var(--aw-teal); flex: none; }
.skill-row__copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 0.2rem; }
.skill-row__head { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
.skill-row__name { font-size: var(--aw-text-sm); font-weight: 600; color: var(--aw-ink-strong); }
.skill-row__desc { margin: 0; font-size: var(--aw-text-xs); color: var(--aw-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skill-row__chev { color: var(--aw-muted); flex: none; }

.detail { display: flex; flex-direction: column; gap: 0.75rem; min-width: 0; }
.detail__nav { display: flex; align-items: center; }
.back {
  display: inline-flex; align-items: center; gap: 0.35rem;
  padding: 0.25rem 0.5rem; margin-left: -0.5rem;
  border: 0; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer;
}
.back:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }
.detail__head { display: flex; align-items: center; gap: 0.625rem; flex-wrap: wrap; }
.detail__icon { color: var(--aw-teal); }
.detail__copy { display: flex; flex-direction: column; gap: 0.2rem; }
.detail__title-row { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
.detail__title-row h2 { margin: 0; }

.form { display: flex; flex-direction: column; gap: 0.85rem; }
.field { display: flex; flex-direction: column; gap: 0.3rem; }
.form__actions { display: flex; justify-content: flex-end; gap: 0.5rem; margin-top: 0.25rem; }
</style>
