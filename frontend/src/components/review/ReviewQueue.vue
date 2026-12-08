<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import Button from 'primevue/button'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { plural } from '../../format'
import UiEmptyState from '../ui/UiEmptyState.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { ACT_BUTTON, GROUP_TITLE, narrowed, pageFor, preparedWords, standing } from './reviewQueue'
import type { QueueItem, ReviewQueue } from './reviewQueue'

/**
 * Everything a person still owes a sign-off, in one list.
 *
 * Six acts carry a person's sign-off — a finding confirmed for reporting, a
 * matrix reviewed as a whole, cycle rules approved, a document's reading
 * reviewed (optional, so never listed here), a file signed off, a skill
 * accepted — and each stays its own act, on its own
 * page. This page collects what is owed across them: what was never signed,
 * and, first in each act, what moved after it was. Every item opens on its
 * page, and can be signed from here as it reads now; nothing is signed in
 * bulk, because reading it is the act.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()

const queue = ref<ReviewQueue | null>(null)
const loading = ref(false)
/** The ref being signed, so only its row waits. */
const signing = ref('')

const base = computed(() => `/api/workspaces/${props.workspace.id}/sign-off`)
const kind = computed(() => String(route.query.kind ?? ''))
const groups = computed(() => narrowed(queue.value, kind.value))

async function load() {
  loading.value = true
  try {
    queue.value = await api.get<ReviewQueue>(`${base.value}/queue`)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'The review queue could not be read', detail: message(error), life: 6000 })
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.workspace.id, load)

function message(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error)
}

function show(value: string) {
  void nav.replace('review', value ? { kind: value } : {})
}

/** Sign one item as the person read it: refused if it moved since. */
async function sign(item: QueueItem) {
  signing.value = item.ref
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
        icon="aw-icon aw-icon-refresh-cw"
        size="small"
        outlined
        severity="secondary"
        aria-label="Refresh review queue"
        :loading="loading"
        @click="load"
      />
    </header>

    <nav v-if="queue && queue.groups.length > 1" class="acts" aria-label="Acts">
      <button type="button" class="act" :aria-pressed="!kind" @click="show('')">
        All <span class="aw-type-meta">{{ queue.count }}</span>
      </button>
      <button
        v-for="group in queue.groups"
        :key="group.kind"
        type="button"
        class="act"
        :aria-pressed="kind === group.kind"
        @click="show(group.kind)"
      >
        {{ GROUP_TITLE[group.kind] }} <span class="aw-type-meta">{{ group.count }}</span>
      </button>
    </nav>

    <div v-if="loading && !queue" class="aw-type-meta"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading…</div>
    <UiEmptyState
      v-else-if="queue && !groups.length"
      icon="aw-icon aw-icon-clipboard-check"
      title="Nothing to review"
      description="All sign-offs are current."
    />

    <section v-for="group in groups" :key="group.kind" class="group">
      <h2 class="aw-type-section">{{ GROUP_TITLE[group.kind] }} <span class="aw-type-meta">{{ group.count }}</span></h2>
      <ul class="items">
        <li v-for="item in group.items" :key="item.ref" class="item" :data-state="item.state">
          <UiStateIcon :state="standing(item).state" :label="standing(item).label" />
          <div class="item__copy">
            <RouterLink :to="nav.to(pageFor(item).destination, pageFor(item).state)" class="item__title">
              {{ item.title }}
            </RouterLink>
            <span
              v-if="item.state === 'changed_since' || (item.kind === 'rcm_matrix' && item.detail?.rows) || preparedWords(item)"
              class="aw-type-meta"
            >
              {{ [
                item.state === 'changed_since' ? standing(item).label : '',
                item.kind === 'rcm_matrix' && item.detail?.rows ? plural(item.detail.rows, 'row') : '',
                preparedWords(item),
              ].filter(Boolean).join(' · ') }}
            </span>
            <span v-if="item.blocked?.length" class="blocked">
              Blocked: {{ item.blocked.join(' · ') }}
            </span>
          </div>
          <Button
            v-if="!item.blocked?.length"
            :label="ACT_BUTTON[item.kind]"
            size="small"
            outlined
            severity="secondary"
            :loading="signing === item.ref"
            :disabled="Boolean(signing)"
            @click="sign(item)"
          />
        </li>
      </ul>
    </section>
  </section>
</template>

<style scoped>
.review { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.acts { display: flex; flex-wrap: wrap; gap: .375rem; }
.act {
  display: inline-flex; align-items: baseline; gap: .375rem;
  padding: .25rem .625rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-sm); cursor: pointer;
}
.act[aria-pressed='true'] { border-color: var(--aw-accent); background: var(--aw-accent-soft); }
.group { display: flex; flex-direction: column; gap: .375rem; }
.group h2 { margin: 0; display: flex; align-items: baseline; gap: .5rem; }
.items { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; }
.item {
  display: flex; align-items: center; gap: .75rem;
  padding: .5rem 0; border-bottom: 1px solid var(--aw-border);
}
.item__copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: .125rem; }
.item__title { color: var(--aw-ink); text-decoration: none; }
.item__title:hover { text-decoration: underline; }
.blocked { color: var(--aw-warn); font-size: var(--aw-text-sm); max-width: var(--aw-measure); }
</style>
