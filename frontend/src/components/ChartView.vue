<script lang="ts">
import type { Chart as ChartInstance } from 'chart.js'

let chartCtorPromise: Promise<typeof ChartInstance> | null = null

function loadChartJs(): Promise<typeof ChartInstance> {
  if (!chartCtorPromise) {
    chartCtorPromise = import('chart.js')
      .then((mod) => {
        mod.Chart.register(
          mod.BarController, mod.BarElement, mod.LineController, mod.LineElement,
          mod.PointElement, mod.PieController, mod.ArcElement, mod.CategoryScale,
          mod.LinearScale, mod.Legend, mod.Tooltip,
        )
        return mod.Chart
      })
      .catch((error) => {
        chartCtorPromise = null
        throw error
      })
  }
  return chartCtorPromise
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type { FramePayload, VizSpec } from '../types'
import FrameTable from './FrameTable.vue'
import ExhibitChart from './analysis/ExhibitChart.vue'

const PALETTE = [
  '#3b82f6', '#f59e0b', '#10b981', '#ef4444', '#8b5cf6',
  '#14b8a6', '#f97316', '#6366f1', '#ec4899', '#84cc16',
]

const props = defineProps<{
  frame: FramePayload
  viz: VizSpec
  height?: string
}>()

const canvas = ref<HTMLCanvasElement>()
let chart: ChartInstance | null = null
let rafId: number | null = null
let renderSeq = 0
let disposed = false

// The exhibit forms are drawn as SVG wherever a result carries one; Chart.js
// keeps the three it always drew.
const exhibit = computed(() => !['table', 'bar', 'line', 'pie'].includes(props.viz.type))

const chartable = computed(
  () =>
    !exhibit.value &&
    props.viz.type !== 'table' &&
    !!props.viz.x &&
    (props.viz.y?.length ?? 0) > 0 &&
    props.frame.columns.includes(props.viz.x!) &&
    props.viz.y!.some((column) => props.frame.columns.includes(column)),
)

function columnValues(column: string): (string | number | null)[] {
  const index = props.frame.columns.indexOf(column)
  return props.frame.rows.map((row) => row[index] as string | number | null)
}

function cleanupChart() {
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
  chart?.destroy()
  chart = null
}

async function render() {
  const seq = ++renderSeq
  cleanupChart()
  if (disposed || !canvas.value || !chartable.value) return

  let ChartCtor: typeof ChartInstance
  try {
    ChartCtor = await loadChartJs()
  } catch (error) {
    console.error('Chart.js load error', error)
    return
  }
  if (disposed || seq !== renderSeq || !canvas.value || !chartable.value) return

  const labels = columnValues(props.viz.x!).map((value) => String(value ?? '∅'))
  const yColumns = props.viz.y!.filter((column) => props.frame.columns.includes(column))
  const type = props.viz.type as 'bar' | 'line' | 'pie'

  const datasets =
    type === 'pie'
      ? [
          {
            label: yColumns[0],
            data: columnValues(yColumns[0]).map((value) => Number(value ?? 0)),
            backgroundColor: labels.map((_, index) => PALETTE[index % PALETTE.length]),
          },
        ]
      : yColumns.map((column, index) => ({
          label: column,
          data: columnValues(column).map((value) => Number(value ?? 0)),
          backgroundColor: PALETTE[index % PALETTE.length],
          borderColor: PALETTE[index % PALETTE.length],
          fill: false,
          tension: 0.25,
          pointRadius: labels.length > 60 ? 0 : 2.5,
        }))

  chart = new ChartCtor(canvas.value, {
    type,
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: {
        legend: { display: type === 'pie' || datasets.length > 1, position: 'bottom' },
      },
      scales:
        type === 'pie'
          ? undefined
          : { x: { ticks: { autoSkip: true, maxRotation: 45 } }, y: { beginAtZero: true } },
    },
  })

  // The canvas can mount before its container has been laid out (e.g. inside
  // a result section that appears in the same tick) — Chart.js then locks in
  // a 0px width. Re-measure on the next frame.
  rafId = requestAnimationFrame(() => {
    rafId = null
    if (!disposed && chart?.canvas) chart.resize()
  })
}

watch(() => props.frame, () => void render())
watch(() => props.viz, () => void render(), { deep: true })
watch(canvas, () => void render())
onBeforeUnmount(() => {
  disposed = true
  ++renderSeq
  cleanupChart()
})
</script>

<template>
  <ExhibitChart v-if="exhibit" :frame="frame" :viz="viz" :tableHeight="height ?? '280px'" />
  <div v-else-if="chartable" class="chart-holder" :style="{ height: height ?? '280px' }">
    <canvas ref="canvas" />
  </div>
  <FrameTable v-else :frame="frame" :scrollHeight="height ?? '280px'" />
</template>

<style scoped>
.chart-holder {
  position: relative;
  width: 100%;
}
</style>
