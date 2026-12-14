<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Card from 'primevue/card'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Skeleton from 'primevue/skeleton'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'
import type { MenuItem } from 'primevue/menuitem'

import { api } from '../api'
import type { WorkspaceListItem, WorkspaceSummary } from '../types'
import NewEngagementDialog from '../components/NewEngagementDialog.vue'
import WorkspaceProgress from '../components/WorkspaceProgress.vue'
import UiOverflowMenu from '../components/ui/UiOverflowMenu.vue'

const router = useRouter()
const confirm = useConfirm()
const toast = useToast()

const workspaces = ref<WorkspaceListItem[]>([])
const loading = ref(true)
const showCreate = ref(false)

const showCreatePlan = ref(false)
const newPlanName = ref('')
const newPlanDesc = ref('')
const creatingPlan = ref(false)

const engagements = computed(() => workspaces.value.filter(w => w.kind !== 'audit_plan'))
const auditPlans = computed(() => workspaces.value.filter(w => w.kind === 'audit_plan'))

async function load() {
  loading.value = true
  try {
    workspaces.value = await api.get<WorkspaceListItem[]>('/api/workspaces')
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to load workspaces', detail: String(error), life: 5000 })
  } finally {
    loading.value = false
  }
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

function remove(ws: WorkspaceListItem) {
  const label = ws.kind === 'audit_plan' ? 'audit plan' : 'engagement'
  confirm.require({
    header: `Delete ${label}`,
    message: `Delete "${ws.name}" and all its files? This cannot be undone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      await api.del(`/api/workspaces/${ws.id}`)
      await load()
    },
  })
}

function workspaceActions(ws: WorkspaceListItem): MenuItem[] {
  return [{
    label: 'Delete',
    icon: 'aw-icon aw-icon-trash-2',
    command: () => remove(ws),
  }]
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="home-hero">
      <div>
        <h1>Engagements</h1>
      </div>
      <!-- One primary action per screen. While the list is empty the empty
           state below owns it; a hero button here made two. -->
      <Button v-if="engagements.length" label="New engagement" icon="aw-icon aw-icon-plus" @click="showCreate = true" />
    </div>

    <div v-if="loading" class="loading-grid" role="status" aria-label="Loading engagements">
      <Skeleton v-for="n in 3" :key="n" height="12rem" borderRadius="var(--aw-radius-surface)" />
    </div>
    <div v-else-if="engagements.length === 0" class="empty-state">
      <div>
        <span class="empty-state-icon"><i class="aw-icon aw-icon-folder-open" /></span>
        <h3>Start your first engagement</h3>
        <p>Create an engagement and import your audit folder to begin.</p>
        <Button label="New engagement" icon="aw-icon aw-icon-plus" @click="showCreate = true" />
        <p class="empty-aside"><a href="/about.html">About <i class="aw-icon aw-icon-arrow-up-right" /></a></p>
      </div>
    </div>

    <div v-if="!loading && engagements.length" class="grid">
      <Card v-for="ws in engagements" :key="ws.id" class="ws-card" @click="router.push(`/workspace/${ws.id}`)">
        <template #title>
          <div class="card-title">
            <span class="workspace-icon"><i class="aw-icon aw-icon-briefcase" /></span>
            <span class="workspace-name">{{ ws.name }}</span>
            <i class="aw-icon aw-icon-arrow-up-right card-arrow" />
          </div>
        </template>
        <template #content>
          <p v-if="ws.description" class="desc">{{ ws.description }}</p>
          <div class="workspace-meta">
            <span><i class="aw-icon aw-icon-database" /> {{ ws.table_count }} table{{ ws.table_count === 1 ? '' : 's' }}</span>
            <span><i class="aw-icon aw-icon-calendar" /> {{ ws.created || '—' }}</span>
          </div>
        </template>
        <template #footer>
          <div class="card-actions">
            <WorkspaceProgress :tables="ws.table_count" :progress="ws.progress" :overview="ws.overview_progress" />
            <span @click.stop><UiOverflowMenu :items="workspaceActions(ws)" :tooltip="`Actions for ${ws.name}`" /></span>
          </div>
        </template>
      </Card>
    </div>

    <div class="section-header">
      <div>
        <h2>Audit plans</h2>
      </div>
      <Button
        label="New audit plan"
        icon="aw-icon aw-icon-plus"
        severity="secondary"
        outlined
        @click="showCreatePlan = true"
      />
    </div>

    <div v-if="!loading && auditPlans.length === 0" class="plan-empty">
      <span>No annual audit plans yet. Create one to configure a risk methodology, score your universe, and build the yearly plan.</span>
    </div>

    <div v-if="!loading && auditPlans.length" class="grid">
      <Card v-for="ws in auditPlans" :key="ws.id" class="ws-card" @click="router.push(`/plan/${ws.id}`)">
        <template #title>
          <div class="card-title">
            <span class="workspace-icon workspace-icon--plan"><i class="aw-icon aw-icon-clipboard-list" /></span>
            <span class="workspace-name">{{ ws.name }}</span>
            <i class="aw-icon aw-icon-arrow-up-right card-arrow" />
          </div>
        </template>
        <template #content>
          <p v-if="ws.description" class="desc">{{ ws.description }}</p>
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
            <span @click.stop><UiOverflowMenu :items="workspaceActions(ws)" :tooltip="`Actions for ${ws.name}`" /></span>
          </div>
        </template>
      </Card>
    </div>

    <NewEngagementDialog v-model:visible="showCreate" @created="onCreated" />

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
:deep(.ws-card) { border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); cursor: pointer; transition: transform .15s, border-color .15s, box-shadow .15s; }
:deep(.ws-card:hover) { transform: translateY(-2px); border-color: var(--aw-teal); box-shadow: var(--aw-shadow-md); }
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
  margin: 0;
  color: var(--aw-ink-soft);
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
}
</style>
