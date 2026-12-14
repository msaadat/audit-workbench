<script setup lang="ts">
import { computed, ref } from 'vue'
import Button from 'primevue/button'

import type { RequestGroup } from './docTestReading'
import { requestListText } from './docTestReading'

const props = defineProps<{
  groups: RequestGroup[]
  /** Test id → title, to name what each request unblocks. */
  titles: Map<string, string>
  waitingTests: number
  /** When hosted inside a Drawer, omit the duplicate header and outer border. */
  embedded?: boolean
}>()
const emit = defineEmits<{ close: []; select: [testId: string] }>()

/**
 * What the waiting tests add up to: the list to send the client.
 *
 * Each test that cannot run files its own request, so fifteen blocked tests
 * read as fifteen separate problems. Most of them wait on the same few things —
 * a delegation letter, a register of discrepancy referrals — so they are
 * grouped by what is missing, and the list copies out as text for an email.
 */

const copied = ref(false)
async function copy() {
  try {
    await navigator.clipboard.writeText(requestListText(props.groups, props.titles))
    copied.value = true
    setTimeout(() => { copied.value = false }, 2000)
  } catch {
    copied.value = false
  }
}
const lead = computed(() => {
  const asks = props.groups.length
  return `${asks} ${asks === 1 ? 'request' : 'requests'} · ${props.waitingTests} waiting ${props.waitingTests === 1 ? 'test' : 'tests'}`
})
</script>

<template>
  <aside class="panel" :class="{ embedded }" aria-label="Evidence to request">
    <header v-if="!embedded" class="panel-head">
      <span class="panel-title">Evidence to request</span>
      <button type="button" class="close" aria-label="Close the request list" @click="emit('close')">
        <i class="aw-icon aw-icon-x" aria-hidden="true" />
      </button>
    </header>
    <p class="lead">{{ lead }}</p>
    <ol class="asks">
      <li v-for="group in groups" :key="group.key" class="ask">
        <span class="ask-copy">
          <b>{{ group.ask }}</b>
          <small v-if="group.from">{{ group.from }}</small>
          <span class="for">
            <button v-for="testId in group.testIds" :key="testId" type="button" class="test-link" @click="emit('select', testId)">
              {{ titles.get(testId) ?? testId }}
            </button>
          </span>
        </span>
        <span class="count aw-figure" :title="`${group.testIds.length} waiting ${group.testIds.length === 1 ? 'test' : 'tests'}`">{{ group.testIds.length }}</span>
      </li>
    </ol>
    <p v-if="!groups.length" class="lead">No open requests.</p>
    <footer v-if="groups.length" class="panel-foot">
      <Button
        :label="copied ? 'Copied' : 'Copy list'"
        :icon="copied ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-copy'"
        size="small"
        outlined
        severity="secondary"
        @click="copy"
      />
    </footer>
  </aside>
</template>

<style scoped>
.panel { display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow-y: auto; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.panel.embedded { border: 0; border-radius: 0; background: transparent; }
.panel.embedded .lead { padding-left: 0; padding-right: 0; }
.panel.embedded .ask { padding-left: 0; padding-right: 0; }
.panel.embedded .panel-foot { padding-left: 0; padding-right: 0; }
.panel-head { display: flex; align-items: center; gap: .5rem; padding: .875rem 1rem .25rem; }
.panel-title { flex: 1; color: var(--aw-ink-strong); font-size: var(--aw-text-base); font-weight: 600; }
.close { display: grid; place-items: center; width: 1.75rem; height: 1.75rem; border: 0; border-radius: var(--aw-radius-control); background: none; color: var(--aw-ink-soft); cursor: pointer; }
.close:hover { background: var(--aw-raised); }
.close:focus-visible { outline: 2px solid var(--aw-teal); }
.lead { margin: 0; padding: 0 1rem .625rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.asks { margin: 0; padding: 0; list-style: none; }
.ask { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: .625rem; padding: .625rem 1rem; border-top: 1px solid var(--aw-border); }
.ask-copy { display: flex; flex-direction: column; gap: .15rem; min-width: 0; }
.ask-copy b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.35; }
.ask-copy small { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.for { display: flex; flex-direction: column; align-items: flex-start; gap: .1rem; margin-top: .15rem; }
.test-link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); text-align: left; cursor: pointer; }
.test-link:hover { text-decoration: underline; }
.count { align-self: start; padding: .05rem .45rem; border-radius: 6px; background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-xs); font-weight: 600; }
.panel-foot { display: flex; gap: .5rem; padding: .75rem 1rem; border-top: 1px solid var(--aw-border); }
</style>
