<script setup lang="ts">
import { computed, ref, watch } from 'vue'

defineOptions({ name: 'JsonTree' })

const INITIAL_OPEN_DEPTH = 2
const PAGE_SIZE = 50

const props = withDefaults(
  defineProps<{
    value: unknown
    name?: string
    path?: string
    search?: string
    depth?: number
    /** Precomputed matching paths from the root tree; computed once per search term. */
    matchedPaths?: Set<string> | null
    /** True when an ancestor's path already matched the search term. */
    ancestorMatched?: boolean
  }>(),
  {
    depth: 0,
    matchedPaths: undefined,
    ancestorMatched: false,
  },
)

function parseInlineJson(value: unknown): Record<string, unknown> | unknown[] | undefined {
  if (typeof value !== 'string') return undefined
  const text = value.trim()
  if (!text.startsWith('{') && !text.startsWith('[')) return undefined
  try {
    const parsed: unknown = JSON.parse(text)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown> | unknown[]) : undefined
  } catch {
    return undefined
  }
}

function isBranch(value: unknown): value is Record<string, unknown> | unknown[] {
  return value !== null && typeof value === 'object'
}

function childPath(base: string, key: string): string {
  return `${base}.${key}`
}

/**
 * Single bottom-up pass collecting every path that matches `term` (or has a
 * matching descendant). Runs once at the root per search term instead of
 * re-stringifying subtrees at every depth on every render.
 */
function collectMatches(
  value: unknown,
  nodePath: string,
  term: string,
  out: Set<string>,
  seen: WeakSet<object>,
): boolean {
  if (nodePath.toLowerCase().includes(term)) {
    out.add(nodePath)
    return true
  }
  if (!isBranch(value)) {
    const text = typeof value === 'string' ? value : String(value)
    if (text.toLowerCase().includes(term)) {
      out.add(nodePath)
      return true
    }
    return false
  }
  if (seen.has(value)) return false
  seen.add(value)
  let matched = false
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) {
      if (collectMatches(value[i], childPath(nodePath, String(i)), term, out, seen)) matched = true
    }
  } else {
    for (const [key, child] of Object.entries(value)) {
      if (collectMatches(child, childPath(nodePath, key), term, out, seen)) matched = true
    }
  }
  if (matched) out.add(nodePath)
  return matched
}

const currentPath = computed(() => props.path || '$')
const searchTerm = computed(() => (props.search ?? '').trim().toLowerCase())
const expandable = computed(() => isBranch(props.value))
const inlineJson = computed(() => parseInlineJson(props.value))
const isContentText = computed(() => props.name === 'content' && typeof props.value === 'string' && !inlineJson.value)

const selfMatchesPath = computed(
  () => props.ancestorMatched || (Boolean(searchTerm.value) && currentPath.value.toLowerCase().includes(searchTerm.value)),
)

const effectiveMatchedPaths = computed<Set<string> | null>(() => {
  if (!searchTerm.value || selfMatchesPath.value) return null
  if (props.matchedPaths !== undefined) return props.matchedPaths
  const out = new Set<string>()
  collectMatches(props.value, currentPath.value, searchTerm.value, out, new WeakSet())
  return out
})

const allEntries = computed<[string, unknown][]>(() => {
  const val = props.value
  if (Array.isArray(val)) return val.map((item, index) => [String(index), item])
  if (val && typeof val === 'object') return Object.entries(val as Record<string, unknown>)
  return []
})

const filteredEntries = computed<[string, unknown][]>(() => {
  const list = allEntries.value
  const term = searchTerm.value
  if (!term || selfMatchesPath.value) return list
  const matches = effectiveMatchedPaths.value
  if (!matches) return list
  const base = currentPath.value
  return list.filter(([key]) => matches.has(childPath(base, key)))
})

const limit = ref(PAGE_SIZE)
const displayedEntries = computed(() => filteredEntries.value.slice(0, limit.value))
const remainingCount = computed(() => Math.max(0, filteredEntries.value.length - displayedEntries.value.length))

const defaultOpen = computed(() => (expandable.value ? props.depth < INITIAL_OPEN_DEPTH : false))
const open = ref(Boolean(searchTerm.value) || defaultOpen.value)

watch(searchTerm, (term) => {
  open.value = Boolean(term) || defaultOpen.value
  limit.value = PAGE_SIZE
})

watch(
  () => props.value,
  () => {
    limit.value = PAGE_SIZE
    open.value = Boolean(searchTerm.value) || defaultOpen.value
  },
)

function onToggle(event: Event) {
  open.value = (event.target as HTMLDetailsElement).open
}

function showMore() {
  limit.value += PAGE_SIZE
}

function showAll() {
  limit.value = filteredEntries.value.length
}

const collectionLabel = computed(() => {
  const val = props.value
  return Array.isArray(val) ? `[${allEntries.value.length}]` : `{${allEntries.value.length}}`
})

const inlineCollectionLabel = computed(() => {
  const val = inlineJson.value
  if (!val) return ''
  return Array.isArray(val) ? `[${val.length}]` : `{${Object.keys(val).length}}`
})

function display(value: unknown): string {
  if (typeof value === 'string') return JSON.stringify(value)
  return String(value)
}
</script>

<template>
  <details v-if="expandable" class="json-branch" :open="open" @toggle="onToggle">
    <summary>
      <span v-if="name" class="json-key">{{ name }}</span>
      <small>{{ collectionLabel }}</small>
    </summary>
    <template v-if="open">
      <JsonTree
        v-for="[key, child] in displayedEntries"
        :key="key"
        :value="child"
        :name="key"
        :path="childPath(currentPath, key)"
        :search="search"
        :depth="depth + 1"
        :matched-paths="effectiveMatchedPaths"
        :ancestor-matched="selfMatchesPath"
      />
      <div v-if="remainingCount > 0" class="json-more">
        <button type="button" @click="showMore">
          Show {{ Math.min(PAGE_SIZE, remainingCount) }} more ({{ remainingCount }} remaining)
        </button>
        <button v-if="remainingCount > PAGE_SIZE" type="button" @click="showAll">Show all</button>
      </div>
    </template>
  </details>
  <details v-else-if="inlineJson" class="json-branch json-inline" :open="open" @toggle="onToggle">
    <summary>
      <span v-if="name" class="json-key">{{ name }}</span>
      <small>inline JSON {{ inlineCollectionLabel }}</small>
    </summary>
    <JsonTree
      v-if="open"
      :value="inlineJson"
      :path="currentPath"
      :search="search"
      :depth="0"
      :ancestor-matched="selfMatchesPath"
    />
  </details>
  <div v-else-if="isContentText" class="json-text">
    <span class="json-key">{{ name }}</span>
    <pre>{{ value }}</pre>
  </div>
  <div v-else class="json-leaf">
    <span v-if="name" class="json-key">{{ name }}</span>
    <code>{{ display(value) }}</code>
  </div>
</template>

<style scoped>
.json-branch{margin-left:.8rem;border-left:1px solid var(--aw-border);padding-left:.55rem}.json-branch>summary{cursor:pointer;display:flex;gap:.45rem;align-items:center;min-height:1.55rem}.json-key{color:var(--aw-info);font-family:'JetBrains Mono Variable',monospace;font-size:var(--aw-text-sm)}.json-branch small{color:var(--aw-muted-strong)}.json-leaf{display:grid;grid-template-columns:minmax(5rem,auto) 1fr;gap:.65rem;margin-left:1.35rem;min-height:1.45rem;align-items:start}.json-leaf code{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--aw-ink-soft);font-size:var(--aw-text-xs)}
.json-text{display:grid;gap:.35rem;margin:.35rem 0 .35rem 1.35rem}.json-text pre{margin:0;max-height:28rem;overflow:auto;padding:.7rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-canvas);color:var(--aw-ink-soft);font:11px/1.55 'JetBrains Mono Variable',monospace;white-space:pre-wrap;overflow-wrap:anywhere}
.json-more{display:flex;gap:.5rem;margin:.35rem 0 .35rem 1.35rem}.json-more button{padding:.2rem .55rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-canvas);color:var(--aw-info);font-size:var(--aw-text-xs);cursor:pointer}.json-more button:hover{border-color:var(--aw-info)}
</style>
