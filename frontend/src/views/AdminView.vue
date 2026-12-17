<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Tag from 'primevue/tag'
import type { MenuItem } from 'primevue/menuitem'

import { api, ApiError } from '../api'
import { useSession } from '../composables/useSession'
import UiOverflowMenu from '../components/ui/UiOverflowMenu.vue'
import {
  eventLabel,
  eventTone,
  formatCount,
  inviteState,
  usageTable,
  type AdminEvent,
  type AdminInvite,
  type AdminUsage,
  type AdminUser,
} from '../components/admin/adminFormat'
import { formatExact, formatWhen } from '../components/home/workspaceIndex'

/**
 * Administration: who can sign in to this server, the invitations
 * outstanding, who spent the shared model budget, and what happened to the
 * accounts. Every call goes to `/api/admin/*`, which refuses a non-admin.
 */

type Section = 'users' | 'invites' | 'usage' | 'activity'

const session = useSession()
const confirm = useConfirm()
const toast = useToast()

const section = ref<Section>('users')
const users = ref<AdminUser[]>([])
const invites = ref<AdminInvite[]>([])
const usage = ref<AdminUsage[]>([])
const events = ref<AdminEvent[]>([])
const loading = ref(true)

const me = computed(() => session.state.user?.id ?? '')
const pendingInvites = computed(() => invites.value.filter(i => inviteState(i) === 'pending').length)
const usageView = computed(() => usageTable(usage.value))

const sections = computed<{ id: Section; label: string; count?: number }[]>(() => [
  { id: 'users', label: 'Users', count: users.value.length },
  { id: 'invites', label: 'Invitations', count: pendingInvites.value || undefined },
  { id: 'usage', label: 'Model usage' },
  { id: 'activity', label: 'Activity' },
])

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

async function load() {
  try {
    const [u, i, g, e] = await Promise.all([
      api.get<AdminUser[]>('/api/admin/users'),
      api.get<AdminInvite[]>('/api/admin/invites'),
      api.get<AdminUsage[]>('/api/admin/usage'),
      api.get<AdminEvent[]>('/api/admin/events?limit=200'),
    ])
    users.value = u
    invites.value = i
    usage.value = g
    events.value = e
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to load administration', detail: message(error), life: 5000 })
  } finally {
    loading.value = false
  }
}

// ------------------------------------------------------------------ add user
const addVisible = ref(false)
const addEmail = ref('')
const addName = ref('')
const addPassword = ref('')
const addAdmin = ref(false)
const addError = ref('')
const busy = ref(false)

function openAdd() {
  addEmail.value = ''
  addName.value = ''
  addPassword.value = ''
  addAdmin.value = false
  addError.value = ''
  addVisible.value = true
}

async function addUser() {
  busy.value = true
  addError.value = ''
  try {
    const created = await api.post<AdminUser>('/api/admin/users', {
      email: addEmail.value,
      display_name: addName.value,
      password: addPassword.value,
      is_admin: addAdmin.value,
    })
    addVisible.value = false
    toast.add({ severity: 'success', summary: `Added ${created.email}`, life: 3000 })
    await load()
  } catch (error) {
    addError.value = message(error)
  } finally {
    busy.value = false
  }
}

// -------------------------------------------------------------------- invite
const inviteVisible = ref(false)
const inviteEmail = ref('')
const inviteLink = ref('')
const inviteError = ref('')

function openInvite() {
  inviteEmail.value = ''
  inviteLink.value = ''
  inviteError.value = ''
  inviteVisible.value = true
}

async function sendInvite() {
  busy.value = true
  inviteError.value = ''
  try {
    const created = await api.post<{ path: string }>('/api/admin/invites', { email: inviteEmail.value })
    inviteLink.value = `${window.location.origin}${created.path}`
    await load()
  } catch (error) {
    inviteError.value = message(error)
  } finally {
    busy.value = false
  }
}

async function copyInvite() {
  try {
    await navigator.clipboard.writeText(inviteLink.value)
    toast.add({ severity: 'success', summary: 'Invitation link copied', life: 2500 })
  } catch {
    toast.add({ severity: 'warn', summary: 'Copy the link by hand', life: 4000 })
  }
}

// ------------------------------------------------------------ reset password
const resetVisible = ref(false)
const resetTarget = ref<AdminUser | null>(null)
const resetPassword = ref('')
const resetError = ref('')

function openReset(user: AdminUser) {
  resetTarget.value = user
  resetPassword.value = ''
  resetError.value = ''
  resetVisible.value = true
}

async function doReset() {
  const user = resetTarget.value
  if (!user) return
  busy.value = true
  resetError.value = ''
  try {
    await api.post(`/api/admin/users/${user.id}/password`, { password: resetPassword.value })
    resetVisible.value = false
    toast.add({ severity: 'success', summary: `Password reset for ${user.email}`, detail: 'Their open sessions were signed out.', life: 4000 })
    await load()
  } catch (error) {
    resetError.value = message(error)
  } finally {
    busy.value = false
  }
}

// ------------------------------------------------------- role and status
async function setRole(user: AdminUser, isAdmin: boolean) {
  try {
    await api.post(`/api/admin/users/${user.id}/role`, { is_admin: isAdmin })
    toast.add({ severity: 'success', summary: isAdmin ? `${user.email} is now an administrator` : `${user.email} is no longer an administrator`, life: 3000 })
    await load()
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Role not changed', detail: message(error), life: 5000 })
  }
}

function setStatus(user: AdminUser, status: 'active' | 'disabled') {
  const run = async () => {
    try {
      await api.post(`/api/admin/users/${user.id}/status`, { status })
      toast.add({ severity: 'success', summary: status === 'disabled' ? `Disabled ${user.email}` : `Enabled ${user.email}`, life: 3000 })
      await load()
    } catch (error) {
      toast.add({ severity: 'error', summary: 'Status not changed', detail: message(error), life: 5000 })
    }
  }
  if (status === 'active') return void run()
  confirm.require({
    header: 'Disable account',
    message: `Disable ${user.email}? They are signed out now and cannot sign in until enabled again. Their workspaces are kept.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Disable', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: run,
  })
}

function userActions(user: AdminUser): MenuItem[] {
  const self = user.id === me.value
  return [
    { label: 'Reset password', icon: 'aw-icon aw-icon-key-round', command: () => openReset(user) },
    user.is_admin
      ? { label: 'Remove administrator role', icon: 'aw-icon aw-icon-shield-off', disabled: self, command: () => setRole(user, false) }
      : { label: 'Make administrator', icon: 'aw-icon aw-icon-shield', command: () => setRole(user, true) },
    { separator: true },
    user.status === 'disabled'
      ? { label: 'Enable account', icon: 'aw-icon aw-icon-circle-check', command: () => setStatus(user, 'active') }
      : { label: 'Disable account', icon: 'aw-icon aw-icon-ban', disabled: self, command: () => setStatus(user, 'disabled') },
  ]
}

onMounted(load)
</script>

<template>
  <div class="page admin">
    <header class="page-head">
      <h1>Administration</h1>
      <span class="head-spacer" />
      <template v-if="section === 'users'">
        <Button label="Invite" icon="aw-icon aw-icon-mail" severity="secondary" outlined @click="openInvite" />
        <Button label="Add user" icon="aw-icon aw-icon-user-plus" @click="openAdd" />
      </template>
      <Button v-else-if="section === 'invites'" label="Invite" icon="aw-icon aw-icon-mail" @click="openInvite" />
      <Button v-else label="Refresh" icon="aw-icon aw-icon-refresh-cw" severity="secondary" outlined @click="load" />
    </header>

    <nav class="aw-segmented sections" aria-label="Administration sections">
      <button
        v-for="item in sections"
        :key="item.id"
        type="button"
        :class="{ on: section === item.id }"
        :aria-current="section === item.id ? 'page' : undefined"
        @click="section = item.id"
      >
        {{ item.label }}
        <span v-if="item.count" class="aw-figure">{{ item.count }}</span>
      </button>
    </nav>

    <p v-if="loading" class="aw-type-meta">Loading…</p>

    <!-- Users -->
    <div v-else-if="section === 'users'" class="table-wrap">
      <table class="admin-table">
        <thead>
          <tr>
            <th class="aw-type-column">User</th>
            <th class="aw-type-column">Role</th>
            <th class="aw-type-column">Status</th>
            <th class="aw-type-column num">Workspaces</th>
            <th class="aw-type-column">Last sign-in</th>
            <th class="aw-type-column">Created</th>
            <th class="actions"><span class="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="user in users" :key="user.id" :class="{ disabled: user.status === 'disabled' }">
            <td>
              <span class="primary">{{ user.display_name || user.email }}</span>
              <span v-if="user.id === me" class="aw-type-meta"> (you)</span>
              <span class="secondary">{{ user.email }}</span>
            </td>
            <td>
              <Tag v-if="user.is_admin" value="Administrator" severity="contrast" />
              <span v-else class="muted">Member</span>
              <span
                v-if="user.managed_by_env"
                class="env-note"
                v-tooltip.bottom="'Named in .env: its password, role and status are reset to the .env values on each restart.'"
              >.env</span>
            </td>
            <td>
              <Tag v-if="user.status === 'disabled'" value="Disabled" severity="secondary" />
              <span v-else class="muted">Active</span>
            </td>
            <td class="num aw-figure">{{ user.workspace_count }}</td>
            <td class="muted" :title="formatExact(user.last_sign_in ?? '')">{{ user.last_sign_in ? formatWhen(user.last_sign_in) : 'Never' }}</td>
            <td class="muted" :title="formatExact(user.created_at)">{{ formatWhen(user.created_at) }}</td>
            <td class="actions"><UiOverflowMenu :items="userActions(user)" :tooltip="`Actions for ${user.email}`" /></td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Invitations -->
    <template v-else-if="section === 'invites'">
      <p v-if="!invites.length" class="empty">No invitations yet. An invitation lets someone choose their own password; the link works for seven days.</p>
      <div v-else class="table-wrap">
        <table class="admin-table">
          <thead>
            <tr>
              <th class="aw-type-column">Email</th>
              <th class="aw-type-column">State</th>
              <th class="aw-type-column">Sent</th>
              <th class="aw-type-column">Expires</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="invite in invites" :key="`${invite.email}-${invite.created_at}`">
              <td class="primary">{{ invite.email }}</td>
              <td>
                <Tag v-if="inviteState(invite) === 'accepted'" value="Accepted" severity="success" />
                <Tag v-else-if="inviteState(invite) === 'pending'" value="Pending" severity="info" />
                <Tag v-else value="Expired" severity="secondary" />
              </td>
              <td class="muted" :title="formatExact(invite.created_at)">{{ formatWhen(invite.created_at) }}</td>
              <td class="muted" :title="formatExact(invite.expires_at)">{{ invite.accepted_at ? '—' : formatExact(invite.expires_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <!-- Model usage -->
    <template v-else-if="section === 'usage'">
      <p class="aw-type-meta lede">Model calls on this server's shared provider key, by the account that made them.</p>
      <div class="table-wrap">
        <table class="admin-table">
          <thead>
            <tr>
              <th class="aw-type-column">User</th>
              <th class="aw-type-column num">Calls</th>
              <th class="aw-type-column num">Turns</th>
              <th class="aw-type-column num">Prompt tokens</th>
              <th class="aw-type-column num">Completion tokens</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in usageView.rows" :key="row.user_id">
              <td class="primary">{{ row.email }}</td>
              <td class="num aw-figure">{{ formatCount(row.calls) }}</td>
              <td class="num aw-figure">{{ formatCount(row.turns) }}</td>
              <td class="num aw-figure">{{ formatCount(row.prompt_tokens) }}</td>
              <td class="num aw-figure">{{ formatCount(row.completion_tokens) }}</td>
            </tr>
          </tbody>
          <tfoot>
            <tr>
              <td>Total</td>
              <td class="num aw-figure">{{ formatCount(usageView.total.calls) }}</td>
              <td class="num aw-figure">{{ formatCount(usageView.total.turns) }}</td>
              <td class="num aw-figure">{{ formatCount(usageView.total.prompt_tokens) }}</td>
              <td class="num aw-figure">{{ formatCount(usageView.total.completion_tokens) }}</td>
            </tr>
          </tfoot>
        </table>
      </div>
    </template>

    <!-- Activity -->
    <template v-else>
      <p v-if="!events.length" class="empty">No account activity recorded yet.</p>
      <div v-else class="table-wrap">
        <table class="admin-table">
          <thead>
            <tr>
              <th class="aw-type-column">When</th>
              <th class="aw-type-column">Event</th>
              <th class="aw-type-column">Account</th>
              <th class="aw-type-column">Detail</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(event, index) in events" :key="`${event.at}-${index}`">
              <td class="muted" :title="formatExact(event.at)">{{ formatWhen(event.at) }}</td>
              <td :class="{ warn: eventTone(event.event) === 'warn' }">{{ eventLabel(event.event) }}</td>
              <td>{{ event.email || '—' }}</td>
              <td class="muted">{{ event.detail || '' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="events.length >= 200" class="aw-type-meta">Showing the latest 200 events.</p>
    </template>

    <!-- Add user -->
    <Dialog v-model:visible="addVisible" header="Add user" modal :style="{ width: '28rem' }">
      <form class="dialog-form" @submit.prevent="addUser">
        <label class="field"><span>Email</span><InputText v-model="addEmail" type="email" autocomplete="off" autofocus /></label>
        <label class="field"><span>Name (optional)</span><InputText v-model="addName" autocomplete="off" /></label>
        <label class="field">
          <span>Password</span>
          <InputText v-model="addPassword" type="password" autocomplete="new-password" />
          <small class="aw-type-meta">At least 8 characters. Or send an invitation and let them choose one.</small>
        </label>
        <label class="check"><Checkbox v-model="addAdmin" binary /> <span>Administrator</span></label>
        <p v-if="addError" class="error" role="alert">{{ addError }}</p>
        <button type="submit" hidden />
      </form>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="addVisible = false" />
        <Button label="Add user" icon="aw-icon aw-icon-user-plus" :loading="busy" :disabled="!addEmail.trim() || addPassword.length < 8" @click="addUser" />
      </template>
    </Dialog>

    <!-- Invite -->
    <Dialog v-model:visible="inviteVisible" header="Invite someone" modal :style="{ width: '30rem' }">
      <form v-if="!inviteLink" class="dialog-form" @submit.prevent="sendInvite">
        <label class="field"><span>Email</span><InputText v-model="inviteEmail" type="email" autocomplete="off" autofocus /></label>
        <p class="aw-type-meta note">You get a link to send them. It works once, for seven days, and lets them choose their own password.</p>
        <p v-if="inviteError" class="error" role="alert">{{ inviteError }}</p>
        <button type="submit" hidden />
      </form>
      <div v-else class="dialog-form">
        <p class="note">Send this link to <strong>{{ inviteEmail }}</strong>. It is shown only now: only a hash of it is stored.</p>
        <div class="link-row">
          <InputText :model-value="inviteLink" readonly aria-label="Invitation link" @focus="($event.target as HTMLInputElement).select()" />
          <Button label="Copy" icon="aw-icon aw-icon-copy" severity="secondary" outlined @click="copyInvite" />
        </div>
      </div>
      <template #footer>
        <template v-if="!inviteLink">
          <Button label="Cancel" severity="secondary" outlined @click="inviteVisible = false" />
          <Button label="Create link" icon="aw-icon aw-icon-mail" :loading="busy" :disabled="!inviteEmail.trim()" @click="sendInvite" />
        </template>
        <Button v-else label="Done" @click="inviteVisible = false" />
      </template>
    </Dialog>

    <!-- Reset password -->
    <Dialog v-model:visible="resetVisible" header="Reset password" modal :style="{ width: '28rem' }">
      <form class="dialog-form" @submit.prevent="doReset">
        <p class="note">New password for <strong>{{ resetTarget?.email }}</strong>. Their open sessions are signed out.</p>
        <p v-if="resetTarget?.managed_by_env" class="warn-note">
          This account is named in .env, so the next restart puts the .env password back. Change it there to make it stick.
        </p>
        <label class="field">
          <span>New password</span>
          <InputText v-model="resetPassword" type="password" autocomplete="new-password" autofocus />
          <small class="aw-type-meta">At least 8 characters.</small>
        </label>
        <p v-if="resetError" class="error" role="alert">{{ resetError }}</p>
        <button type="submit" hidden />
      </form>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="resetVisible = false" />
        <Button label="Reset password" icon="aw-icon aw-icon-key-round" :loading="busy" :disabled="resetPassword.length < 8" @click="doReset" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.admin { display: flex; flex-direction: column; gap: 1rem; }
.head-spacer { flex: 1; }
.sections { align-self: flex-start; }
.lede { margin: 0; }
.table-wrap { overflow-x: auto; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.admin-table { width: 100%; border-collapse: collapse; font-size: var(--aw-text-sm); }
.admin-table th,
.admin-table td { padding: 0.55rem 0.8rem; text-align: left; vertical-align: middle; white-space: nowrap; }
.admin-table thead th { border-bottom: 1px solid var(--aw-border); }
.admin-table tbody tr { border-top: 1px solid var(--aw-border); }
.admin-table tbody tr:first-child { border-top: 0; }
.admin-table tfoot td { border-top: 1px solid var(--aw-border); font-weight: 600; }
.admin-table tr.disabled td { opacity: 0.6; }
.admin-table tr.disabled td.actions { opacity: 1; }
.primary { color: var(--aw-ink-strong); font-weight: 600; }
.secondary { display: block; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.muted { color: var(--aw-ink-soft); }
.num { text-align: right !important; }
.actions { width: 2.5rem; text-align: right !important; }
.warn { color: var(--aw-danger-ink); }
.env-note { margin-left: 0.4rem; padding: 0 0.35rem; border: 1px solid var(--aw-border); border-radius: 4px; color: var(--aw-muted); font-family: var(--aw-font-mono, monospace); font-size: var(--aw-text-2xs); cursor: help; }
.empty { margin: 0; padding: 1.1rem 1.25rem; border: 1px dashed var(--aw-border); border-radius: var(--aw-radius-surface); color: var(--aw-muted); font-size: var(--aw-text-sm); }
.dialog-form { display: flex; flex-direction: column; gap: 0.9rem; }
.field { display: flex; flex-direction: column; gap: 0.35rem; font-size: var(--aw-text-sm); font-weight: 500; }
.field :deep(input) { width: 100%; }
.check { display: inline-flex; align-items: center; gap: 0.5rem; font-size: var(--aw-text-sm); }
.note { margin: 0; font-size: var(--aw-text-sm); }
.warn-note { margin: 0; padding: 0.5rem 0.7rem; border: 1px solid var(--aw-danger-line); border-radius: var(--aw-radius-control); background: var(--aw-danger-soft); color: var(--aw-danger-ink); font-size: var(--aw-text-sm); }
.error { margin: 0; color: var(--aw-danger-ink); font-size: var(--aw-text-sm); }
.link-row { display: flex; gap: 0.5rem; }
.link-row :deep(input) { flex: 1; min-width: 0; font-family: var(--aw-font-mono, monospace); font-size: var(--aw-text-xs); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
