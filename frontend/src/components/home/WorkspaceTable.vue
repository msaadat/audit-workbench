<script setup lang="ts">
import { useRouter } from 'vue-router'
import Tag from 'primevue/tag'
import type { MenuItem } from 'primevue/menuitem'

import type { WorkspaceListItem } from '../../types'
import WorkspaceProgress from '../WorkspaceProgress.vue'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'
import { briefLine, formatExact, formatWhen, type WorkspaceSort } from './workspaceIndex'

/**
 * The index as rows: one line per workspace, so a long list can be scanned.
 * The name is the link (middle-click opens a tab); the rest of the row opens
 * it too. Name, modified and created headers set the shared sort.
 */

const props = defineProps<{
  items: WorkspaceListItem[]
  kind: 'audit' | 'audit_plan'
  sort: WorkspaceSort
  actions: (ws: WorkspaceListItem) => MenuItem[]
  hrefOf: (ws: WorkspaceListItem) => string
}>()
const emit = defineEmits<{ 'update:sort': [sort: WorkspaceSort] }>()
const router = useRouter()

function openRow(event: MouseEvent, ws: WorkspaceListItem) {
  // Links and buttons in the row answer for themselves.
  if ((event.target as HTMLElement).closest('a, button, [role="menu"]')) return
  void router.push(props.hrefOf(ws))
}

function ariaSort(key: WorkspaceSort) {
  if (props.sort !== key) return 'none'
  return key === 'name' ? 'ascending' : 'descending'
}
</script>

<template>
  <div class="ws-table-wrap">
    <table class="ws-table">
      <thead>
        <tr>
          <th :aria-sort="ariaSort('name')" class="col-name">
            <button type="button" class="aw-type-column sort" :class="{ on: sort === 'name' }" @click="emit('update:sort', 'name')">
              Name <i v-if="sort === 'name'" class="aw-icon aw-icon-arrow-down" aria-hidden="true" />
            </button>
          </th>
          <template v-if="kind === 'audit'">
            <th class="aw-type-column">Entity · period</th>
            <th class="aw-type-column">Progress</th>
            <th class="aw-type-column num">Tables</th>
          </template>
          <template v-else>
            <th class="aw-type-column">Latest year</th>
            <th class="aw-type-column">Plan</th>
          </template>
          <th :aria-sort="ariaSort('modified')">
            <button type="button" class="aw-type-column sort" :class="{ on: sort === 'modified' }" @click="emit('update:sort', 'modified')">
              Modified <i v-if="sort === 'modified'" class="aw-icon aw-icon-arrow-down" aria-hidden="true" />
            </button>
          </th>
          <th :aria-sort="ariaSort('created')">
            <button type="button" class="aw-type-column sort" :class="{ on: sort === 'created' }" @click="emit('update:sort', 'created')">
              Created <i v-if="sort === 'created'" class="aw-icon aw-icon-arrow-down" aria-hidden="true" />
            </button>
          </th>
          <th class="col-actions"><span class="sr-only">Actions</span></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="ws in items" :key="ws.id" @click="openRow($event, ws)">
          <td class="col-name">
            <RouterLink :to="hrefOf(ws)" class="name-link" :title="ws.name">{{ ws.name }}</RouterLink>
            <span v-if="ws.description" class="desc" :title="ws.description">{{ ws.description }}</span>
          </td>
          <template v-if="kind === 'audit'">
            <td class="muted col-brief" :title="briefLine(ws)">{{ briefLine(ws) || '—' }}</td>
            <td class="col-progress">
              <WorkspaceProgress :tables="ws.table_count" :progress="ws.progress" :overview="ws.overview_progress" />
            </td>
            <td class="num aw-figure">{{ ws.table_count }}</td>
          </template>
          <template v-else>
            <td class="muted">{{ ws.plan_summary?.latest_year ?? 'No assessment yet' }}</td>
            <td>
              <span v-if="ws.plan_summary?.latest_year" class="plan-cell">
                {{ ws.plan_summary.completed_lines ?? 0 }} of {{ ws.plan_summary.planned_lines }} completed
                <span v-if="(ws.plan_summary.overdue_occurrences ?? 0) > 0" class="overdue">
                  · {{ ws.plan_summary.overdue_occurrences }} overdue
                </span>
                <Tag v-if="ws.plan_summary.locked" value="Locked" severity="contrast" />
              </span>
              <Tag v-else-if="ws.plan_summary?.has_methodology" value="Methodology ready" severity="info" />
              <Tag v-else value="Setup needed" severity="warn" />
            </td>
          </template>
          <td class="muted" :title="formatExact(ws.modified || ws.created)">{{ formatWhen(ws.modified || ws.created) }}</td>
          <td class="muted" :title="formatExact(ws.created)">{{ formatWhen(ws.created) }}</td>
          <td class="col-actions">
            <UiOverflowMenu :items="actions(ws)" :tooltip="`Actions for ${ws.name}`" />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.ws-table-wrap {
  overflow-x: auto;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.ws-table { width: 100%; border-collapse: collapse; font-size: var(--aw-text-sm); }
.ws-table th,
.ws-table td { padding: 0.5rem 0.75rem; text-align: left; vertical-align: middle; white-space: nowrap; }
.ws-table thead th { border-bottom: 1px solid var(--aw-border); background: var(--aw-panel-alt, var(--aw-panel)); }
.ws-table tbody tr { border-top: 1px solid var(--aw-border); cursor: pointer; }
.ws-table tbody tr:first-child { border-top: 0; }
.ws-table tbody tr:hover { background: var(--aw-panel-wash); }
.sort { display: inline-flex; align-items: center; gap: 0.25rem; padding: 0; border: 0; background: none; cursor: pointer; }
.sort:hover, .sort.on { color: var(--aw-ink-strong); }
.col-name { max-width: 22rem; width: 30%; }
.name-link { display: block; overflow: hidden; color: var(--aw-ink-strong); font-weight: 600; text-decoration: none; text-overflow: ellipsis; }
.name-link:hover, .name-link:focus-visible { color: var(--aw-teal); text-decoration: underline; }
.desc { display: block; overflow: hidden; color: var(--aw-muted); font-size: var(--aw-text-xs); text-overflow: ellipsis; }
.muted { color: var(--aw-ink-soft); }
.col-brief { max-width: 16rem; overflow: hidden; text-overflow: ellipsis; }
.num { text-align: right; }
.col-progress { min-width: 15rem; }
.col-actions { width: 2.5rem; text-align: right; }
.plan-cell { display: inline-flex; align-items: center; gap: 0.4rem; }
.overdue { color: var(--aw-danger-ink); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
