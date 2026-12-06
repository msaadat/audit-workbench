<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Textarea from 'primevue/textarea'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import { plural } from '../../format'
import CodeEditor from '../CodeEditor.vue'

/**
 * A skill, read and accepted where it is filed (framework S6).
 *
 * The agent drafts a skill — its SKILL.md and its schema or script — and may
 * run the draft on a sample; a draft is what no person has accepted. Here a
 * person reads it, adjusts it, and accepts it: saving is accepting the
 * version saved, and accepting as it stands can keep one of its outputs as
 * the skill's example. The agent can do neither.
 */

interface SkillOutput {
  id: string
  title: string
  created: string | null
  input_refs: string[]
  version: string | null
  current: boolean
}

interface SkillRead {
  name: string
  description: string
  mode: 'single' | 'script' | 'over_notes'
  version: string
  scope: string
  skill_md: string
  schema: Record<string, unknown> | null
  script: string | null
  example: { inputs?: string[]; output?: unknown; from_version?: string } | null
  meta: {
    status: 'draft' | 'accepted'
    draft?: { run_id: string | null; at: string } | null
    accepted?: { user_id: string | null; at: string; version: string } | null
  }
  outputs: SkillOutput[]
}

const props = defineProps<{ workspaceId: string; name: string }>()
const emit = defineEmits<{ changed: [name: string] }>()
const toast = useToast()

const skill = ref<SkillRead | null>(null)
const loading = ref(false)
const busy = ref(false)
const skillMd = ref('')
const schemaText = ref('')
const script = ref('')
/** The output to keep as the example on accepting, or '' for none. */
const exampleFile = ref('')

const base = computed(() => `/api/workspaces/${props.workspaceId}/skills/${encodeURIComponent(props.name)}`)
const draft = computed(() => skill.value?.meta.status === 'draft')
const usesSchema = computed(() => skill.value?.mode !== 'script')
const pretty = (value: unknown) => (value == null ? '' : JSON.stringify(value, null, 2))
const edited = computed(() => {
  const read = skill.value
  if (!read) return false
  return skillMd.value !== read.skill_md
    || (usesSchema.value && schemaText.value !== pretty(read.schema))
    || (!usesSchema.value && script.value !== (read.script ?? ''))
})
const example = computed(() => pretty(skill.value?.example?.output))

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

function show(read: SkillRead) {
  skill.value = read
  skillMd.value = read.skill_md
  schemaText.value = pretty(read.schema)
  script.value = read.script ?? ''
  exampleFile.value = ''
}

async function load() {
  loading.value = true
  try {
    show(await api.get<SkillRead>(base.value))
  } catch (error) {
    fail('The skill could not be read', error)
  } finally {
    loading.value = false
  }
}

watch(() => [props.workspaceId, props.name], load, { immediate: true })

/** A person's save is their acceptance of the version saved. */
async function save() {
  const read = skill.value
  if (!read) return
  let schema: unknown = null
  if (usesSchema.value && schemaText.value.trim()) {
    try {
      schema = JSON.parse(schemaText.value)
    } catch (error) {
      fail('The schema is not valid JSON', error)
      return
    }
  }
  busy.value = true
  try {
    const saved = await api.put<{ name: string }>(`/api/workspaces/${props.workspaceId}/skills`, {
      skill_md: skillMd.value,
      schema: usesSchema.value ? schema : null,
      script: usesSchema.value ? null : script.value,
      // The example stays with the skill unless the person replaces it.
      example: read.example,
      scope: read.scope,
    })
    emit('changed', saved.name)
    if (saved.name === props.name) await load()
  } catch (error) {
    fail('The skill was not saved', error)
  } finally {
    busy.value = false
  }
}

/** Accept the skill as it reads, keeping the chosen output as its example. */
async function accept() {
  const read = skill.value
  if (!read) return
  busy.value = true
  try {
    show(await api.post<SkillRead>(`${base.value}/accept`, {
      version: read.version,
      example_file: exampleFile.value || undefined,
    }))
    emit('changed', props.name)
  } catch (error) {
    fail('The skill was not accepted', error)
  } finally {
    busy.value = false
  }
}

function when(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}
</script>

<template>
  <div class="skill">
    <div v-if="loading && !skill" class="aw-type-meta"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Reading the skill…</div>
    <template v-else-if="skill">
      <p class="aw-type-body lead">{{ skill.description }}</p>
      <p v-if="draft" class="note">
        Drafted by the agent<template v-if="skill.meta.draft?.at"> on {{ when(skill.meta.draft.at) }}</template>.
        It can be run to try it, but it is not accepted until you accept it — as it stands, or after changing it below.
      </p>
      <p v-else-if="skill.meta.accepted" class="aw-type-meta">
        Accepted {{ when(skill.meta.accepted.at) }}.
      </p>

      <section class="part">
        <label class="aw-label" :for="`skill-md-${skill.name}`">SKILL.md</label>
        <Textarea :id="`skill-md-${skill.name}`" v-model="skillMd" class="code" rows="14" auto-resize />
      </section>
      <section v-if="usesSchema" class="part">
        <label class="aw-label" :for="`skill-schema-${skill.name}`">Answer schema</label>
        <Textarea :id="`skill-schema-${skill.name}`" v-model="schemaText" class="code" rows="10" auto-resize />
      </section>
      <section v-else class="part">
        <span class="aw-label">Script</span>
        <CodeEditor v-model="script" />
      </section>

      <section class="part">
        <h3 class="aw-label">Outputs</h3>
        <p v-if="!skill.outputs.length" class="aw-type-meta">
          It has not been run. Run it on a sample before accepting it, to see what it gives.
        </p>
        <fieldset v-else class="outputs">
          <legend class="aw-type-meta">Choose one to keep as its example when you accept it.</legend>
          <label class="output">
            <input v-model="exampleFile" type="radio" :name="`example-${skill.name}`" value="" />
            <span class="output__title">No example</span>
          </label>
          <label v-for="output in skill.outputs" :key="output.id" class="output">
            <input v-model="exampleFile" type="radio" :name="`example-${skill.name}`" :value="output.id" />
            <span class="output__title">{{ output.title }}</span>
            <span class="aw-type-meta">
              {{ output.input_refs.join(', ') || 'no inputs' }} · {{ when(output.created) }}
              <template v-if="!output.current"> · from an earlier version</template>
            </span>
          </label>
        </fieldset>
      </section>

      <section v-if="skill.example" class="part">
        <h3 class="aw-label">Example</h3>
        <p class="aw-type-meta">
          {{ plural(skill.example.inputs?.length ?? 0, 'input') }}<template v-if="skill.example.inputs?.length">: {{ skill.example.inputs.join(', ') }}</template>
        </p>
        <pre class="json">{{ example }}</pre>
      </section>

      <div class="actions">
        <Button
          v-if="edited"
          :label="draft ? 'Save and accept' : 'Save'"
          icon="aw-icon aw-icon-save"
          size="small"
          :disabled="busy"
          @click="save"
        />
        <Button
          v-else-if="draft || exampleFile"
          :label="exampleFile ? (draft ? 'Accept with this example' : 'Keep as the example') : 'Accept'"
          icon="aw-icon aw-icon-file-check"
          size="small"
          :disabled="busy"
          @click="accept"
        />
        <Button
          v-if="edited"
          label="Discard changes"
          size="small"
          outlined
          severity="secondary"
          :disabled="busy"
          @click="show(skill)"
        />
      </div>
    </template>
  </div>
</template>

<style scoped>
.skill { display: flex; flex-direction: column; gap: .75rem; min-width: 0; }
.lead, .note { margin: 0; max-width: var(--aw-measure); }
.note { color: var(--aw-warn); }
.part { display: flex; flex-direction: column; gap: .375rem; }
.part h3 { margin: 0; }
.code { width: 100%; font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); }
.outputs { margin: 0; padding: 0; border: 0; display: flex; flex-direction: column; max-width: var(--aw-measure); }
.outputs legend { padding: 0 0 .25rem; }
.output {
  display: flex; align-items: baseline; gap: .5rem; flex-wrap: wrap;
  padding: .35rem 0; border-bottom: 1px solid var(--aw-border); cursor: pointer;
}
.output__title { color: var(--aw-ink); }
.json {
  margin: 0; padding: .75rem;
  max-height: 20rem; overflow: auto;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel-wash);
  font-family: var(--aw-font-mono); font-size: var(--aw-text-xs);
}
.actions { display: flex; gap: .5rem; }
</style>
