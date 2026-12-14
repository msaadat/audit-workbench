<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'

import { useWorkspaceNav, type WorkspaceDestination } from '../../composables/useWorkspaceNavigation'
import type { AgentMilestone } from '../../types'
import MarkdownView from '../MarkdownView.vue'
import { humanizeError } from './planSteps'

const props = defineProps<{
  milestone: AgentMilestone
  /** Starts collapsed to a compact one-line row with links when a turn emits several milestones. */
  collapsible?: boolean
}>()
const nav = useWorkspaceNav()
const expanded = ref(false)
const open = computed(() => !props.collapsible || expanded.value)

function display(value: string | number | boolean | null) {
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  return value == null ? '—' : String(value)
}

interface ArtifactLink {
  label: string
  icon: string
  destination: WorkspaceDestination
  /** Destination-owned query, for a link that names one row rather than a tab. */
  state?: Record<string, string>
}

/** Turn the durable artifact references on a milestone into workspace links. */
function artifactLink(ref: string): ArtifactLink | null {
  const [kind, id] = ref.split(':')
  if (!kind) return null

  if (kind === 'planning' && (id === 'apm' || id === 'context')) {
    return { label: 'APM', icon: 'aw-icon aw-icon-map', destination: 'apm' }
  }
  if (kind === 'rcm' || kind === 'observation') {
    return { label: 'RCM', icon: 'aw-icon aw-icon-table', destination: 'rcm' }
  }
  // A generated working paper is read on the RCM row it was rendered from, so
  // the link carries that row and the matrix opens the paper itself.
  if (kind === 'working_paper' && id) {
    return { label: 'Working paper', icon: 'aw-icon aw-icon-file', destination: 'rcm', state: { paper: id } }
  }
  if (kind === 'datatest') {
    return { label: 'Data tests', icon: 'aw-icon aw-icon-chart-column', destination: 'data-tests' }
  }
  if (kind === 'doctest' || kind === 'document_test' || kind === 'doctest_item') {
    return { label: 'Document tests', icon: 'aw-icon aw-icon-file-check', destination: 'doc-tests' }
  }
  if (kind === 'finding') {
    return { label: 'Findings', icon: 'aw-icon aw-icon-flag', destination: 'findings' }
  }
  if (kind === 'analysis') {
    return { label: 'Analyses', icon: 'aw-icon aw-icon-chart-line', destination: 'analysis' }
  }
  if (kind === 'document') {
    return { label: 'Documents', icon: 'aw-icon aw-icon-file', destination: 'documents' }
  }
  if (kind === 'report') {
    return { label: 'Report', icon: 'aw-icon aw-icon-file-pen', destination: 'report' }
  }
  return null
}

const links = computed(() => {
  // A milestone that generated papers for a dozen rows has no single row to
  // open, so the link falls back to the matrix that lists all of them.
  const manyPapers = props.milestone.artifact_refs
    .filter(ref => ref.startsWith('working_paper:')).length > 1
  const seen = new Set<WorkspaceDestination>()
  return props.milestone.artifact_refs
    .map(artifactLink)
    .filter((item): item is ArtifactLink => item !== null)
    .map(item => (manyPapers && item.state?.paper
      ? { ...item, label: 'Working papers', state: undefined }
      : item))
    .filter(item => !seen.has(item.destination) && seen.add(item.destination))
})
</script>

<template>
  <article class="milestone" :class="{ compact: collapsible && !open, collapsible }" :data-status="props.milestone.status">
    <div v-if="collapsible" class="compact-row">
      <button type="button" class="compact-toggle" :aria-expanded="open" @click="expanded = !expanded">
        <span class="icon">
          <i :class="props.milestone.status === 'completed' ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-circle-alert'" />
        </span>
        <strong class="compact-headline">{{ props.milestone.headline }}</strong>
        <i class="aw-icon compact-chevron" :class="open ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
      </button>
      <nav v-if="!open && links.length" class="artifact-links compact-links" aria-label="Related work products">
        <RouterLink
          v-for="link in links"
          :key="link.destination"
          :to="nav.to(link.destination, link.state)"
          class="artifact-link"
          :aria-label="link.label"
        >
          <i :class="link.icon" aria-hidden="true" />
          <span>{{ link.label }}</span>
          <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
        </RouterLink>
      </nav>
    </div>
    <span v-else class="icon">
      <i :class="props.milestone.status === 'completed' ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-circle-alert'" />
    </span>
    <div v-if="open" class="body" :class="{ 'body--nested': collapsible }">
      <strong v-if="!collapsible">{{ props.milestone.headline }}</strong>
      <!-- Summaries and details are written in Markdown (a document's name in
           bold, a ref in code): drawn as text they showed their asterisks. -->
      <MarkdownView class="summary" :markdown="props.milestone.summary" linkRefs />
      <dl v-if="props.milestone.metrics.length" class="metrics">
        <div v-for="item in props.milestone.metrics" :key="item.label">
          <dt>{{ item.label }}</dt>
          <dd>{{ display(item.value) }}</dd>
        </div>
      </dl>
      <ul v-if="props.milestone.highlights.length" class="highlights">
        <li v-for="item in props.milestone.highlights" :key="`${item.label}:${item.detail}`" :data-severity="item.severity">
          <i :class="item.severity === 'error' ? 'aw-icon aw-icon-circle-x' : 'aw-icon aw-icon-triangle-alert'" />
          <span><b>{{ item.label }}</b><MarkdownView class="detail" :markdown="humanizeError(item.detail)" linkRefs /></span>
        </li>
      </ul>
      <nav v-if="links.length" class="artifact-links" aria-label="Related work products">
        <RouterLink
          v-for="link in links"
          :key="link.destination"
          :to="nav.to(link.destination, link.state)"
          class="artifact-link"
          :aria-label="link.label"
        >
          <i :class="link.icon" aria-hidden="true" />
          <span>{{ link.label }}</span>
          <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
        </RouterLink>
      </nav>
    </div>
  </article>
</template>

<style scoped>
/* A milestone is the briefing, not a status line: what the stage established
   and the two or three things worth saying out loud. It was drawn at the
   opposite hierarchy — headline below body size, summary smaller again,
   highlights smallest of all — so the most valuable text on the screen was
   the hardest to read. The scale below runs the other way. */
.milestone{display:grid;grid-template-columns:2rem minmax(0,1fr);gap:.7rem;align-self:flex-start;width:min(92%,42rem);padding:.9rem 1rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-surface);background:var(--aw-panel);box-shadow:var(--aw-shadow-sm)}
.milestone.collapsible{grid-template-columns:minmax(0,1fr);gap:0;padding:0;border-radius:var(--aw-radius-control);box-shadow:none}
.compact-row{display:flex;align-items:center;gap:.45rem;min-width:0;padding:.45rem .65rem}
.compact-toggle{display:flex;align-items:center;gap:.5rem;flex:1;min-width:0;padding:0;border:0;background:none;color:inherit;font:inherit;text-align:left;cursor:pointer}
.compact-toggle .icon{width:1.45rem;height:1.45rem;flex:0 0 auto;font-size:var(--aw-text-xs)}
.compact-headline{flex:1;min-width:0;font-size:var(--aw-text-sm);font-weight:600;color:var(--aw-ink-strong);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.compact-chevron{flex:0 0 auto;color:var(--aw-muted);font-size:var(--aw-text-2xs)}
.compact-links{margin-top:0;flex:0 0 auto}
.body--nested{padding:.65rem .75rem .75rem 2.6rem;border-top:1px solid var(--aw-raised)}
.icon{display:grid;place-items:center;width:2rem;height:2rem;border-radius:var(--aw-radius-control);background:var(--aw-teal-soft);color:var(--aw-teal);font-size:var(--aw-text-sm)}
.milestone[data-status='completed_with_issues'] .icon,.milestone[data-status='needs_review'] .icon{background:var(--aw-warn-soft);color:var(--aw-warn)}
.body{display:grid;gap:.4rem;min-width:0}
.body>strong{font-size:var(--aw-text-lg);font-weight:600;line-height:1.25;letter-spacing:-.01em;color:var(--aw-ink-strong);text-wrap:balance}
.body>.summary{margin:0;color:var(--aw-ink-soft);font-size:var(--aw-text-md);line-height:1.5;max-width:62ch}
.metrics{display:flex;flex-wrap:wrap;gap:.3rem 1.1rem;margin:.15rem 0 0}.metrics div{display:flex;align-items:baseline;gap:.35rem;font-size:var(--aw-text-xs)}.metrics dt{color:var(--aw-muted)}.metrics dd{margin:0;font-weight:700;font-variant-numeric:tabular-nums;color:var(--aw-ink-strong)}
/* Severity carries the weight; the text stays at reading size. */
.highlights{display:grid;gap:.45rem;margin:.35rem 0 0;padding:.6rem 0 0;border-top:1px solid var(--aw-border);list-style:none}
.highlights li{display:grid;grid-template-columns:1rem minmax(0,1fr);gap:.45rem;color:var(--aw-warn);font-size:var(--aw-text-base)}
.highlights li[data-severity='error']{color:var(--aw-danger)}
.highlights i{padding-top:.2rem;font-size:var(--aw-text-xs)}
.highlights span{display:grid;gap:.1rem;min-width:0}
.highlights b{font-weight:600;line-height:1.35}
.highlights .detail{color:var(--aw-ink-soft);font-size:var(--aw-text-sm);line-height:1.45;max-width:60ch}
.summary :deep(p),.detail :deep(p){margin:0}
.artifact-links{display:flex;flex-wrap:wrap;gap:.35rem;margin-top:.3rem}.artifact-link{display:inline-flex;align-items:center;gap:.3rem;padding:.3rem .45rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-panel);color:var(--aw-teal);font-size:var(--aw-text-xs);font-weight:600;text-decoration:none}.artifact-link:hover{border-color:var(--aw-teal);background:var(--aw-teal-soft)}.artifact-link:focus-visible{outline:2px solid var(--aw-teal);outline-offset:1px}.artifact-link>i:last-child{font-size:var(--aw-text-2xs);color:var(--aw-muted)}

@container thread (min-width: 44rem) {
  .milestone { width: 100%; padding: 1rem 1.25rem; }
  .milestone.collapsible { padding: 0; }
  .compact-row { padding: .5rem .75rem; }
  .metrics div { font-size: var(--aw-text-sm); }
}
</style>
