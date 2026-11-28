<script setup lang="ts">
import { computed, ref } from 'vue'

import type { CycleEdge, CycleGraph } from '../../types'
import { plural } from '../../format'

/**
 * The cycle's rules, listed beside the strip and grouped by role pair.
 *
 * The strip draws the flow skeleton by default and scopes assertion arrows to
 * whatever the auditor clicks. This panel is where the full ruleset is read:
 * every two-operand assertion grouped by the pair of roles it compares, every
 * one-operand "stated" requirement, and the join keys underneath. Clicking a
 * group or a rule focuses those exact assertions on the strip.
 */

const props = withDefaults(
  defineProps<{
    graph: CycleGraph
    activePairKey?: string | null
    selectedRuleId?: string | null
    scopedAssertionIds?: ReadonlySet<string> | null
  }>(),
  {
    activePairKey: null,
    selectedRuleId: null,
    scopedAssertionIds: null,
  },
)

const emit = defineEmits<{
  selectPair: [pairKey: string | null, label: string]
  selectRule: [ruleId: string | null, label: string]
}>()

const query = ref('')
const showJoinKeys = ref(false)

/** Canonical order of roles in the cycle so pair labels always read left-to-right. */
const roleOrder = computed(() => {
  const order = new Map<string, number>()
  let idx = 0
  for (const step of props.graph.steps) {
    for (const doc of step.documents) {
      if (!order.has(doc.node)) order.set(doc.node, idx++)
    }
  }
  return order
})

export interface RolePairGroup {
  key: string
  left: string
  right: string
  label: string
  rules: CycleEdge[]
}

function canonicalPair(edge: CycleEdge): { key: string; left: string; right: string; label: string } {
  const a = edge.from.node
  const b = edge.to.node
  if (a === b) return { key: `${a}::${a}`, left: a, right: a, label: `${a} (within document)` }
  const order = roleOrder.value
  const ai = order.get(a) ?? Number.MAX_SAFE_INTEGER
  const bi = order.get(b) ?? Number.MAX_SAFE_INTEGER
  const [first, second] = ai <= bi ? [a, b] : [b, a]
  return { key: `${first}::${second}`, left: first, right: second, label: `${first} ↔ ${second}` }
}

const assertions = computed(() => props.graph.edges.filter(edge => edge.kind === 'assert'))
const joinKeys = computed(() => props.graph.edges.filter(edge => edge.kind === 'join'))

const statedChecks = computed(() => {
  const items: Array<{ step: string; node: string; field: string }> = []
  for (const step of props.graph.steps) {
    for (const doc of step.documents) {
      const docFieldNames = new Set(doc.fields.map(f => f.name))
      for (const field of step.stated) {
        if (docFieldNames.size === 0 || docFieldNames.has(field)) {
          items.push({ step: step.name, node: doc.node, field })
        }
      }
    }
  }
  return items
})

const normalizedQuery = computed(() => query.value.trim().toLowerCase())

function matchesQuery(edge: CycleEdge): boolean {
  const q = normalizedQuery.value
  if (!q) return true
  return (
    edge.rule_id.toLowerCase().includes(q) ||
    edge.label.toLowerCase().includes(q) ||
    edge.from.node.toLowerCase().includes(q) ||
    edge.from.field.toLowerCase().includes(q) ||
    edge.to.node.toLowerCase().includes(q) ||
    edge.to.field.toLowerCase().includes(q)
  )
}

const groups = computed<RolePairGroup[]>(() => {
  const map = new Map<string, RolePairGroup>()
  for (const edge of assertions.value) {
    if (!matchesQuery(edge)) continue
    const pair = canonicalPair(edge)
    let group = map.get(pair.key)
    if (!group) {
      group = { ...pair, rules: [] }
      map.set(pair.key, group)
    }
    group.rules.push(edge)
  }
  const order = roleOrder.value
  return [...map.values()].sort((a, b) => {
    const al = order.get(a.left) ?? Number.MAX_SAFE_INTEGER
    const bl = order.get(b.left) ?? Number.MAX_SAFE_INTEGER
    if (al !== bl) return al - bl
    const ar = order.get(a.right) ?? Number.MAX_SAFE_INTEGER
    const br = order.get(b.right) ?? Number.MAX_SAFE_INTEGER
    return ar - br || a.key.localeCompare(b.key)
  })
})

const filteredStated = computed(() => {
  const q = normalizedQuery.value
  if (!q) return statedChecks.value
  return statedChecks.value.filter(
    item =>
      item.node.toLowerCase().includes(q) ||
      item.field.toLowerCase().includes(q) ||
      item.step.toLowerCase().includes(q),
  )
})

const summaryCounts = computed(() => {
  const parts: string[] = []
  if (assertions.value.length) parts.push(plural(assertions.value.length, 'assertion'))
  if (statedChecks.value.length) parts.push(plural(statedChecks.value.length, 'required field'))
  if (joinKeys.value.length) parts.push(plural(joinKeys.value.length, 'join key'))
  return parts.join(' · ')
})

function togglePair(group: RolePairGroup) {
  if (props.activePairKey === group.key) {
    emit('selectPair', null, '')
  } else {
    emit('selectPair', group.key, group.label)
  }
}

function toggleRule(edge: CycleEdge) {
  if (props.selectedRuleId === edge.rule_id) {
    emit('selectRule', null, '')
  } else {
    emit('selectRule', edge.rule_id, `${edge.from.node}.${edge.from.field} ↔ ${edge.to.node}.${edge.to.field}`)
  }
}

function isInTestScope(ruleId: string): boolean {
  return props.scopedAssertionIds != null && props.scopedAssertionIds.has(ruleId)
}
</script>

<template>
  <aside class="rules-panel" data-testid="cycle-rules-panel" aria-label="Cycle rules">
    <header class="rules-panel__head">
      <div class="rules-panel__title-row">
        <h2 class="rules-panel__title">Rules</h2>
        <span class="rules-panel__counts">{{ summaryCounts }}</span>
      </div>
      <p class="rules-panel__hint">
        Click a role pair or rule to draw it on the strip.
      </p>
      <input
        v-model="query"
        type="search"
        class="rules-panel__search"
        placeholder="Filter rules by role, field, or text…"
        aria-label="Filter cycle rules"
      />
    </header>

    <div class="rules-panel__body">
      <div v-if="!groups.length && !filteredStated.length" class="rules-panel__empty">
        {{ normalizedQuery ? 'No rules match that filter.' : 'No assertions in this cycle yet.' }}
      </div>

      <section
        v-for="group in groups"
        :key="group.key"
        class="rule-group"
        :class="{ 'rule-group--active': activePairKey === group.key }"
        :data-testid="`rule-group-${group.key}`"
      >
        <button
          type="button"
          class="rule-group__head"
          :aria-pressed="activePairKey === group.key"
          @click="togglePair(group)"
        >
          <span class="rule-group__label">{{ group.label }}</span>
          <span class="rule-group__count aw-figure">{{ group.rules.length }}</span>
        </button>

        <ul class="rule-group__list">
          <li v-for="rule in group.rules" :key="rule.rule_id">
            <button
              type="button"
              class="rule-item"
              :class="{
                'rule-item--selected': selectedRuleId === rule.rule_id,
                'rule-item--scoped': isInTestScope(rule.rule_id),
              }"
              :aria-pressed="selectedRuleId === rule.rule_id"
              :data-testid="`rule-item-${rule.rule_id}`"
              @click="toggleRule(rule)"
            >
              <span class="rule-item__fields">
                <code>{{ rule.from.node }}.{{ rule.from.field }}</code>
                <span class="rule-item__sep" aria-hidden="true">↔</span>
                <code>{{ rule.to.node }}.{{ rule.to.field }}</code>
              </span>
              <span v-if="rule.label" class="rule-item__desc">{{ rule.label }}</span>
            </button>
          </li>
        </ul>
      </section>

      <section v-if="filteredStated.length" class="rule-group rule-group--static">
        <div class="rule-group__head rule-group__head--static">
          <span class="rule-group__label">Required fields (stated)</span>
          <span class="rule-group__count aw-figure">{{ filteredStated.length }}</span>
        </div>
        <ul class="rule-group__list">
          <li
            v-for="item in filteredStated"
            :key="`${item.node}-${item.field}`"
            class="rule-item rule-item--static"
          >
            <span class="rule-item__fields">
              <code>{{ item.node }}.{{ item.field }}</code>
              <span class="rule-item__pill">Stated</span>
            </span>
          </li>
        </ul>
      </section>

      <section v-if="joinKeys.length" class="rule-group rule-group--static">
        <button
          type="button"
          class="rule-group__head"
          :aria-expanded="showJoinKeys"
          @click="showJoinKeys = !showJoinKeys"
        >
          <span class="rule-group__label">Join keys</span>
          <span class="rule-group__count aw-figure">{{ joinKeys.length }}</span>
        </button>
        <ul v-if="showJoinKeys" class="rule-group__list">
          <li
            v-for="jk in joinKeys"
            :key="jk.rule_id"
            class="rule-item rule-item--static"
          >
            <span class="rule-item__fields">
              <code>{{ jk.from.node }}.{{ jk.from.field }}</code>
              <span class="rule-item__sep" aria-hidden="true">=</span>
              <code>{{ jk.to.node }}.{{ jk.to.field }}</code>
            </span>
            <span v-if="jk.label" class="rule-item__desc">{{ jk.label }}</span>
          </li>
        </ul>
      </section>
    </div>
  </aside>
</template>

<style scoped>
.rules-panel {
  display: flex;
  flex-direction: column;
  width: 23rem;
  flex: 0 0 23rem;
  max-height: 44rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  overflow: hidden;
}

.rules-panel__head {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
  padding: 0.75rem 0.875rem;
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-canvas);
}

.rules-panel__title-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.5rem;
}

.rules-panel__title {
  margin: 0;
  font-size: var(--aw-text-sm);
  font-weight: 600;
  color: var(--aw-ink-strong);
}

.rules-panel__counts {
  font-size: var(--aw-text-2xs);
  color: var(--aw-muted);
  font-variant-numeric: tabular-nums;
}

.rules-panel__hint {
  margin: 0;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.rules-panel__search {
  width: 100%;
  box-sizing: border-box;
  padding: 0.35rem 0.6rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
}

.rules-panel__search:focus {
  outline: 2px solid var(--aw-teal);
  outline-offset: -1px;
}

.rules-panel__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.rules-panel__empty {
  padding: 1rem 0.5rem;
  text-align: center;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.rule-group {
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  overflow: hidden;
}

.rule-group--active {
  border-color: var(--aw-accent);
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--aw-accent) 25%, transparent);
}

.rule-group__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  width: 100%;
  padding: 0.45rem 0.625rem;
  border: 0;
  background: var(--aw-canvas);
  color: var(--aw-ink-strong);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}

.rule-group__head:hover {
  background: var(--aw-raised);
}

.rule-group--active > .rule-group__head {
  background: var(--aw-accent-soft);
  color: var(--aw-accent);
}

.rule-group__head--static {
  cursor: default;
}

.rule-group__head--static:hover {
  background: var(--aw-canvas);
}

.rule-group__label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rule-group__count {
  flex: none;
  padding: 0.05rem 0.4rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel);
  border: 1px solid var(--aw-border);
  font-size: var(--aw-text-2xs);
  color: var(--aw-muted);
}

.rule-group__list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.rule-item {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  width: 100%;
  padding: 0.45rem 0.625rem;
  border: 0;
  border-top: 1px solid var(--aw-border);
  background: transparent;
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.rule-item:hover {
  background: var(--aw-raised);
}

.rule-item--selected {
  background: var(--aw-accent-soft);
}

.rule-item--scoped {
  box-shadow: inset 3px 0 0 var(--aw-teal);
}

.rule-item--static {
  cursor: default;
}

.rule-item--static:hover {
  background: transparent;
}

.rule-item__fields {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.25rem;
  font-size: 11px;
}

.rule-item__fields code {
  font-family: var(--aw-font-mono);
  font-size: 11px;
  color: var(--aw-ink-strong);
}

.rule-item__sep {
  color: var(--aw-muted);
}

.rule-item__desc {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  line-height: 1.35;
}

.rule-item__pill {
  margin-left: auto;
  padding: 1px 6px;
  border: 1px solid var(--aw-accent-line);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-accent-soft);
  color: var(--aw-accent);
  font-size: 9.5px;
  font-weight: 700;
}

@media (max-width: 1100px) {
  .rules-panel {
    width: 100%;
    flex: 1 1 auto;
    max-height: 24rem;
  }
}
</style>
