<script setup lang="ts">
import { computed } from 'vue'

import type { SavedAnalysis } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { holdsExceptions } from './analysisStatus'

/**
 * The row that closes the record: has anyone answered for what this found?
 *
 * A saved procedure is computed outside the audit graph. Its result supports no
 * finding until it has been carried into a data test against an RCM row, which
 * is what `analysis_promotion` records — and what, until now, nothing on this
 * page could say. The engagement that capability was written for lost an
 * invoice of 80,000,000 billed against a purchase order of 8,000,000 exactly
 * that way: an analysis found it, the memorandum called it the most
 * significant analytic result of the engagement, and no test was ever written.
 *
 * It states the answer rather than offering a button for it. Promotion is a
 * fitting turn the assistant makes during fieldwork, over every unanswered
 * procedure at once; a per-row control here would imply a decision this page
 * cannot commit.
 */

const props = defineProps<{ analysis: SavedAnalysis }>()
const nav = useWorkspaceNav()

const disposition = computed(() => props.analysis.promotion ?? null)
const owed = computed(() => holdsExceptions(props.analysis) && !disposition.value)
</script>

<template>
  <!-- The decision bar the test pages close on: what was decided about this
       result, held at the foot of the panel while the body scrolls. -->
  <footer v-if="disposition || owed" class="decision">
    <div class="decision-copy">
      <p class="decision-label">Disposition</p>
      <p class="decision-state">
        <template v-if="disposition?.state === 'promoted'">
          <i class="aw-icon aw-icon-circle-check ok" aria-hidden="true" /><b>Promoted</b> to
          <button
            v-if="disposition.test_id"
            type="button"
            class="link"
            @click="nav.push('data-tests', { test: disposition.test_id })"
          >a data test</button>
          <template v-else>a data test</template>
        </template>
        <template v-else-if="disposition?.state === 'declined'">
          <b>Not promoted</b><template v-if="disposition.reason"> · {{ disposition.reason }}</template>
        </template>
        <template v-else-if="owed">
          <b class="owed">Not yet promoted</b> · its flagged rows support no finding until a data test carries them
        </template>
      </p>
    </div>
  </footer>
</template>

<style scoped>
.decision {
  position: sticky; bottom: -1.125rem; z-index: 1;
  display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .625rem;
  margin: auto -1.375rem -1.125rem; padding: .75rem 1.375rem;
  border-top: 1px solid var(--aw-border); background: var(--aw-canvas);
}
.decision-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1 1 20rem; min-width: 0; }
.decision-label { margin: 0 0 .125rem; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.decision-state { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.decision-state b { color: var(--aw-ink-strong); font-weight: 600; }
.decision-state b.owed { color: var(--aw-warn-ink); }
.decision-state .aw-icon { margin-right: .35rem; font-size: var(--aw-text-sm); vertical-align: -.1em; }
.decision-state .aw-icon.ok { color: var(--aw-ok); }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-weight: 600; cursor: pointer; }
.link:hover { text-decoration: underline; }
</style>
