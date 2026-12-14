<script setup lang="ts">
import { computed, ref, watch } from 'vue'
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
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import type { KnowledgePack, MarkdownTemplate, MemoPlanning, WorkspaceSummary } from '../../types'
import CriteriaSources from '../registers/CriteriaSources.vue'

/**
 * Engagement Setup (docs/ui-redesign.md §4.4, Phase 3): one predictable home
 * for engagement-wide configuration that used to be scattered across four
 * pages — Scope & Criteria, all 8 Markdown Templates, and Knowledge Packs.
 */

type SetupTab = 'scope' | 'templates' | 'knowledge'

const TEMPLATES: ReadonlyArray<{ name: string; label: string; description: string }> = [
  { name: 'apm', label: 'Planning memorandum', description: 'Sections and structure for the Audit Planning Memorandum.' },
  { name: 'rcm', label: 'RCM — risks', description: 'Risk drafting guidance for Risk & Control Matrix generation.' },
  { name: 'rcm_controls', label: 'RCM — controls', description: 'Control drafting guidance for matrix rows.' },
  { name: 'rcm_attributes', label: 'RCM — attributes', description: 'Control attribute fields and rating conventions.' },
  { name: 'interview', label: 'Interview guide', description: 'Walkthrough and stakeholder interview structure.' },
  { name: 'workpaper', label: 'Working paper', description: 'Section contract for generated test working papers.' },
  { name: 'finding', label: 'Finding narrative', description: 'Required ## headings enforced for finding completeness.' },
  { name: 'report', label: 'Audit report', description: 'Sections and framing for the draft audit report.' },
]

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()

const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()

const base = computed(() => `/api/workspaces/${props.workspace.id}`)

const tab = computed<SetupTab>(() => {
  const value = String(route.query.tab ?? '')
  return value === 'templates' || value === 'knowledge' ? value : 'scope'
})

function setTab(next: SetupTab, extra: Record<string, string> = {}) {
  void nav.push('setup', { tab: next, ...extra })
}

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

/* --- Tab 1: Scope & Criteria --------------------------------------------- */
const entity = ref('')
const period = ref('')
const savedEntity = ref('')
const savedPeriod = ref('')
const scopeLoading = ref(false)
const scopeSaving = ref(false)
const briefDirty = computed(() => entity.value.trim() !== savedEntity.value || period.value.trim() !== savedPeriod.value)

async function loadScope() {
  scopeLoading.value = true
  try {
    const data = await api.get<MemoPlanning>(`${base.value}/planning?view=memo`)
    const ctx = data.planning?.context ?? {}
    entity.value = savedEntity.value = String(ctx.entity ?? '')
    period.value = savedPeriod.value = String(ctx.period ?? '')
  } catch (error) {
    fail('Could not load engagement details', error)
  } finally {
    scopeLoading.value = false
  }
}

async function saveScope() {
  scopeSaving.value = true
  try {
    await api.patch(`${base.value}/planning`, {
      context: { entity: entity.value.trim(), period: period.value.trim() },
    })
    savedEntity.value = entity.value.trim()
    savedPeriod.value = period.value.trim()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Engagement brief saved', life: 3000 })
  } catch (error) {
    fail('Could not save engagement brief', error)
  } finally {
    scopeSaving.value = false
  }
}

/* --- Tab 2: Templates (all 8 TEMPLATE_NAMES) ----------------------------- */
const selectedTemplate = computed(() => {
  const asked = String(route.query.template ?? '')
  return TEMPLATES.some(item => item.name === asked) ? asked : TEMPLATES[0].name
})
const currentTemplateMeta = computed(() => TEMPLATES.find(item => item.name === selectedTemplate.value) ?? TEMPLATES[0])
const templateData = ref<MarkdownTemplate | null>(null)
const templateDraft = ref('')
const templateLoading = ref(false)
const templateSaving = ref(false)
const templateDirty = computed(() => Boolean(templateData.value) && templateDraft.value !== templateData.value!.markdown)

let templateSeq = 0
async function loadTemplate(name: string) {
  const seq = ++templateSeq
  templateLoading.value = true
  try {
    const data = await api.get<MarkdownTemplate>(`${base.value}/templates/${encodeURIComponent(name)}`)
    if (seq === templateSeq) {
      templateData.value = data
      templateDraft.value = data.markdown
    }
  } catch (error) {
    if (seq === templateSeq) fail('Could not load template', error)
  } finally {
    if (seq === templateSeq) templateLoading.value = false
  }
}

function pickTemplate(name: string) {
  void nav.replace('setup', { tab: 'templates', template: name })
}

async function saveTemplate(reset = false) {
  templateSaving.value = true
  try {
    const data = await api.put<MarkdownTemplate>(`${base.value}/templates/${encodeURIComponent(selectedTemplate.value)}`, {
      markdown: reset ? null : templateDraft.value,
      reset,
    })
    templateData.value = data
    templateDraft.value = data.markdown
    emit('changed')
    toast.add({ severity: 'success', summary: reset ? 'Template reset to default' : 'Template saved', life: 3000 })
  } catch (error) {
    fail(reset ? 'Could not reset template' : 'Could not save template', error)
  } finally {
    templateSaving.value = false
  }
}

/* --- Tab 3: Knowledge Packs ---------------------------------------------- */
const packs = ref<KnowledgePack[]>([])
const packsLoading = ref(false)
const packBusy = ref(false)
const packInput = ref<HTMLInputElement | null>(null)
const uploadScope = ref<'workspace' | 'reusable'>('workspace')
const uploadScopeOptions = [
  { label: 'This engagement', value: 'workspace' },
  { label: 'Reusable', value: 'reusable' },
]
const packSearch = ref('')
const packSearchBusy = ref(false)
const packResults = ref<Array<{ citation?: string; excerpt?: string; pack_name?: string }>>([])

interface PackDetail extends KnowledgePack {
  markdown: string
}
const editingPack = ref<PackDetail | null>(null)
const packEditName = ref('')
const packEditMarkdown = ref('')

async function loadPacks() {
  packsLoading.value = true
  try {
    const data = await api.get<{ items: KnowledgePack[] }>(`${base.value}/knowledge-packs`)
    packs.value = data.items ?? []
  } catch (error) {
    fail('Could not load knowledge packs', error)
  } finally {
    packsLoading.value = false
  }
}

async function uploadPack(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  packBusy.value = true
  try {
    await api.uploadOne(`${base.value}/knowledge-packs`, file, {
      name: file.name.replace(/\.[^.]+$/, ''),
      scope: uploadScope.value,
    })
    await loadPacks()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Knowledge pack uploaded', life: 3000 })
  } catch (error) {
    fail('Could not upload knowledge pack', error)
  } finally {
    packBusy.value = false
  }
}

async function searchPacks() {
  const query = packSearch.value.trim()
  if (!query) {
    packResults.value = []
    return
  }
  packSearchBusy.value = true
  try {
    const data = await api.get<{ items: Array<{ citation?: string; excerpt?: string; pack_name?: string }> }>(
      `${base.value}/knowledge-packs/search?q=${encodeURIComponent(query)}`,
    )
    packResults.value = data.items ?? []
  } catch (error) {
    fail('Search failed', error)
  } finally {
    packSearchBusy.value = false
  }
}

async function inspectPack(pack: KnowledgePack) {
  packBusy.value = true
  try {
    const detail = await api.get<PackDetail>(
      `${base.value}/knowledge-packs/${encodeURIComponent(pack.scope)}/${encodeURIComponent(pack.id)}`,
    )
    editingPack.value = detail
    packEditName.value = detail.name
    packEditMarkdown.value = detail.markdown ?? ''
  } catch (error) {
    fail('Could not open knowledge pack', error)
  } finally {
    packBusy.value = false
  }
}

async function savePack() {
  const pack = editingPack.value
  if (!pack) return
  packBusy.value = true
  try {
    await api.patch(
      `${base.value}/knowledge-packs/${encodeURIComponent(pack.scope)}/${encodeURIComponent(pack.id)}`,
      { name: packEditName.value.trim() || pack.name, markdown: packEditMarkdown.value },
    )
    editingPack.value = null
    await loadPacks()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Knowledge pack saved', life: 3000 })
  } catch (error) {
    fail('Could not save knowledge pack', error)
  } finally {
    packBusy.value = false
  }
}

function removePack(pack: KnowledgePack) {
  confirm.require({
    header: 'Delete knowledge pack',
    message: `Remove "${pack.name}" (${pack.scope})?`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      packBusy.value = true
      try {
        await api.del(`${base.value}/knowledge-packs/${encodeURIComponent(pack.scope)}/${encodeURIComponent(pack.id)}`)
        await loadPacks()
        emit('changed')
      } catch (error) {
        fail('Could not delete knowledge pack', error)
      } finally {
        packBusy.value = false
      }
    },
  })
}

watch(tab, current => {
  if (current === 'scope') void loadScope()
  else if (current === 'templates') void loadTemplate(selectedTemplate.value)
  else if (current === 'knowledge') void loadPacks()
}, { immediate: true })

watch(selectedTemplate, name => {
  if (tab.value === 'templates') void loadTemplate(name)
})
</script>

<template>
  <section class="setup-view">
    <header class="page-head">
      <h1>Engagement setup</h1>
      <nav class="tabs" aria-label="Engagement setup sections">
        <button type="button" :aria-pressed="tab === 'scope'" @click="setTab('scope')">Scope &amp; criteria</button>
        <button type="button" :aria-pressed="tab === 'templates'" @click="setTab('templates', { template: selectedTemplate })">Templates</button>
        <button type="button" :aria-pressed="tab === 'knowledge'" @click="setTab('knowledge')">Knowledge packs</button>
      </nav>
    </header>

    <!-- Tab 1: Scope & Criteria -->
    <div v-if="tab === 'scope'" class="setup-panel">
      <section class="card">
        <header class="card__head">
          <h2>Engagement brief</h2>
          <p class="aw-type-meta">Entity and audit period shared across Overview, planning, and reports.</p>
        </header>
        <div v-if="scopeLoading" class="aw-type-meta">
          <i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading…
        </div>
        <form v-else class="brief-form" @submit.prevent="saveScope">
          <div class="brief-grid">
            <label class="field">
              <span class="aw-label">Entity</span>
              <InputText v-model="entity" placeholder="e.g. Global Bank" :disabled="scopeSaving" />
            </label>
            <label class="field">
              <span class="aw-label">Period</span>
              <InputText v-model="period" placeholder="e.g. FY26 (1 Apr 2025 – 31 Mar 2026)" :disabled="scopeSaving" />
            </label>
          </div>
          <div class="actions">
            <Button type="submit" label="Save brief" icon="aw-icon aw-icon-save" size="small" :loading="scopeSaving" :disabled="!briefDirty" />
          </div>
        </form>
      </section>

      <section class="card">
        <header class="card__head">
          <h2>Report criteria</h2>
          <p class="aw-type-meta">Choose which matrices and requirement registers findings and the draft report draw from.</p>
        </header>
        <CriteriaSources :workspace-id="workspace.id" @changed="emit('changed')" />
      </section>
    </div>

    <!-- Tab 2: Templates -->
    <div v-else-if="tab === 'templates'" class="templates-layout">
      <nav class="template-list" aria-label="Markdown templates">
        <button
          v-for="item in TEMPLATES"
          :key="item.name"
          type="button"
          class="template-item"
          :class="{ active: item.name === selectedTemplate }"
          :aria-current="item.name === selectedTemplate ? 'page' : undefined"
          @click="pickTemplate(item.name)"
        >
          <strong>{{ item.label }}</strong>
          <small>{{ item.name }}.md</small>
        </button>
      </nav>

      <section class="card template-editor">
        <header class="template-head">
          <div>
            <h2>{{ currentTemplateMeta.label }}</h2>
            <p class="aw-type-meta">{{ currentTemplateMeta.description }}</p>
          </div>
          <Tag
            v-if="templateData"
            :value="templateData.source === 'workspace' ? 'Workspace override' : 'Default'"
            :severity="templateData.source === 'workspace' ? 'info' : 'secondary'"
          />
        </header>
        <div v-if="templateLoading && !templateData" class="aw-type-meta">
          <i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading template…
        </div>
        <template v-else-if="templateData">
          <Textarea v-model="templateDraft" class="code" rows="20" auto-resize :disabled="templateSaving" aria-label="Template Markdown" />
          <div class="actions">
            <Button label="Save template" icon="aw-icon aw-icon-save" size="small" :loading="templateSaving" :disabled="!templateDirty" @click="saveTemplate(false)" />
            <Button
              v-if="templateDirty"
              label="Discard"
              size="small"
              outlined
              severity="secondary"
              :disabled="templateSaving"
              @click="templateDraft = templateData.markdown"
            />
            <span class="grow" />
            <Button
              v-if="templateData.source === 'workspace'"
              label="Reset to default"
              size="small"
              outlined
              severity="secondary"
              :disabled="templateSaving"
              @click="saveTemplate(true)"
            />
          </div>
        </template>
      </section>
    </div>

    <!-- Tab 3: Knowledge Packs -->
    <div v-else class="setup-panel">
      <section class="card">
        <header class="card__head">
          <h2>Methodology &amp; knowledge packs</h2>
          <p class="aw-type-meta">Firm guidance and methodology documents searchable across the engagement.</p>
        </header>
        <div class="pack-toolbar">
          <input ref="packInput" type="file" hidden accept=".md,.markdown,.txt" @change="uploadPack" />
          <SelectButton v-model="uploadScope" :options="uploadScopeOptions" option-label="label" option-value="value" :allow-empty="false" size="small" />
          <Button label="Upload Markdown pack" icon="aw-icon aw-icon-upload" size="small" :loading="packBusy" @click="packInput?.click()" />
          <span class="grow" />
          <InputText v-model="packSearch" type="search" size="small" placeholder="Search methodology…" aria-label="Search methodology" @keyup.enter="searchPacks" />
          <Button label="Search" icon="aw-icon aw-icon-search" size="small" severity="secondary" outlined :loading="packSearchBusy" @click="searchPacks" />
        </div>

        <div v-if="packResults.length" class="search-results">
          <div class="search-results__head">
            <span class="aw-label">Cited sections ({{ packResults.length }})</span>
            <Button label="Clear" size="small" text severity="secondary" @click="packResults = []" />
          </div>
          <article v-for="(result, index) in packResults" :key="index" class="search-hit">
            <strong>{{ result.citation || result.pack_name }}</strong>
            <p>{{ result.excerpt }}</p>
          </article>
        </div>

        <div v-if="packsLoading && !packs.length" class="aw-type-meta">
          <i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading knowledge packs…
        </div>
        <p v-else-if="!packs.length" class="aw-type-meta">No knowledge packs uploaded yet.</p>
        <ul v-else class="pack-list">
          <li v-for="pack in packs" :key="`${pack.scope}:${pack.id}`" class="pack-row">
            <div class="pack-row__copy">
              <div class="pack-row__head">
                <strong>{{ pack.name }}</strong>
                <Tag :value="pack.scope === 'reusable' ? 'Reusable' : 'Workspace'" severity="secondary" />
              </div>
              <span class="aw-type-meta">Version {{ pack.version }}<template v-if="pack.updated"> · updated {{ pack.updated }}</template></span>
            </div>
            <Button label="Edit" icon="aw-icon aw-icon-pencil" size="small" text severity="secondary" :disabled="packBusy" @click="inspectPack(pack)" />
            <Button icon="aw-icon aw-icon-trash-2" size="small" text severity="danger" :aria-label="`Delete ${pack.name}`" :disabled="packBusy" @click="removePack(pack)" />
          </li>
        </ul>
      </section>
    </div>

    <Dialog
      :visible="Boolean(editingPack)"
      modal
      header="Edit knowledge pack"
      :closable="!packBusy"
      :style="{ width: 'min(48rem, 96vw)' }"
      @update:visible="value => { if (!value) editingPack = null }"
    >
      <form v-if="editingPack" class="brief-form" @submit.prevent="savePack">
        <label class="field">
          <span class="aw-label">Name</span>
          <InputText v-model="packEditName" :disabled="packBusy" />
        </label>
        <label class="field">
          <span class="aw-label">Markdown</span>
          <Textarea v-model="packEditMarkdown" class="code" rows="16" auto-resize :disabled="packBusy" />
        </label>
        <div class="actions">
          <span class="grow" />
          <Button label="Cancel" size="small" outlined severity="secondary" :disabled="packBusy" @click="editingPack = null" />
          <Button type="submit" label="Save" icon="aw-icon aw-icon-save" size="small" :loading="packBusy" />
        </div>
      </form>
    </Dialog>
  </section>
</template>

<style scoped>
.setup-view { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.tabs {
  flex: 1 0 100%; display: flex; flex-wrap: wrap; gap: 0.25rem 1.25rem;
  border-bottom: 1px solid var(--aw-border);
}
.tabs button {
  padding: 0.45rem 0 0.6rem;
  border: 0; border-bottom: 2px solid transparent;
  background: none; color: var(--aw-muted);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 500; cursor: pointer;
}
.tabs button[aria-pressed='true'], .tabs button:hover {
  color: var(--aw-teal-strong); border-color: currentColor;
}

.setup-panel { display: flex; flex-direction: column; gap: 1rem; max-width: 56rem; }
.card {
  display: flex; flex-direction: column; gap: 0.85rem;
  padding: 1.1rem 1.25rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.card__head h2, .template-head h2 { margin: 0; font-size: var(--aw-text-md); color: var(--aw-ink-strong); }
.card__head p, .template-head p { margin: 0.2rem 0 0; }

.brief-form { display: flex; flex-direction: column; gap: 0.85rem; }
.brief-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr)); gap: 0.85rem; }
.field { display: flex; flex-direction: column; gap: 0.3rem; }
.actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }

.templates-layout {
  display: grid; grid-template-columns: 14rem minmax(0, 1fr); gap: 1rem; align-items: start;
}
.template-list {
  display: flex; flex-direction: column; gap: 0.2rem;
  padding: 0.35rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.template-item {
  display: flex; flex-direction: column; gap: 0.1rem;
  padding: 0.5rem 0.65rem;
  border: 0; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink);
  font: inherit; text-align: left; cursor: pointer;
}
.template-item:hover { background: var(--aw-panel-wash); }
.template-item.active { background: var(--aw-teal-soft); color: var(--aw-teal-strong); }
.template-item strong { font-size: var(--aw-text-sm); font-weight: 600; }
.template-item small { font-family: var(--aw-font-mono); font-size: var(--aw-text-2xs); color: var(--aw-muted); }
.template-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
.code { width: 100%; font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); }

.pack-toolbar { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
.pack-list { margin: 0; padding: 0; list-style: none; border-top: 1px solid var(--aw-border); }
.pack-row {
  display: flex; align-items: center; gap: 0.5rem;
  padding: 0.65rem 0; border-bottom: 1px solid var(--aw-border);
}
.pack-row__copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 0.15rem; }
.pack-row__head { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
.search-results {
  display: flex; flex-direction: column; gap: 0.45rem;
  padding: 0.75rem; border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control); background: var(--aw-canvas);
}
.search-results__head { display: flex; align-items: center; justify-content: space-between; }
.search-hit { display: flex; flex-direction: column; gap: 0.2rem; }
.search-hit strong { font-size: var(--aw-text-xs); color: var(--aw-ink-strong); }
.search-hit p { margin: 0; font-size: var(--aw-text-xs); color: var(--aw-ink-soft); }

@media (max-width: 52rem) {
  .templates-layout { grid-template-columns: minmax(0, 1fr); }
}
</style>
