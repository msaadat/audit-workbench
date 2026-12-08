<script setup lang="ts">
import { computed, inject, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Button from 'primevue/button'

import { binderCreateKey } from '../../composables/useBinderCreate'
import { useBinderFiles } from '../../composables/useBinderFiles'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'
import type { WorkspaceSummary } from '../../types'
import UiEmptyState from '../ui/UiEmptyState.vue'
import { HEADING_COPY, NO_FACTS, createOptions, isCreatableHeading } from './binderCreate'
import { buildRail, railEntries } from './binderRail'

/**
 * What an empty heading of the binder opens (docs/ui-redesign.md §3): what the
 * workpaper is, what it is made from, and the ways to add one — the same
 * choices its `+` offers. Once the heading holds something, this page has
 * nothing to say, and it hands over to the page of what is there.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const route = useRoute()
const router = useRouter()
const create = inject(binderCreateKey, null)
const { files, load } = useBinderFiles(props.workspace.id)
// Reached by a link rather than from the rail, the files may not be read yet.
if (!files.tree) void load()

const heading = computed(() => {
  const asked = String(route.query.heading ?? '')
  return isCreatableHeading(asked) ? asked : null
})
const copy = computed(() => (heading.value ? HEADING_COPY[heading.value] : null))
const options = computed(() => (heading.value ? createOptions(heading.value, create?.facts.value ?? NO_FACTS) : []))
const primary = computed(() => options.value.find(option => !option.disabled)?.id ?? null)
const entry = computed(() => railEntries(buildRail(files.tree, files.reviewCount)).find(row => row.id === heading.value) ?? null)
const icon = computed(() => entry.value?.icon ?? 'aw-icon aw-icon-inbox')

// Filled since this page opened — an import landed, a draft committed — so
// the heading's own page is the one to read now.
watch(entry, row => {
  if (!files.tree || !row || row.empty || !row.link || row.link.destination === 'start') return
  void router.replace(workspaceRoute(props.workspace.id, row.link.destination, row.link.state ?? {}))
}, { immediate: true })
</script>

<template>
  <section class="binder-start">
    <UiEmptyState v-if="copy" :icon="icon" :title="copy.label" :description="copy.description">
      <ul class="binder-start__options">
        <li v-for="option in options" :key="option.id">
          <Button
            :label="option.label"
            :icon="option.icon"
            size="small"
            :outlined="option.id !== primary"
            :severity="option.id !== primary ? 'secondary' : undefined"
            :disabled="Boolean(option.disabled)"
            @click="create?.run(option)"
          />
          <span v-if="option.disabled" class="aw-type-meta">{{ option.disabled }}</span>
        </li>
      </ul>
    </UiEmptyState>
    <UiEmptyState v-else title="Nothing to start here" description="This heading is not one the binder knows." />
  </section>
</template>

<style scoped>
.binder-start { display: grid; place-items: start center; padding: 3rem 1.5rem; }
.binder-start :deep(.ui-empty-state) { max-width: var(--aw-measure); }
.binder-start__options { display: flex; flex-direction: column; align-items: center; gap: 0.5rem; margin: 0; padding: 0; list-style: none; }
.binder-start__options li { display: flex; flex-direction: column; align-items: center; gap: 0.25rem; }
</style>
