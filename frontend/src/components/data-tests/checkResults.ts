/**
 * A data test's result, read check by check.
 *
 * The run stores one stacked exception frame, each row stamped with the check
 * that produced it (`_step_label`) and the condition it failed (`_reason`). The
 * page used to show the checks in one list and the reasons in another, in a
 * different order, with a population figure driven by a check the run itself
 * doubted. Here every row is put back under its check, counted in records
 * rather than rows, and the warnings the run wrote about a check sit on it.
 */
import type { DataTest, DataTestExceptionDisposition, DataTestResult, FramePayload } from '../../types'
import { firstSentence, humanizeColumn, plainCondition, recordNoun } from './plainCondition'

export type Cell = string | number | boolean | null

export interface CheckReason {
  /** The stored label: the key a ruling is recorded against. */
  label: string
  /** The label in words, or the stored label where it could not be read. */
  words: string
  readable: boolean
  records: string[]
  /** The columns this condition reads. */
  columns: string[]
  /** The other checks this same condition also flagged, by number. */
  alsoIn: number[]
}

export interface CheckResult {
  key: string
  number: number
  label: string
  description: string
  instruction: string
  code: string
  status: 'ok' | 'bad' | 'error' | 'open'
  error: string | null
  /** Distinct records this check flagged. */
  records: string[]
  /** Rows the check returned, where records cannot be counted. */
  rowCount: number
  reasons: CheckReason[]
  warnings: string[]
  /** Flags (nearly) the whole population and the run doubts it. */
  doubted: boolean
  /** An earlier check that flagged exactly these records. */
  sameAs: number | null
  frame: FramePayload
  /** The columns worth showing for this check's rows, in order. */
  columns: string[]
  /** The columns its conditions read. */
  read: string[]
}

export interface Finding {
  records: string[]
  reasons: string[]
  checks: number[]
}

export interface CheckReading {
  checks: CheckResult[]
  entityKey: string | null
  noun: string
  nounOne: string
  population: number | null
  /** Distinct records failing a check the run does not doubt. */
  failing: string[]
  /** Records grouped by the exact set of conditions they failed. */
  findings: Finding[]
  /** Warnings that name no check. */
  general: string[]
  /** Whether the stored frame is cut short, so record counts are partial. */
  truncated: boolean
}

const INTERNAL = new Set(['_step_id', '_step_label', '_reason'])

/** `VERIFIED_BY_ID` → `verified by ID` inside a sentence the run wrote. */
export function humanizeSentence(text: string): string {
  return text.replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g, name => humanizeColumn(name))
}

/**
 * A run's note in the page's own terms: checks by number, columns in words.
 * `Steps 'Verification precedes…' and 'Approver is…' excepted the same 3 rows`
 * becomes `Checks 2 and 4 excepted the same 3 rows`.
 */
export function restateWarning(text: string, labels: string[]): string {
  let out = text
  labels.forEach((label, index) => {
    out = out.split(`Step '${label}'`).join(`Check ${index + 1}`)
    out = out.split(`'${label}'`).join(`check ${index + 1}`)
  })
  out = out.replace(/\bSteps check (\d+) and check (\d+)/g, 'Checks $1 and $2')
  return humanizeSentence(out)
}

/** The check names a warning is about: `Step 'X'`, `Steps 'X' and 'Y'`. */
function namedChecks(warning: string, labels: string[]): string[] {
  return labels.filter(label => warning.includes(`'${label}'`) || warning.includes(`“${label}”`))
}

function columnIndex(frame: FramePayload | null, name: string) {
  return frame ? frame.columns.indexOf(name) : -1
}

export function readChecks(test: DataTest, result: DataTestResult | null): CheckReading {
  const frame = result?.exception_frame ?? null
  const profile = result?.exception_profile ?? null
  const entityKey = profile?.entity_key ?? null
  const population = profile?.population ?? null
  const stepAt = columnIndex(frame, '_step_label')
  const reasonAt = columnIndex(frame, '_reason')
  const keyAt = entityKey ? columnIndex(frame, entityKey) : -1
  const truncated = Boolean(frame && profile && frame.rows.length < profile.row_count)

  const steps = test.steps ?? []
  const stepResults = result?.step_results ?? []
  const base = steps.length
    ? steps.map((step, index) => ({
      key: step.step_id || `step-${index}`,
      label: step.label || `Check ${index + 1}`,
      instruction: step.instruction ?? '',
      code: step.code ?? '',
      result: stepResults.find(item => (step.step_id && item.step_id === step.step_id) || item.step_label === step.label) ?? null,
    }))
    : stepResults.map(item => ({ key: item.step_id, label: item.step_label, instruction: '', code: '', result: item }))
  const labels = base.map(item => item.label)

  const warningsAll = [
    ...(result?.semantic_issues ?? []),
    ...(test.semantic_warnings ?? []),
  ].filter((warning, index, all) => all.indexOf(warning) === index && warning !== result?.verdict_text && warning !== result?.error)
  const general = warningsAll.filter(warning => !namedChecks(warning, labels).length)

  // Which checks each reason appears under, so a ruling made in one says it
  // also covers the other.
  const reasonColumns = new Map((profile?.reasons ?? []).map(reason => [reason.label, reason.columns]))
  const reasonChecks = new Map<string, Set<number>>()
  if (frame && stepAt >= 0 && reasonAt >= 0) {
    for (const row of frame.rows) {
      const check = labels.indexOf(String(row[stepAt]))
      if (check < 0) continue
      const reason = String(row[reasonAt])
      if (!reasonChecks.has(reason)) reasonChecks.set(reason, new Set())
      reasonChecks.get(reason)!.add(check + 1)
    }
  }

  const checks: CheckResult[] = base.map((item, index) => {
    const rows = frame && stepAt >= 0 ? frame.rows.filter(row => row[stepAt] === item.label) : []
    const records = keyAt >= 0 ? [...new Set(rows.map(row => String(row[keyAt])))] : []
    const byReason = new Map<string, Set<string>>()
    if (reasonAt >= 0) {
      for (const row of rows) {
        const reason = String(row[reasonAt])
        if (!byReason.has(reason)) byReason.set(reason, new Set())
        if (keyAt >= 0) byReason.get(reason)!.add(String(row[keyAt]))
      }
    }
    const reasons: CheckReason[] = [...byReason.entries()]
      .map(([label, keys]) => {
        const words = plainCondition(label)
        return {
          label,
          words: words ?? label,
          readable: words !== null,
          records: [...keys],
          columns: reasonColumns.get(label) ?? [],
          alsoIn: [...(reasonChecks.get(label) ?? [])].filter(number => number !== index + 1).sort((a, b) => a - b),
        }
      })
      .sort((a, b) => b.records.length - a.records.length)

    const count = item.result?.exception_count ?? rows.length
    const status: CheckResult['status'] = item.result?.error || item.result?.status === 'error'
      ? 'error'
      : count > 0 ? 'bad' : item.result ? 'ok' : 'open'
    const warnings = warningsAll.filter(warning => namedChecks(warning, [item.label]).length)
    const flagged = records.length || count
    const doubted = warnings.length > 0 && population != null && population > 0 && flagged >= population * 0.9

    return {
      key: item.key,
      number: index + 1,
      label: item.label,
      description: firstSentence(item.instruction),
      // The rest of the instruction: the first sentence is already the description.
      instruction: item.instruction.trim().slice(firstSentence(item.instruction).length).trim(),
      code: item.code,
      status,
      error: item.result?.error ?? null,
      records,
      rowCount: count,
      reasons,
      warnings: warnings.map(warning => restateWarning(warning, labels)),
      doubted,
      sameAs: null,
      frame: { columns: frame?.columns ?? [], dtypes: frame?.dtypes ?? [], rows },
      columns: [],
      read: [],
    }
  })

  // An earlier check that flagged exactly the same records.
  for (const check of checks) {
    if (!check.records.length) continue
    const mine = [...check.records].sort().join('\u0000')
    const earlier = checks.find(other => other.number < check.number
      && other.records.length === check.records.length
      && [...other.records].sort().join('\u0000') === mine)
    check.sameAs = earlier?.number ?? null
  }

  // Columns per check: the identifier, what its conditions read, and what its
  // own code added (populated here, empty on every other check's rows) — an
  // approver's name and limit, not the whole stacked frame.
  if (frame) {
    for (const check of checks) {
      const rows = check.frame.rows
      const others = frame.rows.filter(row => stepAt >= 0 && row[stepAt] !== check.label)
      const filled = (index: number, set: Cell[][]) => set.some(row => row[index] !== null && row[index] !== '')
      const read = new Set(check.reasons.flatMap(reason => reasonColumns.get(reason.label) ?? []))
      const wanted = frame.columns.filter((column, index) => {
        if (INTERNAL.has(column) || column === entityKey) return false
        if (!filled(index, rows) && !read.has(column)) return false
        return read.has(column) || (others.length > 0 && !filled(index, others))
      })
      check.columns = [...(entityKey && keyAt >= 0 ? [entityKey] : []), ...wanted.slice(0, 6)]
      check.read = frame.columns.filter(column => read.has(column))
    }
  }

  const failing = [...new Set(checks.filter(check => !check.doubted).flatMap(check => check.records))]

  // Records that failed the same set of conditions are one finding: three
  // invoices with no approver are one problem, whichever checks noticed it.
  const conditionsOf = new Map<string, { reasons: Set<string>; checks: Set<number> }>()
  for (const check of checks) {
    if (check.doubted) continue
    for (const reason of check.reasons) {
      for (const record of reason.records) {
        if (!conditionsOf.has(record)) conditionsOf.set(record, { reasons: new Set(), checks: new Set() })
        conditionsOf.get(record)!.reasons.add(reason.words)
        conditionsOf.get(record)!.checks.add(check.number)
      }
    }
  }
  const grouped = new Map<string, Finding>()
  for (const [record, value] of conditionsOf) {
    const reasons = [...value.reasons].sort()
    const signature = reasons.join('\u0000')
    if (!grouped.has(signature)) grouped.set(signature, { records: [], reasons, checks: [] })
    const finding = grouped.get(signature)!
    finding.records.push(record)
    finding.checks = [...new Set([...finding.checks, ...value.checks])].sort((a, b) => a - b)
  }
  const findings = [...grouped.values()].sort((a, b) => b.records.length - a.records.length)

  return {
    checks,
    entityKey,
    noun: recordNoun(entityKey, profile?.population_table),
    nounOne: recordNoun(entityKey, profile?.population_table, 1),
    population,
    failing,
    findings,
    general: general.map(warning => restateWarning(warning, labels)),
    truncated,
  }
}

/** One row per record: which checks it failed and why, for the by-record view. */
export function recordFrame(reading: CheckReading): FramePayload {
  const byRecord = new Map<string, { checks: Set<number>; reasons: Set<string> }>()
  for (const check of reading.checks) {
    for (const reason of check.reasons) {
      for (const record of reason.records) {
        if (!byRecord.has(record)) byRecord.set(record, { checks: new Set(), reasons: new Set() })
        byRecord.get(record)!.checks.add(check.number)
        byRecord.get(record)!.reasons.add(reason.words)
      }
    }
  }
  const rows = [...byRecord.entries()]
    .sort((a, b) => b[1].checks.size - a[1].checks.size || a[0].localeCompare(b[0]))
    .map(([record, value]) => [
      record,
      [...value.checks].sort((a, b) => a - b).join(', '),
      [...value.reasons].sort().map((reason, index) => (index ? reason.charAt(0).toLowerCase() + reason.slice(1) : reason)).join('; '),
    ] as Cell[])
  return {
    columns: [reading.entityKey ?? 'Record', 'Checks failed', 'Why'],
    dtypes: ['String', 'String', 'String'],
    rows,
  }
}

/**
 * Enriched by-record frame for the UI: adds each record's ruling summary plus
 * non-empty underlying row fields so expanding any record reveals its details.
 */
export function recordDetailFrame(
  reading: CheckReading,
  dispositions: DataTestExceptionDisposition[],
): { frame: FramePayload; visibleColumns: string[] } {
  const entityKey = reading.entityKey
  const byKey = new Map(dispositions.map(item => [item.key, item]))
  const byRecord = new Map<string, {
    checks: Set<number>
    reasons: Set<string>
    rawReasons: Set<string>
    fields: Map<string, Cell>
  }>()
  const extraColumns: string[] = []
  const extraSet = new Set<string>()

  for (const check of reading.checks) {
    const keyAt = entityKey ? check.frame.columns.indexOf(entityKey) : -1
    const fieldByRecord = new Map<string, Map<string, Cell>>()
    if (keyAt >= 0) {
      for (const row of check.frame.rows) {
        const id = String(row[keyAt])
        if (!fieldByRecord.has(id)) fieldByRecord.set(id, new Map())
        const bag = fieldByRecord.get(id)!
        check.frame.columns.forEach((col, idx) => {
          if (INTERNAL.has(col) || col === entityKey) return
          const cell = row[idx]
          if (cell !== null && cell !== '' && !bag.has(col)) {
            bag.set(col, cell)
            if (!extraSet.has(col)) {
              extraSet.add(col)
              extraColumns.push(col)
            }
          }
        })
      }
    }
    for (const reason of check.reasons) {
      for (const record of reason.records) {
        if (!byRecord.has(record)) {
          byRecord.set(record, {
            checks: new Set(), reasons: new Set(), rawReasons: new Set(), fields: new Map(),
          })
        }
        const entry = byRecord.get(record)!
        entry.checks.add(check.number)
        entry.reasons.add(reason.words)
        entry.rawReasons.add(reason.label)
        const extra = fieldByRecord.get(record)
        if (extra) {
          for (const [k, v] of extra) if (!entry.fields.has(k)) entry.fields.set(k, v)
        }
      }
    }
  }

  function rulingSummary(rawReasons: Set<string>): string {
    const states = [...rawReasons].map(label => {
      const d = byKey.get(label)
      if (!d || d.stale || d.state === 'pending') return 'open'
      if (d.source !== 'auditor') return 'ai'
      return d.state
    })
    if (states.every(s => s === 'accepted')) return 'Explained'
    if (states.some(s => s === 'exception')) return 'Exception'
    if (states.some(s => s === 'needs_review')) return 'Needs evidence'
    if (states.some(s => s === 'ai') && !states.some(s => s === 'open')) return 'AI suggested'
    return 'Open'
  }

  const keyCol = entityKey ?? 'Record'
  const visibleColumns = [keyCol, 'Checks failed', 'Why', 'Ruling']
  const columns = [...visibleColumns, ...extraColumns]
  const dtypes = columns.map(() => 'String')
  const rows = [...byRecord.entries()]
    .sort((a, b) => b[1].checks.size - a[1].checks.size || a[0].localeCompare(b[0]))
    .map(([record, value]) => [
      record,
      [...value.checks].sort((a, b) => a - b).join(', '),
      [...value.reasons].sort().map((reason, index) => (index ? reason.charAt(0).toLowerCase() + reason.slice(1) : reason)).join('; '),
      rulingSummary(value.rawReasons),
      ...extraColumns.map(col => value.fields.get(col) ?? null),
    ] as Cell[])

  return {
    frame: { columns, dtypes, rows },
    visibleColumns,
  }
}

/** The values a doubted check saw in the column it judged, most common first. */
export function valueCounts(check: CheckResult, column: string): Array<{ value: string; count: number }> {
  const index = check.frame.columns.indexOf(column)
  if (index < 0) return []
  const counts = new Map<string, number>()
  for (const row of check.frame.rows) {
    const value = row[index] == null || row[index] === '' ? '(blank)' : String(row[index])
    counts.set(value, (counts.get(value) ?? 0) + 1)
  }
  return [...counts.entries()].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count)
}
