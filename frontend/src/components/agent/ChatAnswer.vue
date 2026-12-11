<script setup lang="ts">
import { computed } from 'vue'

import type { AssistantArtifact } from '../../types'
import MarkdownView from '../MarkdownView.vue'
import ChatArtifactCard from './ChatArtifactCard.vue'
import { answerSegments } from './chatAnswer'
import type { LinkableDocument } from './refLinks'

/**
 * A reply as written: prose, with the results it computed placed where it
 * put them.
 *
 * The reply places a result with the EDA memo's fence (` ```embed` with
 * `artifact: <id>`), rewritten from the turn's result id when the reply was
 * kept (`app/chat_results.py`). Each result is drawn as a card holding its
 * chart or table and the code that made it, which the auditor can edit and
 * run again. Results the reply showed without placing follow the prose.
 */
const props = defineProps<{
  workspaceId: string
  content: string
  artifactIds: string[]
  artifacts: Record<string, AssistantArtifact>
  documents?: LinkableDocument[]
}>()

const segments = computed(() => answerSegments(props.content))
const unplaced = computed(() => {
  const placed = new Set(segments.value.flatMap(item => item.kind === 'embed' ? [item.artifactId] : []))
  return props.artifactIds.filter(id => !placed.has(id) && props.artifacts[id])
})
</script>

<template>
  <div class="chat-answer">
    <template v-for="(segment, index) in segments" :key="index">
      <MarkdownView v-if="segment.kind === 'text'" class="bubble-markdown" :markdown="segment.markdown" linkRefs :documents="documents" />
      <figure v-else-if="artifacts[segment.artifactId]" class="placed">
        <ChatArtifactCard :workspaceId="workspaceId" :artifact="artifacts[segment.artifactId]" />
        <figcaption v-if="segment.caption">{{ segment.caption }}</figcaption>
      </figure>
    </template>
    <ChatArtifactCard v-for="id in unplaced" :key="id" :workspaceId="workspaceId" :artifact="artifacts[id]" />
  </div>
</template>

<style scoped>
.chat-answer { display: grid; gap: .35rem; min-width: 0; width: 100%; }
.placed { margin: .2rem 0; }
.placed figcaption { margin-top: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
</style>
