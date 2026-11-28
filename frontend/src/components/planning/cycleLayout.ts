/**
 * Where every node, field row and arrow segment sits on the cycle strip.
 *
 * A pure module because the arithmetic is the interesting part and a component
 * is a bad place to test it. The strip is a sequence — a handful of steps, a
 * couple of roles each — so the layout is a fixed lane assignment rather than a
 * force simulation: one column per document role in flow order, documents in
 * the top lane, populations in the lane below, every population on one
 * baseline. Deterministic positions, nothing to jitter between loads, and no
 * graph library.
 *
 * Arrows are orthogonal. One leaves the side of its source field row that faces
 * the target and enters the facing side of its target row. Between neighbouring
 * columns it takes a vertical track in the gutter; one that skips a column
 * rides a horizontal bus — above the documents, or below the populations when
 * it joins two tables — so it never passes through a node. The anchor, a
 * population row up to the document it is vouched to, is the one vertical
 * arrow, drawn straight up the middle of its column. Tracks and lanes are
 * assigned to minimise crossings: start from list order and swap pairs while a
 * swap reduces the count of segment intersections.
 */

import type {
  CycleEdge,
  CycleEdgeKind,
  CycleGraph,
  CycleGraphStep,
} from '../../types'

export const METRICS = {
  columnWidth: 236,
  gutter: 128,
  /** Canvas padding either side of the first and last column. */
  padX: 24,
  padBottom: 24,
  headerTop: 12,
  headerHeight: 30,
  /** Vertical distance between two bus lanes. */
  busLane: 12,
  /** Step band to the first top lane; lowest population to the first bottom lane. */
  busGap: 14,
  /** Last top lane to the document nodes; last bottom lane to the canvas edge. */
  busClearance: 32,
  /** Step band to the documents when no bus lane has to be made room for. */
  bandGap: 40,
  nodeHeaderHeight: 32,
  countLineHeight: 14,
  fieldHeight: 20,
  nodePaddingBottom: 8,
  /** A note, a pending line or a hidden-field count. */
  trailingLineHeight: 16,
  /** Tallest document to the population baseline; the anchor label sits here. */
  laneGap: 64,
  populationGap: 16,
  /** A borrowed population's dashed placeholder. */
  placeholderHeight: 64,
  trackInset: 14,
  trackSpacing: 14,
} as const

/** Top of the first field row inside a node. */
export const FIELDS_TOP = METRICS.nodeHeaderHeight + METRICS.countLineHeight

export interface LaidOutField {
  name: string
  role: string
  /** A one-operand assertion requires this field to be stated at all. */
  stated: boolean
  /** One end of the anchor: the population column, or the document field it matches. */
  anchor: boolean
  /** An edge leaves or enters this row. */
  linked: boolean
  /** Centre of the row, relative to the node's top. */
  y: number
}

export interface LaidOutNode {
  id: string
  step: string
  kind: 'document' | 'population'
  title: string
  subtitle: string
  /** Documents held of this type, or rows in this population. */
  count: number | null
  countLabel: string
  fields: LaidOutField[]
  hiddenFieldCount: number
  /** Whether the type has an induced schema at all, as against one no rule uses. */
  hasSchema: boolean
  /** A step whose rows live on another step's table: drawn as a dashed note. */
  placeholder: boolean
  /** The columns of a borrowed population that hold this step's rows. */
  columns: string[]
  slot: number
  x: number
  y: number
  width: number
  height: number
  anchor: boolean
  /** False for a role the rules could not bind; null before any rules exist. */
  bound: boolean | null
  note: string
  /** A population drawn whole on this step: the same rows, dated differently. */
  sharedWith?: string
}

export interface LaidOutColumn {
  step: string
  index: number
  x: number
  width: number
  /** Document roles side by side: a step with two spans two slots. */
  slots: number
  nodes: LaidOutNode[]
}

export interface LaidOutEdge {
  kind: CycleEdgeKind
  ruleId: string
  label: string
  from: { node: string; field: string }
  to: { node: string; field: string }
  /** The polyline, already orthogonal, in strip coordinates. */
  points: Array<{ x: number; y: number }>
  /** True where the arrow skips a column and rides a bus. */
  rides: boolean
  bus: 'top' | 'bottom' | null
  /** The anchor's `COLUMN = field` pill, centred on its vertical run. */
  labelAt: { x: number; y: number; text: string } | null
}

export interface CycleLayout {
  columns: LaidOutColumn[]
  edges: LaidOutEdge[]
  /** Where the flow glyph sits in the gutter between two steps, at band height. */
  flowMarks: Array<{ x: number; y: number }>
  width: number
  height: number
  documentTop: number
  populationTop: number
  crossings: number
}

/**
 * A node is addressed by its step as well as its name.
 *
 * A table can be the population of one step and hold a few of another step's
 * columns, so `po_data` is two nodes on the strip. The backend names the step on
 * every edge end for exactly this reason; keying on the node alone put both
 * occurrences under one entry, gave the borrowed one the owner's fields and
 * routed the anchor out of the wrong column.
 */
export function placementKey(step: string, node: string): string {
  return `${step}\u0000${node}`
}

/** Per node, the fields an edge leaves or enters, in the order the edges do. */
export function relationshipFields(graph: CycleGraph): Map<string, string[]> {
  const order = new Map<string, string[]>()
  const add = (step: string, node: string, field: string) => {
    if (!node || !field) return
    const key = placementKey(step, node)
    const fields = order.get(key) ?? []
    if (!fields.includes(field)) fields.push(field)
    order.set(key, fields)
  }
  for (const edge of graph.edges) {
    add(edge.from.step, edge.from.node, edge.from.field)
    add(edge.to.step, edge.to.node, edge.to.field)
  }
  for (const step of graph.steps) {
    for (const document of step.documents) {
      for (const field of step.stated) {
        if (document.fields.some(item => item.name === field)) {
          add(step.name, document.node, field)
        }
      }
    }
  }
  return order
}

function fieldY(index: number): number {
  return FIELDS_TOP + index * METRICS.fieldHeight + METRICS.fieldHeight / 2
}

/**
 * Header, count line, field rows, and the lines that sit *below* them.
 *
 * The trailing lines are counted rather than measured, which is why every one
 * of them is rendered after the field list: a note above the fields would shift
 * each row off the arrow endpoint computed for it, and the arrows are the thing
 * this arithmetic exists to place.
 */
function nodeHeight(fieldCount: number, trailingLines: number): number {
  return (
    FIELDS_TOP +
    fieldCount * METRICS.fieldHeight +
    trailingLines * METRICS.trailingLineHeight +
    METRICS.nodePaddingBottom
  )
}

interface Marks {
  shown: Map<string, string[]>
  linked: Set<string>
  anchored: Set<string>
}

function markKey(step: string, node: string, field: string): string {
  return `${placementKey(step, node)}\u0000${field}`
}

function marks(graph: CycleGraph): Marks {
  const linked = new Set<string>()
  const anchored = new Set<string>()
  for (const edge of graph.edges) {
    for (const end of [edge.from, edge.to]) {
      linked.add(markKey(end.step, end.node, end.field))
      if (edge.kind === 'anchor') anchored.add(markKey(end.step, end.node, end.field))
    }
  }
  return { shown: relationshipFields(graph), linked, anchored }
}

function documentNodes(step: CycleGraphStep, marks: Marks, showAllFields: boolean): LaidOutNode[] {
  return step.documents.map(document => {
    const key = placementKey(step.name, document.node)
    const touched = marks.shown.get(key) ?? []
    const placeholder = Boolean(document.borrowed) && touched.length === 0
    const names = placeholder
      ? []
      : showAllFields
        ? document.fields.map(field => field.name)
        : touched
    const byName = new Map(document.fields.map(field => [field.name, field]))
    const fields: LaidOutField[] = names.map((name, index) => ({
      name,
      role: byName.get(name)?.role ?? '',
      stated: step.stated.includes(name),
      anchor: marks.anchored.has(markKey(step.name, document.node, name)),
      linked: marks.linked.has(markKey(step.name, document.node, name)),
      y: fieldY(index),
    }))
    const hiddenFieldCount = placeholder ? 0 : Math.max(0, document.fields.length - fields.length)
    const stepFields = document.step_fields ?? []
    const note = placeholder
      ? (stepFields.length
          ? `Same ${document.document_type} as ${document.owner_step ?? document.node}: ${stepFields.join(', ')}.`
          : `Same ${document.document_type} as ${document.owner_step ?? document.node}.`)
      : document.bound === false
        ? 'Not in the rules · nothing links here'
        : ''
    const pending = placeholder || fields.length ? 0 : 1
    return {
      id: document.node,
      step: step.name,
      kind: 'document',
      title: document.document_type,
      subtitle: document.label || document.document_type,
      count: document.count,
      countLabel: `${document.count} ${document.count === 1 ? 'document' : 'documents'}`,
      fields,
      hiddenFieldCount,
      hasSchema: document.fields.length > 0,
      placeholder,
      columns: placeholder ? stepFields : [],
      slot: 0,
      x: 0,
      y: 0,
      width: METRICS.columnWidth,
      height: placeholder
        ? METRICS.placeholderHeight
        : nodeHeight(fields.length, pending + (note ? 1 : 0) + (hiddenFieldCount ? 1 : 0)),
      anchor: false,
      bound: document.bound,
      note,
    }
  })
}

function populationNodes(step: CycleGraphStep, marks: Marks, showAllFields: boolean): LaidOutNode[] {
  return step.populations.map(population => {
    const key = placementKey(step.name, population.table)
    const touched = marks.shown.get(key) ?? []
    // A step whose rows live on another step's table is a note, not a table:
    // it lists nothing unless a rule actually reaches it there.
    const placeholder = population.borrowed && touched.length === 0
    const names = placeholder
      ? []
      : showAllFields
        ? population.columns
        : touched.length
          ? touched
          : population.columns.slice(0, 4)
    const fields: LaidOutField[] = names.map((name, index) => ({
      name,
      role: 'column',
      stated: false,
      anchor: marks.anchored.has(markKey(step.name, population.table, name)),
      linked: marks.linked.has(markKey(step.name, population.table, name)),
      y: fieldY(index),
    }))
    const rows = population.rows
    const hiddenFieldCount = placeholder ? 0 : Math.max(0, population.columns.length - fields.length)
    const note = population.owner_step
      ? `Same ${population.table} rows as ${population.owner_step}, dated here by ${population.columns.join(', ')}.`
      : population.borrowed
        ? `No population of its own: recorded on ${population.table} as ${population.columns.join(', ')}.`
        : ''
    return {
      id: population.table,
      step: step.name,
      kind: 'population',
      title: population.table,
      subtitle: population.borrowed ? 'columns on another step’s table' : 'population',
      count: rows,
      countLabel: rows === null ? 'rows unavailable' : `${rows} ${rows === 1 ? 'row' : 'rows'}`,
      fields,
      hiddenFieldCount,
      hasSchema: true,
      placeholder,
      columns: population.borrowed ? population.columns : [],
      slot: 0,
      x: 0,
      y: 0,
      width: METRICS.columnWidth,
      height: placeholder
        ? METRICS.placeholderHeight
        : nodeHeight(fields.length, (note ? 2 : 0) + (hiddenFieldCount ? 1 : 0)),
      anchor: population.anchor,
      bound: null,
      note,
      ...(population.owner_step ? { sharedWith: population.owner_step } : {}),
    }
  })
}

// --------------------------------------------------------------------------- //
// routing
// --------------------------------------------------------------------------- //

interface Placed {
  node: LaidOutNode
  slot: number
}

type Mode = 'vertical' | 'loop' | 'direct' | 'rider'

interface Classified {
  index: number
  edge: CycleEdge
  from: Placed
  to: Placed
  fromField: LaidOutField
  toField: LaidOutField
  mode: Mode
  forward: boolean
  /** Gutters this edge takes a vertical track in: the exit first, the entry second. */
  gutters: number[]
  bus: 'top' | 'bottom' | null
}

function classify(index: number, edge: CycleEdge, placed: Map<string, Placed>): Classified | null {
  const from = placed.get(placementKey(edge.from.step, edge.from.node))
  const to = placed.get(placementKey(edge.to.step, edge.to.node))
  if (!from || !to) return null
  const fromField = from.node.fields.find(field => field.name === edge.from.field)
  const toField = to.node.fields.find(field => field.name === edge.to.field)
  if (!fromField || !toField) return null
  const forward = to.slot >= from.slot
  const common = { index, edge, from, to, fromField, toField, forward }
  if (from.slot === to.slot) {
    const stacked = from.node.kind === 'population' && to.node.kind === 'document'
    if (edge.kind === 'anchor' && stacked) {
      return { ...common, mode: 'vertical', gutters: [], bus: null }
    }
    return { ...common, mode: 'loop', gutters: [from.slot], bus: null }
  }
  if (Math.abs(from.slot - to.slot) === 1) {
    return { ...common, mode: 'direct', gutters: [Math.min(from.slot, to.slot)], bus: null }
  }
  const exit = forward ? from.slot : from.slot - 1
  const entry = forward ? to.slot - 1 : to.slot
  const bus = from.node.kind === 'population' && to.node.kind === 'population' ? 'bottom' : 'top'
  return { ...common, mode: 'rider', gutters: [exit, entry], bus }
}

interface Frame {
  slotX: (slot: number) => number
  gutterLeft: (gutter: number) => number
  topLaneY: (rank: number) => number
  bottomLaneY: (rank: number, count: number) => number
}

/** One ordered list of users per gutter and per bus; what the optimiser permutes. */
interface Order {
  gutters: Map<number, number[]>
  buses: { top: number[]; bottom: number[] }
}

function trackX(frame: Frame, gutter: number, rank: number, count: number): number {
  const usable = METRICS.gutter - METRICS.trackInset * 2
  const spacing = count > 1 ? Math.min(METRICS.trackSpacing, usable / (count - 1)) : 0
  return frame.gutterLeft(gutter) + METRICS.trackInset + rank * spacing
}

function routeOne(item: Classified, order: Order, frame: Frame): LaidOutEdge {
  const { from, to, fromField, toField, forward, edge } = item
  const startY = from.node.y + fromField.y
  const endY = to.node.y + toField.y
  const common = {
    kind: edge.kind,
    ruleId: edge.rule_id,
    label: edge.label,
    from: { node: edge.from.node, field: edge.from.field },
    to: { node: edge.to.node, field: edge.to.field },
    labelAt: null,
  }
  const track = (gutter: number) => {
    const users = order.gutters.get(gutter) ?? []
    return trackX(frame, gutter, Math.max(0, users.indexOf(item.index)), users.length)
  }

  if (item.mode === 'vertical') {
    // Straight up the middle of the column, population row to document. The
    // one arrow on the strip that is not a field-to-field polyline, because
    // the two nodes sit on top of each other and a detour round the gutter
    // would say less than a line between them.
    const x = from.node.x + from.node.width / 2
    const top = to.node.y + to.node.height
    return {
      ...common,
      points: [
        { x, y: from.node.y },
        { x, y: top },
      ],
      rides: false,
      bus: null,
      labelAt: { x, y: (from.node.y + top) / 2, text: `${edge.from.field} = ${edge.to.field}` },
    }
  }

  if (item.mode === 'loop') {
    // Within one column: out the right edge, along the gutter, back in.
    const right = from.node.x + from.node.width
    const x = track(item.gutters[0])
    return {
      ...common,
      points: [
        { x: right, y: startY },
        { x, y: startY },
        { x, y: endY },
        { x: to.node.x + to.node.width, y: endY },
      ],
      rides: false,
      bus: null,
    }
  }

  const startX = forward ? from.node.x + from.node.width : from.node.x
  const endX = forward ? to.node.x : to.node.x + to.node.width

  if (item.mode === 'direct') {
    const x = track(item.gutters[0])
    return {
      ...common,
      points: [
        { x: startX, y: startY },
        { x, y: startY },
        { x, y: endY },
        { x: endX, y: endY },
      ],
      rides: false,
      bus: null,
    }
  }

  const bus = item.bus ?? 'top'
  const riders = order.buses[bus]
  const rank = Math.max(0, riders.indexOf(item.index))
  const busY = bus === 'top' ? frame.topLaneY(rank) : frame.bottomLaneY(rank, riders.length)
  const exit = track(item.gutters[0])
  const entry = track(item.gutters[1])
  return {
    ...common,
    points: [
      { x: startX, y: startY },
      { x: exit, y: startY },
      { x: exit, y: busY },
      { x: entry, y: busY },
      { x: entry, y: endY },
      { x: endX, y: endY },
    ],
    rides: true,
    bus,
  }
}

interface Run {
  edge: number
  x1: number
  y1: number
  x2: number
  y2: number
}

/**
 * A horizontal run of one arrow cutting through a vertical run of another.
 *
 * Touching does not count: two arrows leaving the same field share a stub, and
 * an arrow's own corners are where a horizontal meets a vertical. What is
 * counted is a proper crossing, where the intersection is strictly inside both
 * runs — the thing a reader has to disentangle.
 */
function crosses(a: Run, b: Run): boolean {
  const aVertical = a.x1 === a.x2
  const bVertical = b.x1 === b.x2
  if (aVertical === bVertical) {
    if (!aVertical) return false
    if (a.x1 !== b.x1) return false
    // Two vertical runs sharing a track: overlapping, which is worse than a
    // crossing and counted as one.
    const [aLow, aHigh] = a.y1 < a.y2 ? [a.y1, a.y2] : [a.y2, a.y1]
    const [bLow, bHigh] = b.y1 < b.y2 ? [b.y1, b.y2] : [b.y2, b.y1]
    return aLow < bHigh && bLow < aHigh
  }
  const vertical = aVertical ? a : b
  const horizontal = aVertical ? b : a
  const [low, high] = vertical.y1 < vertical.y2 ? [vertical.y1, vertical.y2] : [vertical.y2, vertical.y1]
  const [left, right] =
    horizontal.x1 < horizontal.x2 ? [horizontal.x1, horizontal.x2] : [horizontal.x2, horizontal.x1]
  return (
    vertical.x1 > left && vertical.x1 < right && horizontal.y1 > low && horizontal.y1 < high
  )
}

export function countCrossings(edges: LaidOutEdge[]): number {
  const runs: Run[] = []
  edges.forEach((edge, index) => {
    for (let point = 0; point < edge.points.length - 1; point += 1) {
      const a = edge.points[point]
      const b = edge.points[point + 1]
      if (a.x === b.x && a.y === b.y) continue
      runs.push({ edge: index, x1: a.x, y1: a.y, x2: b.x, y2: b.y })
    }
  })
  let crossings = 0
  for (let i = 0; i < runs.length; i += 1) {
    for (let j = i + 1; j < runs.length; j += 1) {
      if (runs[i].edge === runs[j].edge) continue
      if (crosses(runs[i], runs[j])) crossings += 1
    }
  }
  return crossings
}

function routeAll(items: Classified[], order: Order, frame: Frame): LaidOutEdge[] {
  return items.map(item => routeOne(item, order, frame))
}

/**
 * Order each node's rows to follow the arrows.
 *
 * The page lists a node's fields in the order the rules name them, which is a
 * fact about the rules and not about the drawing. Two things decide whether
 * arrows into one node can be drawn without crossing. A rider comes down from
 * the top bus, so its vertical run covers every row above the one it enters:
 * a short hop, which runs straight across the gutter at its own row, must
 * therefore enter *below* every rider — and above every rider that comes up
 * from the bottom bus. Among rows reached the same way, each is then pulled
 * towards the rows it is joined to — the barycentre heuristic of layered graph
 * drawing — in two sweeps, so that a pair of riders between the same two
 * nodes nests instead of crossing. The anchor is left out: it is a vertical
 * arrow between two nodes and cares about no row.
 */
function orderRows(items: Classified[]): void {
  const nodes = new Map<LaidOutNode, true>()
  for (const item of items) {
    nodes.set(item.from.node, true)
    nodes.set(item.to.node, true)
  }
  const rowY = (placed: Placed, field: LaidOutField) => placed.node.y + field.y
  const reach = (item: Classified) =>
    item.mode === 'rider' ? (item.bus === 'bottom' ? 2 : 0) : 1
  for (let sweep = 0; sweep < 2; sweep += 1) {
    for (const node of nodes.keys()) {
      if (node.fields.length < 2) continue
      const pulls = new Map<LaidOutField, Array<{ reach: number; y: number }>>()
      const pull = (field: LaidOutField, entry: { reach: number; y: number }) => {
        pulls.set(field, [...(pulls.get(field) ?? []), entry])
      }
      for (const item of items) {
        if (item.mode === 'vertical') continue
        if (item.from.node === node) {
          pull(item.fromField, { reach: reach(item), y: rowY(item.to, item.toField) })
        }
        if (item.to.node === node) {
          pull(item.toField, { reach: reach(item), y: rowY(item.from, item.fromField) })
        }
      }
      const average = (values: number[]) => values.reduce((sum, value) => sum + value, 0) / values.length
      const key = (field: LaidOutField) => {
        const pulled = pulls.get(field)
        if (!pulled?.length) return { reach: 1, centre: node.y + field.y }
        return {
          reach: average(pulled.map(entry => entry.reach)),
          centre: average(pulled.map(entry => entry.y)),
        }
      }
      const ordered = node.fields
        .map((field, index) => ({ field, index, ...key(field) }))
        .sort((a, b) => a.reach - b.reach || a.centre - b.centre || a.index - b.index)
        .map(entry => entry.field)
      node.fields.splice(0, node.fields.length, ...ordered)
      node.fields.forEach((field, index) => { field.y = fieldY(index) })
    }
  }
}

/**
 * The arrangement the search starts from, built to nest rather than to cross.
 *
 * A rider hugs the node it is attached to: in the gutter it leaves through, its
 * track sits nearest its source, and in the one it arrives through, nearest its
 * target. Among riders attached to the same node the one from the higher row
 * takes the nearer track and the outer lane, so a lower rider's stub never has
 * to cross a higher rider's vertical run — the mirror image on the bottom bus.
 * A short hop between neighbours takes the middle of the gutter, outside the
 * riders on either side. What is left after that is a handful of ties the
 * search below settles.
 */
function initialOrder(items: Classified[]): Order {
  const gutters = new Map<number, number[]>()
  const buses = { top: [] as number[], bottom: [] as number[] }
  type Use = { index: number; side: 'left' | 'middle' | 'right'; nearness: number }
  const uses = new Map<number, Use[]>()
  const use = (gutter: number, entry: Use) => {
    const list = uses.get(gutter) ?? []
    list.push(entry)
    uses.set(gutter, list)
  }
  const rowY = (placed: Placed, field: LaidOutField) => placed.node.y + field.y
  for (const item of items) {
    if (item.mode === 'vertical') continue
    if (item.mode === 'loop') {
      use(item.gutters[0], { index: item.index, side: 'left', nearness: 1e6 })
      continue
    }
    if (item.mode === 'direct') {
      use(item.gutters[0], { index: item.index, side: 'middle', nearness: item.index })
      continue
    }
    // A rider: nearest first, which on the top bus is the higher row and on
    // the bottom bus the lower one.
    const sign = item.bus === 'bottom' ? -1 : 1
    use(item.gutters[0], {
      index: item.index,
      side: item.forward ? 'left' : 'right',
      nearness: sign * rowY(item.from, item.fromField),
    })
    use(item.gutters[1], {
      index: item.index,
      side: item.forward ? 'right' : 'left',
      nearness: sign * rowY(item.to, item.toField),
    })
    buses[item.bus ?? 'top'].push(item.index)
  }
  for (const [gutter, entries] of uses) {
    const left = entries.filter(entry => entry.side === 'left').sort((a, b) => a.nearness - b.nearness)
    const middle = entries.filter(entry => entry.side === 'middle').sort((a, b) => a.nearness - b.nearness)
    const right = entries.filter(entry => entry.side === 'right').sort((a, b) => b.nearness - a.nearness)
    const ordered: number[] = []
    for (const entry of [...left, ...middle, ...right]) {
      if (!ordered.includes(entry.index)) ordered.push(entry.index)
    }
    gutters.set(gutter, ordered)
  }
  // Lanes outermost first: the rider from the higher row on the top bus, from
  // the lower row on the bottom bus.
  const byIndex = new Map(items.map(item => [item.index, item]))
  for (const bus of ['top', 'bottom'] as const) {
    const sign = bus === 'bottom' ? -1 : 1
    buses[bus].sort((a, b) => {
      const first = byIndex.get(a)!
      const second = byIndex.get(b)!
      return (
        sign * (rowY(first.from, first.fromField) - rowY(second.from, second.fromField)) ||
        a - b
      )
    })
  }
  return { gutters, buses }
}

/** Wall-clock budget for the crossing-reduction pass so dense graphs never block the UI. */
export const DEFAULT_MAX_CROSSING_TIME_MS = 50

/** Skip quadratic two-move search once the move list grows beyond a small strip. */
const TWO_MOVE_MAX_MOVES = 80

export interface LayoutCycleOptions {
  showAllFields?: boolean
  /**
   * When provided, only `assert` edges whose `rule_id` is in this set are drawn;
   * structural skeleton edges (`join`, `anchor`, `table_join`) are always kept.
   * Omit or pass `null` to draw every edge in the graph.
   */
  visibleAssertions?: ReadonlySet<string> | null
  /** Wall-clock budget in ms for crossing reduction (defaults to 50 ms). */
  maxCrossingTimeMs?: number
}

/** Return a copy of `graph` keeping structural edges and only scoped assertions. */
export function filterCycleGraph(
  graph: CycleGraph,
  visibleAssertions?: ReadonlySet<string> | null,
): CycleGraph {
  if (visibleAssertions == null) return graph
  return {
    ...graph,
    edges: graph.edges.filter(
      edge => edge.kind !== 'assert' || visibleAssertions.has(edge.rule_id),
    ),
  }
}

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

/**
 * Swap pairs within a gutter's track order or a bus's lane order while a swap
 * reduces the crossing count.
 *
 * Started from list order, so a strip whose rows already follow the arrows
 * routes with no crossing and this finds nothing to do. Bounded by wall-clock
 * time (default 50 ms) as well as evaluation count, and skips the quadratic
 * two-move pass when the move list is large.
 */
function minimiseCrossings(
  items: Classified[],
  frame: Frame,
  maxTimeMs: number = DEFAULT_MAX_CROSSING_TIME_MS,
): { edges: LaidOutEdge[]; crossings: number } {
  orderRows(items)
  const order = initialOrder(items)
  let best = routeAll(items, order, frame)
  let bestCount = countCrossings(best)
  if (bestCount === 0 || maxTimeMs <= 0) {
    return { edges: best, crossings: bestCount }
  }

  // What may be permuted: the track order in each gutter, the lane order on
  // each bus, and the row order inside a node. The rows are the mockup's "rows
  // ordered to follow the arrows": two arrows into one node from different
  // columns cross unless the row the nearer one enters sits below the row the
  // farther one reaches, and only the geometry knows which that is. A node's
  // rows are re-numbered after every swap so the endpoints move with them.
  const nodes = new Map<LaidOutNode, true>()
  for (const item of items) {
    nodes.set(item.from.node, true)
    nodes.set(item.to.node, true)
  }
  const swapIn = (list: unknown[], i: number, j: number) => {
    ;[list[i], list[j]] = [list[j], list[i]]
  }
  const lists: Array<{ list: unknown[]; after?: () => void }> = [
    ...[...order.gutters.values()].map(list => ({ list })),
    { list: order.buses.top },
    { list: order.buses.bottom },
    ...[...nodes.keys()]
      .filter(node => node.fields.length > 1)
      .map(node => ({
        list: node.fields,
        after: () => node.fields.forEach((field, index) => { field.y = fieldY(index) }),
      })),
  ]
  // A move applies itself and hands back its undo.
  type Move = () => () => void
  const moves: Move[] = []
  for (const { list, after } of lists) {
    for (let i = 0; i < list.length; i += 1) {
      for (let j = i + 1; j < list.length; j += 1) {
        moves.push(() => {
          swapIn(list, i, j)
          after?.()
          return () => {
            swapIn(list, i, j)
            after?.()
          }
        })
      }
    }
  }
  // Two riders on one bus trade places wholesale — lane, exit track and entry
  // track together — because a nested pair stays nested only if all three
  // move, and exchanging one at a time passes through worse arrangements.
  for (const riders of [order.buses.top, order.buses.bottom]) {
    for (let i = 0; i < riders.length; i += 1) {
      for (let j = i + 1; j < riders.length; j += 1) {
        moves.push(() => {
          const a = riders[i]
          const b = riders[j]
          const undos: Array<() => void> = []
          for (const list of [riders, ...order.gutters.values()]) {
            const ai = list.indexOf(a)
            const bi = list.indexOf(b)
            if (ai < 0 || bi < 0) continue
            swapIn(list, ai, bi)
            undos.push(() => swapIn(list, ai, bi))
          }
          return () => undos.forEach(undo => undo())
        })
      }
    }
  }

  // Steepest descent, two moves deep on small graphs. When no single move
  // helps, pairs of moves are tried only if the move list is small; otherwise
  // the single-move optimum stands. Bounded by wall-clock time so a dense
  // graph never stalls the main thread.
  const evaluate = () => countCrossings(routeAll(items, order, frame))
  const deadline = nowMs() + maxTimeMs
  let budget = 20_000
  const hasBudget = () => budget > 0 && nowMs() < deadline
  while (bestCount > 0 && hasBudget()) {
    let gained = false
    for (const move of moves) {
      if (!hasBudget()) break
      const undo = move()
      budget -= 1
      const count = evaluate()
      if (count < bestCount) {
        bestCount = count
        gained = true
        break
      }
      undo()
    }
    if (gained) continue
    if (moves.length > TWO_MOVE_MAX_MOVES || !hasBudget()) break
    for (let i = 0; i < moves.length && !gained && hasBudget(); i += 1) {
      const undoFirst = moves[i]()
      for (let j = 0; j < moves.length && hasBudget(); j += 1) {
        if (j === i) continue
        const undoSecond = moves[j]()
        budget -= 1
        const count = evaluate()
        if (count < bestCount) {
          bestCount = count
          gained = true
          break
        }
        undoSecond()
      }
      if (!gained) undoFirst()
    }
    if (!gained) break
  }
  best = routeAll(items, order, frame)
  bestCount = countCrossings(best)
  return { edges: best, crossings: bestCount }
}

// --------------------------------------------------------------------------- //
// layout
// --------------------------------------------------------------------------- //

export function layoutCycle(
  graph: CycleGraph,
  options: LayoutCycleOptions = {},
): CycleLayout {
  const showAllFields = options.showAllFields ?? false
  const effective = filterCycleGraph(graph, options.visibleAssertions)
  const marked = marks(effective)
  const columns: LaidOutColumn[] = []
  const placed = new Map<string, Placed>()
  const slotX = (slot: number) => METRICS.padX + slot * (METRICS.columnWidth + METRICS.gutter)

  // Columns first, slot by slot. A step with two roles spans two slots, and the
  // next step starts after both — the second document is beside the first, not
  // under it, because the roles are peers in the flow.
  let slot = 0
  effective.steps.forEach((step, index) => {
    const documents = documentNodes(step, marked, showAllFields)
    const populations = populationNodes(step, marked, showAllFields)
    const slots = Math.max(1, documents.length)
    documents.forEach((node, offset) => {
      node.slot = slot + offset
      node.x = slotX(node.slot)
      placed.set(placementKey(step.name, node.id), { node, slot: node.slot })
    })
    populations.forEach(node => {
      node.slot = slot
      node.x = slotX(slot)
      placed.set(placementKey(step.name, node.id), { node, slot })
    })
    columns.push({
      step: step.name,
      index,
      x: slotX(slot),
      width: slots * METRICS.columnWidth + (slots - 1) * METRICS.gutter,
      slots,
      nodes: [...documents, ...populations],
    })
    slot += slots
  })
  const totalSlots = slot

  // How many lanes each bus needs decides where the documents start, so the
  // arrows are classified before anything is placed vertically.
  const items = effective.edges
    .map((edge, index) => classify(index, edge, placed))
    .filter((item): item is Classified => item !== null)
  const topRiders = items.filter(item => item.bus === 'top').length
  const bottomRiders = items.filter(item => item.bus === 'bottom').length

  const headerBottom = METRICS.headerTop + METRICS.headerHeight
  const firstTopLane = headerBottom + METRICS.busGap
  const documentTop = topRiders
    ? firstTopLane + (topRiders - 1) * METRICS.busLane + METRICS.busClearance
    : headerBottom + METRICS.bandGap
  const documentHeight = columns.reduce<number>(
    (tallest, column) =>
      Math.max(
        tallest,
        ...column.nodes.filter(node => node.kind === 'document').map(node => node.height),
      ),
    0,
  )
  const populationTop = documentTop + (documentHeight ? documentHeight + METRICS.laneGap : 0)
  let lowest = documentTop
  for (const column of columns) {
    let next = populationTop
    for (const node of column.nodes) {
      if (node.kind === 'document') {
        node.y = documentTop
      } else {
        node.y = next
        next += node.height + METRICS.populationGap
      }
      lowest = Math.max(lowest, node.y + node.height)
    }
  }
  const firstBottomLane = lowest + METRICS.busGap

  const frame: Frame = {
    slotX,
    gutterLeft: gutter => slotX(gutter) + METRICS.columnWidth,
    topLaneY: rank => firstTopLane + rank * METRICS.busLane,
    bottomLaneY: (rank, count) => firstBottomLane + (count - 1 - rank) * METRICS.busLane,
  }
  const { edges, crossings } = minimiseCrossings(items, frame, options.maxCrossingTimeMs)

  const flowMarks = columns.slice(0, -1).map(column => ({
    x: column.x + column.width + METRICS.gutter / 2 - 8,
    y: METRICS.headerTop + 2,
  }))
  const width = METRICS.padX * 2 + totalSlots * METRICS.columnWidth + Math.max(0, totalSlots - 1) * METRICS.gutter
  const height =
    lowest +
    (bottomRiders ? METRICS.busGap + (bottomRiders - 1) * METRICS.busLane + METRICS.busClearance : 0) +
    METRICS.padBottom
  return { columns, edges, flowMarks, width, height, documentTop, populationTop, crossings }
}
