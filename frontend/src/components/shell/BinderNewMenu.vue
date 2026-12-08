<script setup lang="ts">
import { computed, ref } from 'vue'
import Button from 'primevue/button'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'

import type { BinderCreate } from '../../composables/useBinderCreate'
import { newMenu } from './binderCreate'
import type { CreateOption } from './binderCreate'

/**
 * The header's `+ New` (docs/ui-redesign.md §3): the additions an engagement
 * makes more than once, from any page, through the same flows as the rail's
 * `+`. Drawn by the shell in the binder layout only.
 */

const props = defineProps<{ create: BinderCreate }>()
const menu = ref<InstanceType<typeof Menu> | null>(null)

function item(option: CreateOption): MenuItem {
  return {
    label: option.label,
    icon: option.icon,
    disabled: Boolean(option.disabled),
    command: () => props.create.run(option),
  }
}

const items = computed<MenuItem[]>(() => newMenu(props.create.facts.value).flatMap((group, index): MenuItem[] => {
  const entries = group.items.map(item)
  if (!group.label) return entries
  return [...(index ? [{ separator: true }] : []), { label: group.label, items: entries }]
}))
</script>

<template>
  <Button
    label="New"
    icon="aw-icon aw-icon-plus"
    size="small"
    class="binder-new"
    aria-haspopup="menu"
    aria-label="New"
    title="Add to the engagement"
    @click="menu?.toggle($event)"
  />
  <Menu ref="menu" :model="items" popup />
</template>
