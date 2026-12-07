<script setup lang="ts">
import { computed, defineAsyncComponent, inject, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { BENCH_SECTIONS, sectionLabel, useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import { useTrail } from '../composables/useShell'
import { workspaceContextKey } from '../composables/useWorkspaceContext'

const DocumentsTab = defineAsyncComponent(() => import('../components/DocumentsTab.vue'))
const DataTab = defineAsyncComponent(() => import('../components/DataTab.vue'))
const QueryTab = defineAsyncComponent(() => import('../components/QueryTab.vue'))
const AnalysisTab = defineAsyncComponent(() => import('../components/AnalysisTab.vue'))

/**
 * The sources this engagement holds, and the bench for working them by hand.
 *
 * This was the "Workbench" surface with a rail of its own. The rail is gone for
 * the same reason the audit file's went: every section here is a door on the
 * engagement record — documents and tables from the Sources row, the analysis
 * library from its own, and Query as the tool beside it.
 *
 * Tables and Query stay mounted once visited while this surface is open. Both
 * hold enough in-memory state that unmounting them on a section change would
 * lose the auditor's work, while deferring their initial mount until first
 * visit avoids background table-profile and query fetches when the auditor only
 * opens Documents or Analysis.
 */

const props = defineProps<{ id: string; section: string }>()
const router = useRouter()
const nav = useWorkspaceNav()
const { workspace, reload, requestImport } = inject(workspaceContextKey)!

/** The paths this host answers for, read from the module that owns them. */
const known: readonly string[] = BENCH_SECTIONS

const section = computed(() => (known.includes(props.section) ? props.section : 'documents'))
/** What the trail calls each section, from the module that owns the names. */
const title = computed(() => sectionLabel('bench', section.value))

const visitedTables = ref(false)
const visitedQuery = ref(false)

watch(section, value => {
  if (value === 'tables') visitedTables.value = true
  if (value === 'query') visitedQuery.value = true
}, { immediate: true })

watch(() => props.section, value => {
  if (!known.includes(value)) void router.replace(nav.to('documents'))
}, { immediate: true })

useTrail(() => [{ label: title.value }])
</script>

<template>
  <div class="ui-surface ui-surface--stacked">
    <div class="ui-surface__panel">
      <DocumentsTab v-if="section === 'documents'" :workspace="workspace" @changed="reload" @import-requested="requestImport" />
      <AnalysisTab v-else-if="section === 'analysis'" :workspace="workspace" />
      <!-- Wrapped because both render a fragment, and `v-show` needs a single
           root element to hide. Deferred behind `visited*` so neither fires
           initial API requests until the auditor opens that section. -->
      <div v-if="visitedTables" v-show="section === 'tables'">
        <DataTab :workspace="workspace" @changed="reload" @import-requested="requestImport" />
      </div>
      <div v-if="visitedQuery" v-show="section === 'query'">
        <QueryTab :workspace="workspace" />
      </div>
    </div>
  </div>
</template>
