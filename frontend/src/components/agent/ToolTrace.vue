<script setup lang="ts">
import type { AssistantStep } from '../../types'
import { plural } from '../../format'

defineProps<{ steps: AssistantStep[]; live?: boolean }>()
function timing(ms: number) {
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`
}
</script>

<template>
  <details class="tools" :open="live || undefined">
    <summary>{{ plural(steps.length, 'tool call') }}<span v-if="steps.length === 30"> shown</span></summary>
    <details v-for="(step,index) in steps" :key="index + step.tool" class="step">
      <summary>
        <i class="aw-icon" :class="step.running ? 'aw-icon-spin aw-icon-loader-circle' : step.ok ? 'aw-icon-check' : 'aw-icon-x'" />
        <span>{{ step.label || step.tool }}</span>
        <small v-if="step.duration_ms != null" class="aw-figure">{{ timing(step.duration_ms) }}</small>
      </summary>
      <div class="detail">
        <code>{{ step.tool }}</code>
        <template v-if="Object.keys(step.args ?? {}).length">
          <b>Input preview</b>
          <pre>{{ JSON.stringify(step.args, null, 2) }}</pre>
        </template>
        <b>Result</b>
        <span :class="{ failed: !step.ok }">{{ step.error || step.summary || (step.running ? 'Running…' : step.ok ? 'Completed' : 'Failed') }}</span>
      </div>
    </details>
  </details>
</template>

<style scoped>
.tools { margin:.35rem .1rem; color:var(--aw-muted); font-size:var(--aw-text-xs); }
summary { cursor:pointer; padding:.28rem .2rem; }
summary:hover { color:var(--aw-teal); }
.step { margin-left:.45rem; padding-left:.5rem; border-left:2px solid var(--aw-border); }
.step summary { display:flex; gap:.4rem; align-items:baseline; }
.step summary span { min-width:0; overflow-wrap:anywhere; }
.step small { margin-left:auto; }
.aw-icon-check { color:var(--aw-ok); }
.failed,.aw-icon-x { color:var(--aw-danger); }
.detail { display:grid; gap:.3rem; padding:.65rem; background:var(--aw-canvas); border-radius:var(--aw-radius-control); overflow-wrap:anywhere; color:var(--aw-ink); }
pre { margin:0; white-space:pre-wrap; max-height:12rem; overflow:auto; }
code,pre { font-family:var(--aw-font-mono); font-size:var(--aw-text-xs); }
</style>
