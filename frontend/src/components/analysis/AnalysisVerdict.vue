<script setup lang="ts">
import { computed } from 'vue'

import type {
  AnalysisLastResult, AnalysisResultState, AnalysisSummaryClassification,
} from '../../types'
import { isManualResult } from '../../types'
import { formatExecutedAt } from './classification'
import { classificationTone } from './analysisStatus'

/**
 * What this procedure tested and what it found, drawn as the test pages draw
 * a test: a labelled "What was tested", then the result as one headline and
 * one line saying where it came from.
 *
 * It replaces the verdict card and the three-card execution story under it,
 * which said the same run three ways — a figure, a "1 · 2 · 3" strip
 * restating the engine, the figure and the disposition, and the disposition
 * again in the footer. The disposition is the footer's alone now.
 *
 * Staleness is a strip under the headline rather than a replacement for it.
 * A definition edited since the run does not un-find three breaches; it means
 * nobody has checked whether they are still there.
 */

const props = defineProps<{
  classification: AnalysisSummaryClassification
  state: AnalysisResultState
  result?: AnalysisLastResult | null
  /** What the procedure is for, in the author's words. */
  note?: string | null
  /** The population it ran over: a table, or a root and its joins. */
  scope?: string
  /** How it tests: `Library test: Compare two columns`, `Polars script`. */
  method?: string
  aiAuthored?: boolean
}>()
const emit = defineEmits<{ openRun: [runId: string] }>()

const tone = computed(() => {
  const value = classificationTone(props.classification)
  return value === 'bad' || value === 'warn' || value === 'ok' ? value : 'neutral'
})

const failed = computed(() => props.result?.exception_count ?? 0)
const population = computed(() => props.result?.population ?? null)
const tested = computed(() => props.result?.tested ?? null)
const rate = computed(() => {
  const value = props.result?.exception_rate
  return typeof value === 'number' ? `${Math.round(value * 1000) / 10}%` : ''
})
/** A denominator that covers less than the population is itself the finding. */
const notComparable = computed(() => {
  const whole = population.value
  const part = tested.value
  return whole && part && part < whole ? whole - part : 0
})
const ranAt = computed(() => formatExecutedAt(props.result?.executed_at))

const headline = computed(() => {
  const res = props.result
  if (!res) return 'Not run yet'
  if (res.error) return 'Could not run'
  if (failed.value) {
    const noun = failed.value === 1 && !population.value ? 'row' : 'rows'
    const verb = props.classification === 'exception' ? 'failed' : 'flagged'
    return `${failed.value.toLocaleString()}${population.value ? ` of ${population.value.toLocaleString()}` : ''} ${noun} ${verb}`
  }
  if (props.classification === 'informational') return 'Informational result'
  return tested.value
    ? `No exceptions in ${tested.value.toLocaleString()} of ${(population.value ?? tested.value).toLocaleString()}`
    : 'No exceptions'
})

/** An agent run is inspectable; a manual execution is not a run at all. */
const agentRunId = computed(() =>
  props.result && !isManualResult(props.result) ? props.result.run_id : null,
)
const sourceLine = computed(() => [
  props.aiAuthored ? 'AI authored' : '',
  props.method ?? '',
  ranAt.value ? `run ${ranAt.value}${props.result && isManualResult(props.result) ? ' by hand' : ''}` : '',
].filter(Boolean).join(' · '))
</script>

<template>
  <section v-if="note || scope" class="part" aria-label="What was tested">
    <p class="part-label">What was tested</p>
    <p v-if="note" class="objective">{{ note }}</p>
    <p v-if="scope" class="scope">On {{ scope }}</p>
  </section>

  <section class="part" aria-label="Result">
    <p class="part-label">Result</p>
    <p class="headline" :data-tone="result?.error ? 'bad' : tone">
      {{ headline }}<span v-if="rate && failed" class="rate aw-figure">{{ rate }}</span>
    </p>
    <code v-if="result?.error" class="error">{{ result.error }}</code>
    <p v-if="sourceLine || agentRunId || notComparable" class="source-line">
      <i v-if="aiAuthored" class="aw-icon aw-icon-sparkles" aria-hidden="true" />
      <span>
        {{ sourceLine }}<template v-if="notComparable"> · {{ notComparable.toLocaleString() }} rows not comparable</template>
        <button v-if="agentRunId" type="button" class="link" @click="emit('openRun', agentRunId)">View run</button>
      </span>
    </p>
    <p v-if="state === 'stale'" class="stale">
      <i class="aw-icon aw-icon-history" aria-hidden="true" />The definition or source data changed since this run.
    </p>
  </section>
</template>

<style scoped>
.part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.part-label { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.objective { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-base); line-height: 1.55; }
.scope { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.headline { display: flex; align-items: baseline; gap: .6rem; margin: -.25rem 0 0; color: var(--aw-ink-strong); font-size: var(--aw-text-xl); font-weight: 600; line-height: 1.25; }
.headline[data-tone='bad'] { color: var(--aw-danger); }
.headline[data-tone='warn'] { color: var(--aw-warn-ink); }
.headline[data-tone='ok'] { color: var(--aw-ok); }
.rate { color: var(--aw-muted); font-size: var(--aw-text-sm); font-weight: 600; }
.source-line { display: flex; gap: .4rem; margin: -.25rem 0 0; max-width: var(--aw-measure); color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.5; }
.source-line .aw-icon { flex: none; margin-top: .2rem; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.link { margin-left: .5rem; padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-weight: 600; cursor: pointer; }
.error { display: block; padding: .4rem .6rem; border-radius: var(--aw-radius-control); background: var(--aw-danger-soft); color: var(--aw-danger-ink); font-size: var(--aw-text-xs); white-space: pre-wrap; }
.stale { display: flex; align-items: center; gap: .4rem; margin: 0; padding: .4rem .625rem; border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); }
</style>
