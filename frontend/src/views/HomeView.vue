<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Card from 'primevue/card'
import Dialog from 'primevue/dialog'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Skeleton from 'primevue/skeleton'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'
import type { MenuItem } from 'primevue/menuitem'

import { api } from '../api'
import type { TrashedWorkspace, WorkspaceListItem, WorkspaceSummary } from '../types'
import NewEngagementDialog from '../components/NewEngagementDialog.vue'
import WorkspaceProgress from '../components/WorkspaceProgress.vue'
import UiOverflowMenu from '../components/ui/UiOverflowMenu.vue'
import UiViewModeToggle from '../components/ui/UiViewModeToggle.vue'
import WorkspaceDetailsDialog from '../components/home/WorkspaceDetailsDialog.vue'
import WorkspaceTable from '../components/home/WorkspaceTable.vue'
import WorkspaceTrash from '../components/home/WorkspaceTrash.vue'
import {
  SORT_OPTIONS,
  briefLine,
  formatExact,
  formatWhen,
  indexWorkspaces,
  rememberSort,
  rememberView,
  storedSort,
  storedView,
} from '../components/home/workspaceIndex'

const router = useRouter()
const confirm = useConfirm()
const toast = useToast()

const workspaces = ref<WorkspaceListItem[]>([])
const trashed = ref<TrashedWorkspace[]>([])
const loading = ref(true)
const showCreate = ref(false)

const showCreatePlan = ref(false)
const newPlanName = ref('')
const newPlanDesc = ref('')
const creatingPlan = ref(false)

// Find, order and lay out: remembered per browser, since a long list is
// read the same way each visit.
const query = ref('')
const sort = ref(storedSort())
const view = ref(storedView())
watch(sort, rememberSort)
watch(view, rememberView)
const searchInput = ref<{ $el: HTMLInputElement } | null>(null)

const allEngagements = computed(() => workspaces.value.filter(w => w.kind !== 'audit_plan'))
const allPlans = computed(() => workspaces.value.filter(w => w.kind === 'audit_plan'))
const engagements = computed(() => indexWorkspaces(allEngagements.value, query.value, sort.value))
const auditPlans = computed(() => indexWorkspaces(allPlans.value, query.value, sort.value))
const searching = computed(() => Boolean(query.value.trim()))

const detailsVisible = ref(false)
const detailsMode = ref<'edit' | 'duplicate'>('edit')
const detailsTarget = ref<WorkspaceListItem | null>(null)
const takenNames = computed(() => workspaces.value.map(w => w.name))

async function load() {
  loading.value = workspaces.value.length === 0
  try {
    const [listed, bin] = await Promise.all([
      api.get<WorkspaceListItem[]>('/api/workspaces'),
      // The trash is an aside: a failure to read it leaves the list standing.
      api.get<TrashedWorkspace[]>('/api/workspace-trash').catch(() => [] as TrashedWorkspace[]),
    ])
    workspaces.value = listed
    trashed.value = bin
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to load workspaces', detail: String(error), life: 5000 })
  } finally {
    loading.value = false
  }
}

function hrefOf(ws: Pick<WorkspaceListItem, 'id' | 'kind'>) {
  return ws.kind === 'audit_plan' ? `/plan/${ws.id}` : `/workspace/${ws.id}`
}

// A new engagement lands on the import dialog rather than an empty console:
// the agent needs the audit folder before any of its plan can start.
async function onCreated({ id, withImport }: { id: string; withImport: boolean }) {
  await router.push({ path: `/workspace/${id}`, query: withImport ? { import: '1' } : {} })
}

async function createAuditPlan() {
  const name = newPlanName.value.trim()
  if (!name) return
  creatingPlan.value = true
  try {
    const created = await api.post<WorkspaceSummary>('/api/workspaces', {
      name,
      description: newPlanDesc.value.trim(),
      kind: 'audit_plan',
    })
    showCreatePlan.value = false
    newPlanName.value = ''
    newPlanDesc.value = ''
    await router.push(`/plan/${created.id}`)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to create audit plan', detail: String(error), life: 5000 })
  } finally {
    creatingPlan.value = false
  }
}

function openDetails(ws: WorkspaceListItem, mode: 'edit' | 'duplicate') {
  detailsTarget.value = ws
  detailsMode.value = mode
  detailsVisible.value = true
}

async function onDetailsSaved({ mode }: { id: string; mode: 'edit' | 'duplicate' }) {
  const name = detailsTarget.value?.name ?? ''
  await load()
  toast.add({
    severity: 'success',
    summary: mode === 'duplicate' ? `Duplicated "${name}"` : 'Details saved',
    life: 3000,
  })
}

function moveToTrash(ws: WorkspaceListItem) {
  const label = ws.kind === 'audit_plan' ? 'audit plan' : 'engagement'
  confirm.require({
    header: `Delete ${label}`,
    message: `Move "${ws.name}" to the trash? You can restore it from Recently deleted.`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Move to trash', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`/api/workspaces/${ws.id}`)
        toast.add({ severity: 'info', summary: `Moved "${ws.name}" to the trash`, life: 3000 })
      } catch (error) {
        toast.add({ severity: 'error', summary: 'Failed to delete', detail: String(error), life: 5000 })
      }
      await load()
    },
  })
}

async function restore(ws: TrashedWorkspace) {
  try {
    await api.post(`/api/workspace-trash/${ws.id}/restore`)
    toast.add({ severity: 'success', summary: `Restored "${ws.name}"`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to restore', detail: String(error), life: 5000 })
  }
  await load()
}

async function purge(items: TrashedWorkspace[]) {
  for (const ws of items) {
    try {
      await api.del(`/api/workspace-trash/${ws.id}`)
    } catch (error) {
      toast.add({ severity: 'error', summary: `Failed to delete "${ws.name}"`, detail: String(error), life: 5000 })
    }
  }
  await load()
}

function openInNewTab(ws: WorkspaceListItem) {
  window.open(router.resolve(hrefOf(ws)).href, '_blank', 'noopener')
}

function workspaceActions(ws: WorkspaceListItem): MenuItem[] {
  const isPlan = ws.kind === 'audit_plan'
  return [
    { label: 'Open in new tab', icon: 'aw-icon aw-icon-external-link', command: () => openInNewTab(ws) },
    { label: 'Edit details', icon: 'aw-icon aw-icon-pencil', command: () => openDetails(ws, 'edit') },
    // A plan links to engagements by id; a copy would claim the same ones.
    ...(isPlan ? [] : [{ label: 'Duplicate', icon: 'aw-icon aw-icon-copy', command: () => openDetails(ws, 'duplicate') }]),
    { separator: true },
    { label: 'Delete', icon: 'aw-icon aw-icon-trash-2', command: () => moveToTrash(ws) },
  ]
}

// "/" finds, as on most index pages, unless the person is typing somewhere.
function onKey(event: KeyboardEvent) {
  if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return
  const target = event.target as HTMLElement | null
  if (target?.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')) return
  const input = searchInput.value?.$el
  if (!input) return
  event.preventDefault()
  input.focus()
}

onMounted(() => {
  void load()
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="page">
    <div class="home-hero">
      <div>
        <h1>Engagements <span v-if="allEngagements.length" class="aw-figure hero-count">{{ allEngagements.length }}</span></h1>
      </div>
      <!-- One primary action per screen. While the list is empty the empty
           state below owns it; a hero button here made two. -->
      <Button v-if="allEngagements.length" label="New engagement" icon="aw-icon aw-icon-plus" @click="showCreate = true" />
    </div>

    <div v-if="!loading && workspaces.length" class="toolbar">
      <IconField class="search">
        <InputIcon class="aw-icon aw-icon-search" />
        <InputText
          ref="searchInput"
          v-model="query"
          size="small"
          placeholder="Search name, entity, period…"
          aria-label="Search engagements and audit plans"
          aria-keyshortcuts="/"
          maxlength="200"
          @keydown.esc="query = ''"
        />
      </IconField>
      <span class="toolbar-spacer" />
      <label class="sort-label">
        <span class="aw-type-meta">Sort by</span>
        <Select
          v-model="sort"
          :options="SORT_OPTIONS"
          optionLabel="label"
          optionValue="value"
          size="small"
          aria-label="Sort by"
        />
      </label>
      <UiViewModeToggle v-model="view" />
    </div>

    <div v-if="loading" class="loading-grid" role="status" aria-label="Loading engagements">
      <Skeleton v-for="n in 3" :key="n" height="12rem" borderRadius="var(--aw-radius-surface)" />
    </div>
    <div v-else-if="allEngagements.length === 0" class="empty-state">
      <div>
        <span class="empty-state-icon"><i class="aw-icon aw-icon-folder-open" /></span>
        <h3>Start your first engagement</h3>
        <p>Create an engagement and import your audit folder to begin.</p>
        <Button label="New engagement" icon="aw-icon aw-icon-plus" @click="showCreate = true" />
        <p class="empty-aside"><a href="/about.html">About <i class="aw-icon aw-icon-arrow-up-right" /></a></p>
      </div>
    </div>
    <p v-else-if="engagements.length === 0" class="no-match">
      No engagements match “{{ query.trim() }}”.
      <Button label="Clear search" severity="secondary" text size="small" @click="query = ''" />
    </p>

    <template v-if="!loading && engagements.length">
      <WorkspaceTable
        v-if="view === 'list'"
        v-model:sort="sort"
        :items="engagements"
        kind="audit"
        :actions="workspaceActions"
        :href-of="hrefOf"
      />
      <div v-else class="grid">
        <Card v-for="ws in engagements" :key="ws.id" class="ws-card">
          <template #title>
            <div class="card-title">
              <span class="workspace-icon"><i class="aw-icon aw-icon-briefcase" /></span>
              <RouterLink :to="hrefOf(ws)" class="workspace-name card-link" :title="ws.name">{{ ws.name }}</RouterLink>
              <i class="aw-icon aw-icon-arrow-up-right card-arrow" />
            </div>
          </template>
          <template #content>
            <p v-if="briefLine(ws)" class="brief" :title="briefLine(ws)">{{ briefLine(ws) }}</p>
            <p v-if="ws.description" class="desc" :title="ws.description">{{ ws.description }}</p>
            <div class="workspace-meta">
              <span><i class="aw-icon aw-icon-database" /> {{ ws.table_count }} table{{ ws.table_count === 1 ? '' : 's' }}</span>
              <span :title="`Modified ${formatExact(ws.modified || ws.created)} · created ${formatExact(ws.created)}`">
                <i class="aw-icon aw-icon-clock" /> {{ formatWhen(ws.modified || ws.created) }}
              </span>
            </div>
          </template>
          <template #footer>
            <div class="card-actions">
              <WorkspaceProgress :tables="ws.table_count" :progress="ws.progress" :overview="ws.overview_progress" />
              <span class="card-menu"><UiOverflowMenu :items="workspaceActions(ws)" :tooltip="`Actions for ${ws.name}`" /></span>
            </div>
          </template>
        </Card>
      </div>
    </template>

    <div class="section-header">
      <div>
        <h2>Audit plans <span v-if="allPlans.length" class="aw-figure hero-count">{{ allPlans.length }}</span></h2>
      </div>
      <Button
        label="New audit plan"
        icon="aw-icon aw-icon-plus"
        severity="secondary"
        outlined
        @click="showCreatePlan = true"
      />
    </div>

    <div v-if="!loading && allPlans.length === 0" class="plan-empty">
      <span>No annual audit plans yet. Create one to configure a risk methodology, score your universe, and build the yearly plan.</span>
    </div>
    <p v-else-if="!loading && searching && auditPlans.length === 0" class="no-match">
      No audit plans match “{{ query.trim() }}”.
    </p>

    <template v-if="!loading && auditPlans.length">
      <WorkspaceTable
        v-if="view === 'list'"
        v-model:sort="sort"
        :items="auditPlans"
        kind="audit_plan"
        :actions="workspaceActions"
        :href-of="hrefOf"
      />
      <div v-else class="grid">
        <Card v-for="ws in auditPlans" :key="ws.id" class="ws-card">
          <template #title>
            <div class="card-title">
              <span class="workspace-icon workspace-icon--plan"><i class="aw-icon aw-icon-clipboard-list" /></span>
              <RouterLink :to="hrefOf(ws)" class="workspace-name card-link" :title="ws.name">{{ ws.name }}</RouterLink>
              <i class="aw-icon aw-icon-arrow-up-right card-arrow" />
            </div>
          </template>
          <template #content>
            <p v-if="ws.description" class="desc" :title="ws.description">{{ ws.description }}</p>
            <div class="workspace-meta">
              <span v-if="ws.plan_summary?.latest_year">
                <i class="aw-icon aw-icon-calendar" /> {{ ws.plan_summary.latest_year }}
              </span>
              <span v-else>
                <i class="aw-icon aw-icon-calendar" /> No assessment yet
              </span>
              <span v-if="ws.plan_summary?.latest_year">
                {{ ws.plan_summary.completed_lines ?? 0 }} of {{ ws.plan_summary.planned_lines }} completed
              </span>
              <span v-if="(ws.plan_summary?.overdue_occurrences ?? 0) > 0" class="plan-overdue">
                {{ ws.plan_summary?.overdue_occurrences }} overdue
              </span>
              <span :title="`Modified ${formatExact(ws.modified || ws.created)}`">
                <i class="aw-icon aw-icon-clock" /> {{ formatWhen(ws.modified || ws.created) }}
              </span>
            </div>
          </template>
          <template #footer>
            <div class="card-actions">
              <div class="plan-badges">
                <template v-if="ws.plan_summary?.latest_year">
                  <Tag
                    v-for="(count, ratingId) in ws.plan_summary.rating_counts"
                    :key="ratingId"
                    :value="`${ratingId}: ${count}`"
                    severity="secondary"
                  />
                  <Tag v-if="ws.plan_summary.locked" value="Locked" severity="contrast" />
                </template>
                <Tag
                  v-else-if="ws.plan_summary?.has_methodology"
                  value="Methodology ready"
                  severity="info"
                />
                <Tag v-else value="Setup needed" severity="warn" />
              </div>
              <span class="card-menu"><UiOverflowMenu :items="workspaceActions(ws)" :tooltip="`Actions for ${ws.name}`" /></span>
            </div>
          </template>
        </Card>
      </div>
    </template>

    <WorkspaceTrash v-if="!loading && trashed.length" :items="trashed" @restore="restore" @purge="purge" />

    <NewEngagementDialog v-model:visible="showCreate" @created="onCreated" />
    <WorkspaceDetailsDialog
      v-model:visible="detailsVisible"
      :workspace="detailsTarget"
      :mode="detailsMode"
      :taken-names="takenNames"
      @saved="onDetailsSaved"
    />

    <Dialog
      v-model:visible="showCreatePlan"
      header="New audit plan"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <label class="field-label">
          <span>Audit function / universe name</span>
          <InputText
            v-model="newPlanName"
            placeholder="e.g. Financial Management Audit Plan"
            autofocus
            @keydown.enter="createAuditPlan"
          />
        </label>
        <label class="field-label">
          <span>Description (optional)</span>
          <Textarea v-model="newPlanDesc" rows="2" placeholder="Scope of this audit universe" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showCreatePlan = false" />
        <Button
          label="Create"
          icon="aw-icon aw-icon-plus"
          :loading="creatingPlan"
          :disabled="!newPlanName.trim()"
          @click="createAuditPlan"
        />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.home-hero {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  margin: 0.25rem 0 1.1rem;
  padding: 1.2rem 1.35rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: linear-gradient(118deg, var(--aw-panel) 0%, var(--aw-teal-soft) 130%);
}

h1 {
  margin: 0 0 0.4rem;
  font-size: var(--aw-text-2xl);
}

.home-lede { max-width: 58ch; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-base); line-height: 1.5; }
.empty-aside { margin: 0.9rem 0 0; font-size: var(--aw-text-sm); }
.empty-aside a { display: inline-flex; align-items: center; gap: 0.3rem; color: var(--aw-teal); text-decoration: none; }
.empty-aside a:hover { text-decoration: underline; }
.empty-aside i { font-size: var(--aw-text-2xs); }

.portfolio-strip { display: flex; align-items: stretch; margin-bottom: 1.2rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); overflow: hidden; }
.portfolio-strip > span { display: flex; flex-direction: column; min-width: 10rem; padding: 0.8rem 1.2rem; border-right: 1px solid var(--aw-border); }
.portfolio-strip strong { font-size: var(--aw-text-lg); font-weight: 600; color: var(--aw-ink); }
.portfolio-strip small { margin-top: 0.15rem; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }

.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 0.9rem;
}

.loading-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1rem; }
:deep(.ws-card) { position: relative; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); cursor: pointer; transition: transform .15s, border-color .15s, box-shadow .15s; }
:deep(.ws-card:hover),
:deep(.ws-card:focus-within) { transform: translateY(-2px); border-color: var(--aw-teal); box-shadow: var(--aw-shadow-md); }
/* The name is the card's link, stretched over the whole card, so the card is
   a real link (middle-click, open in new tab, keyboard) without nesting the
   actions menu inside an anchor. The menu sits above the stretch. */
.card-link { color: inherit; text-decoration: none; }
.card-link::after { content: ''; position: absolute; inset: 0; border-radius: inherit; }
.card-link:focus-visible { outline: none; }
.card-menu { position: relative; z-index: 1; }

.toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 0.6rem; margin: 0 0 0.9rem; }
.toolbar-spacer { flex: 1; }
.search { width: min(22rem, 100%); }
.search :deep(input) { width: 100%; }
.sort-label { display: inline-flex; align-items: center; gap: 0.45rem; }
.hero-count { margin-left: 0.35rem; color: var(--aw-muted); font-size: 0.7em; font-weight: 500; }
.no-match { display: flex; align-items: center; gap: 0.5rem; margin: 0; padding: 1rem 1.25rem; border: 1px dashed var(--aw-border); border-radius: var(--aw-radius-surface); color: var(--aw-muted); font-size: var(--aw-text-sm); }
.brief { margin: 0 0 0.3rem; overflow: hidden; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
:deep(.ws-card .p-card-body) { padding: 0.85rem 0.95rem 0.7rem; }
:deep(.ws-card .p-card-content) { padding-block: 0.55rem; }
:deep(.ws-card .p-card-footer) { padding-top: 0.55rem; border-top: 1px solid var(--aw-border); }

.card-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
}
.workspace-icon { display: grid; place-items: center; width: 2rem; height: 2rem; border-radius: var(--aw-radius-control); background: var(--aw-teal-soft); color: var(--aw-teal); font-size: var(--aw-text-base); }
.workspace-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--aw-text-md); }
.card-arrow { color: var(--aw-muted-strong); font-size: var(--aw-text-base); }

.desc {
  display: -webkit-box;
  margin: 0;
  overflow: hidden;
  color: var(--aw-ink-soft);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.workspace-meta { display: flex; flex-wrap: wrap; gap: 0.5rem 1rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.workspace-meta span { display: flex; align-items: center; gap: 0.3rem; }

.card-actions {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 0.6rem;
}
.card-actions > :first-child { flex: 1; min-width: 0; }

.empty {
  padding: 2rem 0;
}

.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  margin: 2rem 0 0.85rem;
  padding-top: 1.25rem;
  border-top: 1px solid var(--aw-border);
}

.section-header h2 {
  margin: 0;
  font-size: var(--aw-text-xl);
}

.plan-empty {
  padding: 1.1rem 1.25rem;
  border: 1px dashed var(--aw-border);
  border-radius: var(--aw-radius-surface);
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.workspace-icon--plan {
  background: var(--aw-panel-alt, var(--aw-teal-soft));
}

.plan-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  align-items: center;
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  font-size: var(--aw-text-sm);
  font-weight: 500;
}



@media (max-width: 720px) {
  .home-hero { flex-direction: column; }
  .portfolio-strip { overflow-x: auto; }
  .loading-grid { grid-template-columns: 1fr; }
  .toolbar-spacer { display: none; }
}
</style>
