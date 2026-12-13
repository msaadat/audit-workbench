<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { AssistantRunProjection, AuditDocument } from '../../types'
import { useAgentRun } from '../../composables/useAgentRun'
import AgentThinking from './AgentThinking.vue'
import ToolTrace from './ToolTrace.vue'
import MarkdownView from '../MarkdownView.vue'

const props = defineProps<{ workspaceId: string; run: AssistantRunProjection; documents: AuditDocument[]; replyOnly: boolean }>()
const agent = useAgentRun(props.workspaceId)
// Keyed by run id. Keep the last reply until its saved replacement arrives,
// and parse at most once per frame, independently of the conversation history.
const text = ref('')
let pending = ''
let frame: number | undefined
watch(() => agent.state.stream, stream => {
  if (!stream?.reply || stream.runId !== props.run.run_id) return
  pending = stream.reply
  if (frame !== undefined) return
  frame = requestAnimationFrame(() => {
    text.value = pending
    frame = undefined
  })
}, { immediate: true })
onBeforeUnmount(() => { if (frame !== undefined) cancelAnimationFrame(frame) })
</script>

<template>
  <div v-if="replyOnly || text" class="live">
    <ToolTrace v-if="replyOnly && run.tool_trace?.length" :steps="run.tool_trace" live />
    <MarkdownView v-if="text" :markdown="text" linkRefs :documents="documents" />
    <AgentThinking v-else :label="run.current_activity" :startedAt="run.activity?.model_started_at ?? run.activity?.started_at ?? run.started" />
  </div>
</template>

<style scoped>
.live { min-width:0; font-size:var(--aw-text-sm); }
.live :deep(.markdown-view > :first-child) { margin-top:0; }
@container thread (min-width:44rem) { .live { font-size:var(--aw-text-base); } }
</style>
