<script setup lang="ts">
import { defineAsyncComponent } from 'vue'

/**
 * The engagement landing surface: Overview with the docked assistant
 * (docs/ui-redesign.md §5).
 */
const OverviewView = defineAsyncComponent(() => import('../components/overview/OverviewView.vue'))
</script>

<template>
  <OverviewView />
</template>
