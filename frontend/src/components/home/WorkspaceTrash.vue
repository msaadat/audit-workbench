<script setup lang="ts">
import { ref } from 'vue'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'

import type { TrashedWorkspace } from '../../types'
import { formatExact, formatWhen } from './workspaceIndex'

/**
 * Recently deleted: what was moved to the trash, closed until asked for.
 * Restore puts a workspace back as it was; delete forever removes its folder.
 */

const props = defineProps<{ items: TrashedWorkspace[] }>()
const emit = defineEmits<{ restore: [ws: TrashedWorkspace]; purge: [ws: TrashedWorkspace[]] }>()
const confirm = useConfirm()
const open = ref(false)

function label(ws: TrashedWorkspace) {
  return ws.kind === 'audit_plan' ? 'Audit plan' : 'Engagement'
}

function purge(items: TrashedWorkspace[]) {
  const one = items.length === 1
  confirm.require({
    header: one ? 'Delete forever' : 'Empty trash',
    message: one
      ? `Delete "${items[0].name}" and all its files? This cannot be undone.`
      : `Delete ${items.length} workspaces and all their files? This cannot be undone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Delete forever', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: () => emit('purge', items),
  })
}
</script>

<template>
  <section class="trash">
    <div class="trash-head">
      <button type="button" class="trash-toggle" :aria-expanded="open" @click="open = !open">
        <i class="aw-icon" :class="open ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" aria-hidden="true" />
        <i class="aw-icon aw-icon-trash-2" aria-hidden="true" />
        Recently deleted
        <span class="aw-figure count">{{ props.items.length }}</span>
      </button>
      <Button
        v-if="open && props.items.length > 1"
        label="Empty trash"
        severity="danger"
        text
        size="small"
        @click="purge(props.items)"
      />
    </div>
    <ul v-if="open" class="trash-list">
      <li v-for="ws in props.items" :key="ws.id">
        <span class="trash-name" :title="ws.name">{{ ws.name }}</span>
        <span class="aw-type-meta">{{ label(ws) }}</span>
        <span class="aw-type-meta" :title="formatExact(ws.deleted_at)">Deleted {{ formatWhen(ws.deleted_at).toLocaleLowerCase() }}</span>
        <span class="trash-actions">
          <Button label="Restore" icon="aw-icon aw-icon-undo-2" severity="secondary" outlined size="small" @click="emit('restore', ws)" />
          <Button label="Delete forever" severity="danger" text size="small" @click="purge([ws])" />
        </span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.trash { margin-top: 2rem; padding-top: 1rem; border-top: 1px solid var(--aw-border); }
.trash-head { display: flex; align-items: center; justify-content: space-between; gap: 1rem; }
.trash-toggle { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.25rem 0; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer; }
.trash-toggle:hover { color: var(--aw-ink-strong); }
.count { color: var(--aw-muted); font-weight: 500; }
.trash-list { margin: 0.6rem 0 0; padding: 0; list-style: none; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.trash-list li { display: grid; grid-template-columns: minmax(0, 1fr) 7rem 10rem auto; align-items: center; gap: 0.75rem; padding: 0.45rem 0.75rem; border-top: 1px solid var(--aw-border); }
.trash-list li:first-child { border-top: 0; }
.trash-name { overflow: hidden; color: var(--aw-ink); font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.trash-actions { display: inline-flex; gap: 0.35rem; justify-content: flex-end; }
@media (max-width: 720px) {
  .trash-list li { grid-template-columns: 1fr; }
  .trash-actions { justify-content: flex-start; }
}
</style>
