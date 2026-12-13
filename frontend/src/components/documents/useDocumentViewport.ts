import { computed, nextTick, ref, watch, type Ref } from 'vue'

/** All dimensions are CSS pixels. Keep the same point in view on manual zoom. */
export function useDocumentViewport(sheet: Ref<boolean>, page: Ref<number>, documentId: Ref<string>) {
  const viewport = ref<HTMLElement | null>(null)
  const zoom = ref('width')
  const paper = ref({ width: 0, height: 0 })
  const available = ref({ width: 0, height: 0 })
  function measure(width: number, height: number) {
    paper.value = { width, height }
  }
  watch(viewport, (node, _, cleanup) => {
    if (!node) return
    const observer = new ResizeObserver(([entry]) => {
      if (entry && node === viewport.value) available.value = entry.contentRect
    })
    observer.observe(node)
    cleanup(() => observer.disconnect())
  }, { flush: 'post' })

  const ratio = computed(() => {
    if (Number(zoom.value)) return Number(zoom.value) / 100
    const { width, height } = paper.value
    if (!sheet.value || !width || !height || !available.value.width) return 1
    const fit = available.value.width / width
    return zoom.value === 'page' ? Math.min(fit, available.value.height / height) : fit
  })
  const scale = computed(() => Math.round(ratio.value * 100))
  const style = computed(() => ({
    '--doc-page-width': paper.value.width ? Math.floor(paper.value.width * ratio.value) + 'px' : '100%',
    '--doc-scale': ratio.value,
    '--doc-view-width': available.value.width + 'px',
  }))
  function resetScroll() {
    if (viewport.value) {
      viewport.value.scrollTop = 0
      viewport.value.scrollLeft = 0
    }
  }
  watch([sheet, documentId], () => {
    zoom.value = sheet.value ? 'width' : '100'
    measure(0, 0)
    resetScroll()
  }, { immediate: true })
  watch(page, resetScroll)
  watch(zoom, async mode => {
    const node = viewport.value
    if (!node || !sheet.value || !paper.value.width) return
    if (mode === 'page') return resetScroll()
    const x = (node.scrollLeft + node.clientWidth / 2) / node.scrollWidth
    const y = (node.scrollTop + node.clientHeight / 2) / node.scrollHeight
    const atTop = node.scrollTop === 0
    await nextTick()
    node.scrollLeft = x * node.scrollWidth - node.clientWidth / 2
    node.scrollTop = atTop ? 0 : y * node.scrollHeight - node.clientHeight / 2
  })
  return { viewport, zoom, measure, style, scale }
}
