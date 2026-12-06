<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import type { FramePayload, WorkspaceSummary } from '../../types'
import { destinationLabel, useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { plural, sentenceCase } from '../../format'
import FrameTable from '../FrameTable.vue'
import MarkdownView from '../MarkdownView.vue'
import UiEmptyState from '../ui/UiEmptyState.vue'
import UiMasterDetail from '../ui/UiMasterDetail.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import FileTreeFolder from './FileTreeFolder.vue'
import SkillPanel from './SkillPanel.vue'
import {
  awaiting, fileIcon, filterFolder, findFile, signOffFor, skillName, viewerFor,
} from './fileTree'
import type { FileNode, FileTree } from './fileTree'

/**
 * Every file of the engagement, in its folder (framework 1g).
 *
 * The folders are the kinds' own (`artifact_kinds.FOLDERS`): what came in,
 * then what was made of it, then the auditor's own files and skills. A bundle
 * is one entry — the matrix, the findings register — and a document pack holds
 * the vouchers cut from it. Selecting a file says what it is and where its
 * sign-off stands; a file a page shows opens on that page, which is the
 * viewer for its kind, and a file no page shows — a working file, a skill's
 * output — is shown here, by the generic viewer. A skill is read here too,
 * and accepted: the agent drafts skills, and a person accepts them (S6).
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()

const tree = ref<FileTree | null>(null)
const loading = ref(false)
const busy = ref(false)
const search = ref('')
/** What `GET /files/<id>` returned for the selected file. */
const detail = ref<Record<string, unknown> | null>(null)
const detailLoading = ref(false)

const base = computed(() => `/api/workspaces/${props.workspace.id}`)
const selectedId = computed(() => String(route.query.file ?? ''))
const selected = computed(() => findFile(tree.value, selectedId.value))
const folders = computed(() => (tree.value?.folders ?? []).map(folder => filterFolder(folder, search.value)))
const viewer = computed(() => (selected.value ? viewerFor(selected.value) : null))
const signOff = computed(() => (selected.value ? signOffFor(selected.value) : null))
const skill = computed(() => skillName(selected.value))
const waiting = computed(() => (tree.value?.folders ?? []).reduce((sum, folder) => sum + awaiting(folder), 0))

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

async function load() {
  loading.value = true
  try {
    tree.value = await api.get<FileTree>(`${base.value}/files/tree`)
  } catch (error) {
    fail('The files could not be read', error)
  } finally {
    loading.value = false
  }
}

async function loadDetail() {
  detail.value = null
  const node = selected.value
  // A skill is read by its own panel.
  if (!node || skillName(node)) return
  detailLoading.value = true
  try {
    detail.value = await api.get<Record<string, unknown>>(`${base.value}/files/${encodeURIComponent(node.id)}`)
  } catch (error) {
    fail('The file could not be read', error)
  } finally {
    detailLoading.value = false
  }
}

function select(node: FileNode) {
  void nav.replace('files', { file: node.id })
}

/** A skill saved or accepted: its state in the tree moved, and a renamed one moved with it. */
async function skillChanged(name: string) {
  await load()
  emit('changed')
  if (name !== skill.value) void nav.replace('files', { file: `skill.${name}` })
}

onMounted(load)
watch(() => props.workspace.id, load)
watch(selected, loadDetail, { immediate: true })

/* --- the generic viewer ------------------------------------------------- */
const content = computed(() => detail.value?.content)
const contentType = computed(() => String(detail.value?.content_type ?? ''))
const frame = computed<FramePayload | null>(() => {
  const value = content.value as Partial<FramePayload> | undefined
  return contentType.value === 'table' && value?.columns && value.rows
    ? { columns: value.columns, dtypes: value.dtypes ?? [], rows: value.rows }
    : null
})
const rowsWithheld = computed(() => Number((content.value as { rows_withheld?: number } | undefined)?.rows_withheld ?? 0))
const json = computed(() => (contentType.value === 'json' ? JSON.stringify(content.value, null, 2) : ''))
const incomplete = computed(() => detail.value?.complete === false)
interface MemberEntry { ref: string; kind: string; title: string; status?: string | null }
const members = computed(() => (detail.value?.member_entries as MemberEntry[] | undefined) ?? [])
const membersWithheld = computed(() => Number(detail.value?.members_withheld ?? 0))
const nativeSha = computed(() => String(detail.value?.sha1 ?? ''))
/** A file of records counted by where each record's sign-off stands. */
const COUNT_WORDS: Record<string, string> = {
  signed: 'signed off', unverified: 'signed off before hashes were kept',
  changed_since: 'changed since sign-off', open: 'awaiting sign-off',
}
const counts = computed(() => {
  const signed = detail.value?.sign_off as { counts?: Record<string, number>; records?: number } | undefined
  if (!signed?.counts || !signed.records || selected.value?.mode === 'native') return ''
  return Object.entries(COUNT_WORDS)
    .filter(([key]) => signed.counts![key])
    .map(([key, words]) => `${signed.counts![key]} ${words}`)
    .join(' · ')
})
const canSign = computed(() => selected.value?.mode === 'native' && ['open', 'changed_since', 'unverified'].includes(selected.value.sign_off))
const canWithdraw = computed(() => selected.value?.mode === 'native' && ['signed', 'changed_since', 'unverified'].includes(selected.value.sign_off))

/** A person signs off a file as they read it: refused if it moved since. */
async function signFile() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.post(`${base.value}/sign-off`, { ref: node.ref, sha1: nativeSha.value || undefined })
    await Promise.all([load(), loadDetail()])
    emit('changed')
  } catch (error) {
    fail('The file was not signed off', error)
  } finally {
    busy.value = false
  }
}

async function withdrawFile() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.post(`${base.value}/sign-off/withdraw`, { ref: node.ref })
    await Promise.all([load(), loadDetail()])
    emit('changed')
  } catch (error) {
    fail('The sign-off was not withdrawn', error)
  } finally {
    busy.value = false
  }
}

/** What the tree already says about the file, in one line. */
const facts = computed(() => {
  const node = selected.value
  if (!node) return ''
  const parts: string[] = []
  if (node.grain === 'bundle') parts.push(plural(node.member_count, 'record'))
  if (node.children?.length) parts.push(`${plural(node.children.length, 'voucher')} cut from it`)
  if (node.updated) parts.push(`updated ${when(node.updated)}`)
  return parts.join(' · ')
})

function when(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}
</script>

<template>
  <section class="files">
    <header class="page-head">
      <h1>Files</h1>
      <span v-if="tree" class="aw-type-meta">
        {{ plural(tree.count, 'file') }}<template v-if="waiting"> · {{ waiting }} awaiting sign-off</template>
      </span>
      <span class="grow" />
      <InputText v-model="search" class="search" size="small" placeholder="Find a file" aria-label="Find a file" />
      <Button
        icon="aw-icon aw-icon-refresh-cw"
        size="small"
        outlined
        severity="secondary"
        aria-label="Refresh the files"
        :loading="loading"
        @click="load"
      />
    </header>

    <UiMasterDetail rail-width="20rem">
      <template #rail>
        <nav class="tree" aria-label="Files">
          <FileTreeFolder
            v-for="folder in folders"
            :key="folder.id"
            :folder="folder"
            :selected-id="selectedId"
            :searching="Boolean(search.trim())"
            @select="select"
          />
        </nav>
      </template>

      <UiEmptyState
        v-if="!selected"
        icon="aw-icon aw-icon-folder-open"
        title="Choose a file"
        description="Every file of the engagement is in the folder its kind belongs to. A file a page shows opens on that page; one no page shows — a working file, a skill's output — opens here."
      />

      <div v-else class="detail">
        <header class="detail__head">
          <i :class="['aw-icon', fileIcon(selected), 'detail__icon']" aria-hidden="true" />
          <div class="detail__copy">
            <h2 class="aw-type-section">{{ selected.title }}</h2>
            <p v-if="facts" class="aw-type-meta">{{ facts }}</p>
          </div>
          <span class="grow" />
          <RouterLink
            v-if="viewer"
            :to="nav.to(viewer.destination, viewer.state)"
            class="p-button p-button-sm open"
          >
            <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />Open in {{ destinationLabel(viewer.destination).toLowerCase() }}
          </RouterLink>
        </header>

        <div v-if="signOff" class="sign-off" :data-state="selected.sign_off">
          <UiStateIcon :state="signOff.state" :label="signOff.label" show-label />
          <span v-if="selected.mode !== 'native' && !skill && selected.sign_off !== 'signed'" class="aw-type-meta">
            <template v-if="counts">{{ counts }}. </template>{{ selected.grain === 'bundle' ? 'Signed off record by record on its page.' : 'Signed off on its page.' }}
          </span>
          <span class="grow" />
          <Button
            v-if="canSign"
            :label="selected.sign_off === 'open' ? 'Sign off' : 'Sign off as it reads now'"
            icon="aw-icon aw-icon-file-check"
            size="small"
            :disabled="busy || detailLoading"
            @click="signFile"
          />
          <Button
            v-if="canWithdraw"
            label="Withdraw sign-off"
            size="small"
            outlined
            severity="secondary"
            :disabled="busy"
            @click="withdrawFile"
          />
        </div>

        <SkillPanel v-if="skill" :workspace-id="workspace.id" :name="skill" @changed="skillChanged" />

        <!-- The generic viewer: what the file holds, for a file no page shows. -->
        <template v-else-if="!viewer">
          <div v-if="detailLoading" class="aw-type-meta"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Reading the file…</div>
          <template v-else-if="detail">
            <p v-if="incomplete" class="note">
              Written from part of what it names: the coverage below says what it was not given.
            </p>
            <MarkdownView v-if="contentType === 'markdown'" class="content" :markdown="String(content ?? '')" />
            <template v-else-if="frame">
              <FrameTable :frame="frame" scroll-height="28rem" />
              <p v-if="rowsWithheld" class="aw-type-meta">{{ plural(rowsWithheld, 'row') }} not kept with the file.</p>
            </template>
            <pre v-else-if="json" class="json">{{ json }}</pre>
            <template v-else-if="members.length">
              <h3 class="aw-label">What it holds</h3>
              <ul class="members">
                <li v-for="member in members" :key="member.ref">
                  <span class="members__title">{{ member.title }}</span>
                  <span v-if="member.status" class="aw-type-meta">{{ sentenceCase(member.status) }}</span>
                </li>
              </ul>
              <p v-if="membersWithheld" class="aw-type-meta">and {{ membersWithheld }} more.</p>
            </template>
            <p v-else class="aw-type-meta">Nothing to show for this file.</p>
          </template>
        </template>
      </div>
    </UiMasterDetail>
  </section>
</template>

<style scoped>
.files { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.search { width: 14rem; }
.tree { display: flex; flex-direction: column; gap: .5rem; }
.detail { display: flex; flex-direction: column; gap: .75rem; min-width: 0; }
.detail__head { display: flex; align-items: flex-start; gap: .625rem; flex-wrap: wrap; }
.detail__icon { margin-top: .3rem; color: var(--aw-muted); }
.detail__copy { display: flex; flex-direction: column; gap: .25rem; }
.detail__copy p { margin: 0; }
.open { display: inline-flex; align-items: center; gap: .4rem; text-decoration: none; }
.sign-off {
  display: flex; align-items: center; gap: .75rem; flex-wrap: wrap;
  padding: .5rem .75rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.sign-off[data-state='changed_since'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); }
.note { margin: 0; max-width: var(--aw-measure); color: var(--aw-warn); }
.content { max-width: var(--aw-measure); }
.json {
  margin: 0; padding: .75rem;
  max-height: 32rem; overflow: auto;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel-wash);
  font-family: var(--aw-font-mono); font-size: var(--aw-text-xs);
}
.members { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; max-width: var(--aw-measure); }
.members li { display: flex; align-items: baseline; gap: .75rem; padding: .35rem 0; border-bottom: 1px solid var(--aw-border); }
.members__title { flex: 1; color: var(--aw-ink); }
</style>
