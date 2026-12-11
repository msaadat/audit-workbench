<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Drawer from 'primevue/drawer'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { api } from '../../api'
import type { AssistantProvider, AssistantStatus } from '../../types'

const visible = defineModel<boolean>('visible', { default: false })
const emit = defineEmits<{ saved: [status: AssistantStatus] }>()

const toast = useToast()
const settingsStatus = ref<AssistantStatus | null>(null)
const loading = ref(false)
const busy = ref(false)
const provider = ref('')
const model = ref('')
const webResearchEnabled = ref(true)
const savingWebResearch = ref(false)
const singleAgentChat = ref(false)
const savingSingleAgent = ref(false)

const providerOptions = computed(() => settingsStatus.value?.providers || [])
const selectedProvider = computed<AssistantProvider | undefined>(() =>
  providerOptions.value.find(item => item.id === provider.value),
)
const modelOptions = computed(() => {
  const item = selectedProvider.value
  if (!item) return []
  return [...new Set([...(item.models || []), item.vision_model || ''].filter(Boolean))]
})

const currentProfile = computed(() => settingsStatus.value?.vision_profile ?? null)
const envOverrideActive = computed(() => currentProfile.value?.configuration_source === 'environment')
const hasSavedOverride = computed(() => currentProfile.value?.configuration_source === 'settings.agent_vision')
const unavailabilityReason = computed(() => settingsStatus.value?.vision_unavailability_reason || null)

async function loadStatus() {
  loading.value = true
  try {
    const status = await api.get<AssistantStatus>('/api/assistant/status')
    settingsStatus.value = status
    const current = status.vision_profile
    provider.value = current?.provider || status.provider || status.backend || ''
    const matched = (status.providers || []).find(item => item.id === provider.value)
    model.value = current?.model || matched?.vision_model || matched?.default_model || ''
    webResearchEnabled.value = status.web_research_enabled !== false
    singleAgentChat.value = status.single_agent_chat === true
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not load vision settings', detail: String(error), life: 5000 })
  } finally {
    loading.value = false
  }
}

watch(visible, open => {
  if (open) void loadStatus()
})

watch(provider, () => {
  const item = selectedProvider.value
  if (item && !modelOptions.value.includes(model.value)) {
    model.value = item.vision_model || item.default_model
  }
})

async function save() {
  if (!provider.value || !model.value.trim()) return
  busy.value = true
  try {
    const updated = await api.patch<AssistantStatus>('/api/assistant/settings', {
      vision_profile: {
        provider: provider.value,
        model: model.value.trim(),
        capabilities: ['vision'],
      },
    })
    settingsStatus.value = updated
    emit('saved', updated)
    visible.value = false
    toast.add({
      severity: 'success',
      summary: 'Vision profile saved',
      detail: `${provider.value} / ${model.value.trim()}`,
      life: 3000,
    })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Vision profile not saved', detail: String(error), life: 5000 })
  } finally {
    busy.value = false
  }
}

async function toggleSingleAgent(enabled: boolean) {
  savingSingleAgent.value = true
  try {
    const updated = await api.patch<AssistantStatus>('/api/assistant/settings', {
      single_agent_chat: enabled,
    })
    settingsStatus.value = updated
    singleAgentChat.value = updated.single_agent_chat === true
    emit('saved', updated)
    // The environment overrides the stored setting; say so rather than
    // showing a box that silently did nothing.
    const held = singleAgentChat.value !== enabled
    toast.add({
      severity: held ? 'warn' : 'success',
      summary: held
        ? 'Set by the server environment (ASSISTANT_SINGLE_AGENT)'
        : singleAgentChat.value ? 'One-agent chat on' : 'One-agent chat off',
      life: held ? 5000 : 2500,
    })
  } catch (error) {
    singleAgentChat.value = !enabled
    toast.add({ severity: 'error', summary: 'Could not update the chat setting', detail: String(error), life: 5000 })
  } finally {
    savingSingleAgent.value = false
  }
}

async function toggleWebResearch(enabled: boolean) {
  savingWebResearch.value = true
  try {
    const updated = await api.patch<AssistantStatus>('/api/assistant/settings', {
      web_research_enabled: enabled,
    })
    settingsStatus.value = updated
    webResearchEnabled.value = updated.web_research_enabled !== false
    emit('saved', updated)
    toast.add({
      severity: 'success',
      summary: webResearchEnabled.value ? 'Web research enabled' : 'Web research disabled',
      life: 2500,
    })
  } catch (error) {
    webResearchEnabled.value = !enabled
    toast.add({ severity: 'error', summary: 'Could not update web research setting', detail: String(error), life: 5000 })
  } finally {
    savingWebResearch.value = false
  }
}

async function resetToDefault() {
  busy.value = true
  try {
    const updated = await api.patch<AssistantStatus>('/api/assistant/settings', {
      vision_profile: null,
    })
    settingsStatus.value = updated
    const current = updated.vision_profile
    provider.value = current?.provider || updated.provider || updated.backend || ''
    model.value = current?.model || selectedProvider.value?.vision_model || selectedProvider.value?.default_model || ''
    emit('saved', updated)
    toast.add({ severity: 'success', summary: 'Vision profile reset to default', life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not reset vision profile', detail: String(error), life: 5000 })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Drawer
    v-model:visible="visible"
    position="right"
    header="Vision profile"
    :style="{ width: 'min(34rem, 96vw)' }"
  >
    <div class="vision-settings">
      <p>
        Used for scanned PDFs and image documents (up to {{ settingsStatus?.visual_page_limit ?? 500 }} pages per run).
      </p>

      <div v-if="currentProfile" class="vision-summary">
        <span class="vision-summary__state" :data-configured="settingsStatus?.vision_configured ? 'yes' : 'no'">
          {{ settingsStatus?.vision_configured ? 'Active' : 'Not ready' }}
        </span>
      </div>

      <p v-if="envOverrideActive" class="settings-notice">
        Vision provider and model are configured by server environment settings and take precedence over saved UI settings.
      </p>

      <label>
        <span>Provider</span>
        <Select
          v-model="provider"
          :options="providerOptions"
          optionLabel="label"
          optionValue="id"
          :disabled="loading || busy"
        />
      </label>

      <label>
        <span>Model</span>
        <Select
          v-if="modelOptions.length"
          v-model="model"
          :options="modelOptions"
          editable
          :disabled="loading || busy"
        />
        <InputText
          v-else
          v-model="model"
          placeholder="Vision-capable model name"
          :disabled="loading || busy"
        />
      </label>

      <p v-if="unavailabilityReason" class="settings-warning">{{ unavailabilityReason }}</p>

      <div class="drawer-foot">
        <Button
          v-if="hasSavedOverride"
          label="Reset to default"
          size="small"
          severity="secondary"
          text
          :disabled="loading || busy"
          @click="resetToDefault"
        />
        <span class="drawer-foot__spacer" />
        <Button label="Cancel" size="small" severity="secondary" outlined @click="visible = false" />
        <Button
          label="Save vision profile"
          icon="aw-icon aw-icon-save"
          size="small"
          :loading="busy"
          :disabled="loading || !provider || !model.trim()"
          @click="save"
        />
      </div>

      <div class="web-research-section">
        <div class="web-research-section__head">
          <strong>External web research</strong>
          <span class="vision-summary__state" :data-configured="settingsStatus?.web_research_active ? 'yes' : 'no'">
            {{ settingsStatus?.web_research_active ? 'Active (ddgs)' : 'Off' }}
          </span>
        </div>
        <p class="web-research-section__hint">
          Lets the assistant search the public web and read official sources (central banks, regulators, macroeconomic releases) in both audit plan and engagement workspaces. Turn off for air-gapped use.
        </p>
        <label class="web-research-toggle">
          <Checkbox
            :modelValue="webResearchEnabled"
            binary
            :disabled="loading || savingWebResearch"
            @update:modelValue="val => toggleWebResearch(Boolean(val))"
          />
          <span>Allow external web search and webpage reading</span>
        </label>
      </div>

      <div class="web-research-section">
        <div class="web-research-section__head">
          <strong>One-agent chat</strong>
          <span class="vision-summary__state" :data-configured="singleAgentChat ? 'yes' : 'no'">
            {{ singleAgentChat ? 'On' : 'Off' }}
          </span>
        </div>
        <p class="web-research-section__hint">
          Each typed message is answered by the agent itself, which keeps one conversation per chat and can act when the message asks it to. Off: a read-only assistant answers and hands work to the agent. Ask mode always stays read-only.
        </p>
        <label class="web-research-toggle">
          <Checkbox
            :modelValue="singleAgentChat"
            binary
            :disabled="loading || savingSingleAgent"
            @update:modelValue="val => toggleSingleAgent(Boolean(val))"
          />
          <span>Send typed messages straight to the agent</span>
        </label>
      </div>
    </div>
  </Drawer>
</template>

<style scoped>
.vision-settings { display: grid; gap: 1rem; }
.vision-settings > p { margin: 0; color: var(--aw-muted); line-height: 1.5; }
.vision-settings label { display: grid; gap: .35rem; font-weight: 600; }
.vision-settings label :deep(.p-select), .vision-settings label .p-inputtext { width: 100%; }
.vision-summary {
  display: flex;
  align-items: center;
  gap: .5rem;
  padding: .5rem .65rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
  font-size: var(--aw-text-xs);
}
.vision-summary__state {
  padding: .1rem .45rem;
  border-radius: var(--aw-radius-pill);
  font-weight: 600;
}
.vision-summary__state[data-configured='yes'] {
  background: var(--aw-ok-soft, var(--aw-info-soft));
  color: var(--aw-ok);
}
.vision-summary__state[data-configured='no'] {
  background: var(--aw-warn-soft);
  color: var(--aw-warn-ink);
}
.vision-summary code { overflow-wrap: anywhere; }
.settings-notice {
  padding: .65rem;
  border: 1px solid var(--aw-info-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-info-soft);
  color: var(--aw-info);
  font-size: var(--aw-text-xs);
}
.settings-warning {
  padding: .65rem;
  border-radius: var(--aw-radius-control);
  background: var(--aw-warn-soft);
  color: var(--aw-warn-ink);
  font-size: var(--aw-text-xs);
}
.drawer-foot {
  display: flex;
  align-items: center;
  gap: .5rem;
  padding-top: .875rem;
  border-top: 1px solid var(--aw-border);
}
.drawer-foot__spacer { flex: 1; }
.web-research-section {
  display: grid;
  gap: 0.55rem;
  margin-top: 0.5rem;
  padding-top: 1rem;
  border-top: 1px solid var(--aw-border);
}
.web-research-section__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}
.web-research-section__hint {
  margin: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  line-height: 1.45;
}
.web-research-toggle {
  display: flex !important;
  align-items: center;
  gap: 0.5rem;
  font-weight: 500 !important;
  cursor: pointer;
}
</style>
