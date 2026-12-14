<script setup lang="ts">
import { snapshot } from '../../workspaceReads'
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import Button from 'primevue/button'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { plural } from '../../format'
import UiEmptyState from '../ui/UiEmptyState.vue'
import UiLoading from '../ui/UiLoading.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import {
  GROUP_TITLE,
  GROUP_UNIT,
  blockedItems,
  groupActionLabel,
  groupBlockedNote,
  groupPageFor,
  groupStanding,
  groupSummary,
  narrowed,
  signableItems,
} from './reviewQueue'
import type { BatchSignOffResult, QueueGroup, ReviewQueue } from './reviewQueue'

/**
 * Consolidated review queue: one row per pending act.
 *
 * Six acts carry a person's sign-off — findings confirmed for reporting,
 * matrices reviewed as a whole, cycle rules approved, document readings
 * reviewed (optional, so never listed here), files signed off, and skills
 * accepted. Each act is presented as a single consolidated row linking to its
 * surface (e.g. Findings, Files, Matrices) alongside an inline action to
 * approve/sign off every ready item in the group directly from here.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()

const queue = ref(snapshot<ReviewQueue>(`/api/workspaces/${props.workspace.id}/sign-off/queue`))
const loading = ref(false)
/** The group kind currently being signed off, so only its row shows progress. */
const signing = ref('')

const base = computed(() => `/api/workspaces/${props.workspace.id}/sign-off`)
const kind = computed(() => String(route.query.kind ?? ''))
const groups = computed(() => narrowed(queue.value, kind.value))

async function load() {
  loading.value = true
  try {
    queue.value = await api.get<ReviewQueue>(`${base.value}/queue`)
    if (kind.value && queue.value.groups.length && !narrowed(queue.value, kind.value).length) {
      void nav.replace('review', {})
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'The review queue could not be read', detail: message(error), life: 6000 })
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.workspace.revision, load)

function message(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error)
}

function clearFilter() {
  void nav.replace('review', {})
}

async function signSingle(group: QueueGroup) {
  const item = signableItems(group)[0]
  if (!item) return
  signing.value = group.kind
  try {
    await api.post(base.value, { ref: item.ref, sha1: item.sha1 ?? undefined })
    emit('changed')
  } catch (error) {
    const moved = error instanceof ApiError && error.status === 409
    toast.add({
      severity: moved ? 'warn' : 'error',
      summary: moved ? `${item.title} changed since this list was read` : `${item.title} was not signed off`,
      detail: moved ? 'Read it again before signing it off.' : message(error),
      life: 6000,
    })
  } finally {
    signing.value = ''
    await load()
  }
}

async function executeBatch(group: QueueGroup) {
  const targets = signableItems(group)
  if (!targets.length) return
  const [one, many] = GROUP_UNIT[group.kind]
  signing.value = group.kind
  try {
    const result = await api.post<BatchSignOffResult>(`${base.value}/batch`, {
      items: targets.map(item => ({ ref: item.ref, sha1: item.sha1 ?? undefined })),
    })
    if (result.signed_count > 0) {
      emit('changed')
      toast.add({
        severity: 'success',
        summary: `${plural(result.signed_count, one, many)} approved`,
        life: 3000,
      })
    }
    if (result.skipped_count > 0) {
      const reasons = result.skipped.map(entry => entry.reason).slice(0, 3).join(' · ')
      toast.add({
        severity: 'warn',
        summary: `${plural(result.skipped_count, one, many)} could not be approved`,
        detail: reasons,
        life: 7000,
      })
    }
  } catch (error) {
    toast.add({
      severity: 'error',
      summary: `${GROUP_TITLE[group.kind]} could not be approved`,
      detail: message(error),
      life: 6000,
    })
  } finally {
    signing.value = ''
    await load()
  }
}

/** Approve every ready item in a consolidated group. */
function approveGroup(group: QueueGroup) {
  const targets = signableItems(group)
  if (!targets.length) return
  if (group.items.length === 1 && targets.length === 1) {
    void signSingle(group)
    return
  }
  const [one, many] = GROUP_UNIT[group.kind]
  const blocked = blockedItems(group).length
  const skipNote = blocked
    ? ` ${plural(blocked, one, many)} missing required support will be skipped.`
    : ''
  confirm.require({
    header: `Approve all ${GROUP_TITLE[group.kind].toLowerCase()}`,
    message: `Approve ${plural(targets.length, one, many)} now?${skipNote}`,
    icon: 'aw-icon aw-icon-square-check',
    acceptProps: { label: groupActionLabel(group) },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: () => {
      void executeBatch(group)
    },
  })
}
</script>

<template>
  <section class="review">
    <header class="page-head">
      <h1>Review</h1>
      <span v-if="queue?.count" class="aw-type-meta">
        {{ plural(queue.count, 'item') }} pending
      </span>
      <span class="grow" />
      <Button
        v-if="kind && queue && queue.groups.length"
        label="Show all"
        size="small"
        text
        severity="secondary"
        @click="clearFilter"
      />
      <Button
        icon="aw-icon aw-icon-refresh-cw"
        size="small"
        outlined
        severity="secondary"
        aria-label="Refresh review queue"
        :loading="loading"
        @click="load"
      />
    </header>

    <UiLoading v-if="loading && !queue" label="Loading reviews…" />
    <UiEmptyState
      v-else-if="queue && !groups.length"
      icon="aw-icon aw-icon-clipboard-check"
      title="Nothing to review"
      description="All sign-offs are current."
    />

    <ul v-else-if="groups.length" class="items">
      <li
        v-for="group in groups"
        :key="group.kind"
        class="item"
        :data-kind="group.kind"
        :data-state="groupStanding(group).state"
      >
        <UiStateIcon :state="groupStanding(group).state" :label="groupStanding(group).label" />
        <div class="item__copy">
          <RouterLink
            :to="nav.to(groupPageFor(group).destination, groupPageFor(group).state)"
            class="item__title"
          >
            <span>{{ GROUP_TITLE[group.kind] }}</span>
            <span class="count-pill">{{ group.count }}</span>
            <i class="aw-icon aw-icon-arrow-right item__go" aria-hidden="true" />
          </RouterLink>
          <span v-if="groupSummary(group)" class="aw-type-meta">
            {{ groupSummary(group) }}
          </span>
          <span v-if="groupBlockedNote(group)" class="blocked">
            {{ groupBlockedNote(group) }}
          </span>
        </div>
        <div class="item__actions">
          <Button
            v-if="signableItems(group).length"
            :label="groupActionLabel(group)"
            size="small"
            outlined
            severity="secondary"
            :loading="signing === group.kind"
            :disabled="Boolean(signing)"
            @click="approveGroup(group)"
          />
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.review { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.items {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--aw-border);
}
.item {
  display: flex;
  align-items: center;
  gap: .75rem;
  padding: .75rem .25rem;
  border-bottom: 1px solid var(--aw-border);
}
.item__copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: .2rem; }
.item__title {
  display: inline-flex;
  align-items: center;
  gap: .5rem;
  width: fit-content;
  color: var(--aw-ink-strong, var(--aw-ink));
  font-weight: 600;
  text-decoration: none;
}
.item__title:hover { color: var(--aw-teal, var(--aw-accent)); }
.item__title:hover .item__go { color: var(--aw-teal, var(--aw-accent)); transform: translateX(2px); }
.item__go {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  transition: color .12s, transform .12s;
}
.count-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.5rem;
  padding: .05rem .45rem;
  border-radius: var(--aw-radius-pill, 999px);
  background: var(--aw-raised);
  border: 1px solid var(--aw-border);
  color: var(--aw-ink-soft, var(--aw-muted));
  font-size: var(--aw-text-xs);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.item__actions {
  display: flex;
  align-items: center;
  gap: .5rem;
  flex-shrink: 0;
}
.blocked { color: var(--aw-warn); font-size: var(--aw-text-sm); max-width: var(--aw-measure); }
</style>
