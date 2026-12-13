<script setup lang="ts">
import { ref } from 'vue'
import { downloadTable, serializeTable } from './chatTransfer'
const props = defineProps<{ rows: unknown[][]; name: string; partial?: boolean }>()
const status = ref('')
async function transfer(exportFile: boolean) {
  try {
    if (exportFile) downloadTable(props.rows, props.name + (props.partial ? '-preview' : ''))
    else await navigator.clipboard.writeText(serializeTable(props.rows))
    status.value = exportFile ? 'CSV ready' : 'Copied'
  } catch { status.value = exportFile ? 'Export failed' : 'Clipboard unavailable' }
}
</script>
<template>
  <div class="table-actions">
    <button type="button" @click="transfer(false)"><i class="aw-icon aw-icon-copy" /> Copy {{ partial ? 'preview' : 'table' }}</button>
    <button type="button" @click="transfer(true)"><i class="aw-icon aw-icon-download" /> Export {{ partial ? 'preview' : '' }} CSV</button>
    <span role="status">{{ status }}</span>
  </div>
</template>
<style scoped>
.table-actions { display:flex; flex-wrap:wrap; gap:.65rem; align-items:center; color:var(--aw-muted); font-size:var(--aw-text-xs); margin:.35rem 0; }
button { display:inline-flex; gap:.3rem; align-items:center; border:0; padding:.2rem 0; cursor:pointer; background:none; color:inherit; font:inherit; }
button:hover { color:var(--aw-teal); }
</style>
