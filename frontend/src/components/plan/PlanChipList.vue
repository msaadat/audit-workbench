<script setup lang="ts">
// A short list of words edited as chips: Enter or a comma adds what is typed,
// the cross removes one. Order is kept, because an opinion scale is ordered.
import { ref } from 'vue'

const props = defineProps<{ modelValue: string[]; placeholder?: string; label: string }>()
const emit = defineEmits<{ 'update:modelValue': [value: string[]] }>()

const typed = ref('')

function add() {
  const words = typed.value
    .split(',')
    .map(w => w.trim())
    .filter(Boolean)
  const next = [...props.modelValue]
  for (const word of words) {
    if (!next.some(v => v.toLowerCase() === word.toLowerCase())) next.push(word)
  }
  typed.value = ''
  if (next.length !== props.modelValue.length) emit('update:modelValue', next)
}

function remove(idx: number) {
  emit('update:modelValue', props.modelValue.filter((_, i) => i !== idx))
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' || event.key === ',') {
    event.preventDefault()
    add()
  } else if (event.key === 'Backspace' && !typed.value && props.modelValue.length) {
    remove(props.modelValue.length - 1)
  }
}
</script>

<template>
  <div class="chip-list" role="group" :aria-label="label">
    <span v-for="(word, idx) in modelValue" :key="word" class="chip">
      {{ word }}
      <button type="button" class="chip__remove" :aria-label="`Remove ${word}`" @click="remove(idx)">
        <i class="aw-icon aw-icon-x" aria-hidden="true" />
      </button>
    </span>
    <input
      v-model="typed"
      class="chip-list__input"
      :placeholder="placeholder ?? 'Type and press Enter'"
      :aria-label="`Add to ${label}`"
      @keydown="onKeydown"
      @blur="add"
    />
  </div>
</template>

<style scoped>
.chip-list {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.3rem;
  min-height: 2.25rem;
  padding: 0.25rem 0.4rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}
.chip-list:focus-within {
  border-color: var(--aw-teal);
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 0.2rem;
  padding: 0.1rem 0.25rem 0.1rem 0.55rem;
  border-radius: 999px;
  background: var(--aw-raised);
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
}
.chip__remove {
  display: inline-flex;
  padding: 0.1rem;
  border: 0;
  border-radius: 999px;
  background: none;
  color: var(--aw-muted);
  cursor: pointer;
}
.chip__remove:hover {
  color: var(--aw-ink-strong);
  background: var(--aw-border);
}
.chip-list__input {
  flex: 1;
  min-width: 8rem;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
}
</style>
