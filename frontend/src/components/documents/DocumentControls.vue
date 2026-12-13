<script setup lang="ts">
import { computed, ref } from 'vue'
import Button from 'primevue/button'
import Popover from 'primevue/popover'
import type { AuditDocument } from '../../types'

const props = defineProps<{
  workspaceId: string
  document: AuditDocument
  pages: number
  pdf: boolean
  paged: boolean
  sheet: boolean
  scale: number
}>()
const page = defineModel<number>('page', { required: true })
const zoom = defineModel<string>('zoom', { required: true })
const levels = [50, 67, 75, 90, 100, 110, 125, 150, 175, 200, 250, 300]
const thumbnails = ref<InstanceType<typeof Popover>>()
const start = ref(1)
const batch = 6
const visible = computed(() => Array.from({ length: Math.min(batch, props.pages - start.value + 1) }, (_, i) => start.value + i))
function togglePages(event: MouseEvent) {
  start.value = 1 + Math.floor((page.value - 1) / batch) * batch
  thumbnails.value?.toggle(event)
}
function jump(input: HTMLInputElement) {
  const n = Number(input.value)
  if (input.value.trim() && Number.isInteger(n)) page.value = Math.max(1, Math.min(props.pages, n))
  input.value = String(page.value)
}
function step(delta: number) {
  const ordered = delta > 0 ? levels : [...levels].reverse()
  const next = ordered.find(n => (n - props.scale) * delta > 0)
  if (next) zoom.value = String(next)
}
defineExpose({ step })
</script>

<template>
  <div class="controls" role="group" aria-label="Document navigation and zoom">
    <template v-if="paged">
      <Button v-if="pdf" text severity="secondary" icon="aw-icon aw-icon-layout-grid" aria-label="Browse pages"
        v-tooltip.bottom="'Browse pages'" @click="togglePages" />
      <Popover v-if="pdf" ref="thumbnails" aria-label="Page thumbnails">
        <div class="thumb-header">
          <Button text severity="secondary" icon="aw-icon aw-icon-chevron-left" aria-label="Previous thumbnails"
            :disabled="start === 1" @click="start -= batch" />
          <strong>Pages {{ start }}–{{ start + visible.length - 1 }} of {{ pages }}</strong>
          <Button text severity="secondary" icon="aw-icon aw-icon-chevron-right" aria-label="Next thumbnails"
            :disabled="start + batch > pages" @click="start += batch" />
        </div>
        <div class="thumb-grid">
          <button v-for="n in visible" :key="n" type="button" :aria-label="'Go to page ' + n"
            :aria-current="page === n ? 'page' : undefined" @click="page = n; thumbnails?.hide()">
            <img :src="'/api/workspaces/' + workspaceId + '/documents/' + document.id + '/pages/' + n + '/image?dpi=72&v=' + encodeURIComponent(document.sha1)" alt="" />
            {{ n }}
          </button>
        </div>
      </Popover>
      <Button text severity="secondary" icon="aw-icon aw-icon-chevron-left" aria-label="Previous page"
        :disabled="page <= 1" @click="page--" />
      <input class="aw-figure" aria-label="Page number" inputmode="numeric" :value="page"
        @focus="($event.target as HTMLInputElement).select()"
        @change="jump($event.target as HTMLInputElement)"
        @keydown.enter.prevent="jump($event.target as HTMLInputElement)"
        @keydown.esc.stop="($event.target as HTMLInputElement).value = String(page)" />
      <span class="aw-figure">/ {{ pages }}</span>
      <Button text severity="secondary" icon="aw-icon aw-icon-chevron-right" aria-label="Next page"
        :disabled="page >= pages" @click="page++" />
      <span class="divider" />
    </template>
    <div class="zoom">
      <Button text severity="secondary" icon="aw-icon aw-icon-minus" aria-label="Zoom out" :disabled="scale <= levels[0]" @click="step(-1)" />
      <select v-model="zoom" aria-label="Zoom">
        <option v-if="sheet" value="width">Fit width</option>
        <option v-if="sheet" value="page">Fit page</option>
        <option v-for="level in levels" :key="level" :value="String(level)">{{ level }}%</option>
      </select>
      <Button text severity="secondary" icon="aw-icon aw-icon-plus" aria-label="Zoom in" :disabled="scale >= levels[levels.length - 1]" @click="step(1)" />
    </div>
    <slot />
  </div>
</template>

<style scoped>
.controls, .zoom, .thumb-header { display:flex; align-items:center; gap:.2rem; }
.controls { flex-wrap:wrap; padding:.2rem .6rem; background:var(--aw-panel); border-bottom:1px solid var(--aw-border); color:var(--aw-muted); font-size:var(--aw-text-xs); }
.controls :deep(.p-button) { flex:none; }
.divider { height:1rem; width:1px; background:var(--aw-border); margin:0 .25rem; }
input, select { background:var(--aw-canvas); color:var(--aw-ink); font:inherit; border:1px solid var(--aw-border); border-radius:var(--aw-radius-control); height:1.75rem; }
input { width:3.5rem; text-align:center; }
select { padding:0 .4rem; cursor:pointer; }
.thumb-header { justify-content:space-between; font-size:var(--aw-text-sm); margin-bottom:.5rem; }
.thumb-grid { display:grid; width:min(21rem,75vw); grid-template-columns:repeat(3,1fr); gap:.5rem; }
.thumb-grid button { display:grid; gap:.35rem; cursor:pointer; color:var(--aw-ink); background:var(--aw-raised); border:1px solid var(--aw-border); border-radius:var(--aw-radius-control); padding:.4rem; font-size:var(--aw-text-xs); }
.thumb-grid button:hover, .thumb-grid button[aria-current] { border-color:var(--aw-teal); color:var(--aw-teal); background:var(--aw-teal-soft); }
.thumb-grid img { width:100%; height:min(8rem,21vh); object-fit:contain; }
</style>
