/**
 * Plain words for what a data test's code checked.
 *
 * A run names the reason each row failed after the condition in its Polars
 * code, because that is all it has: `(pl.col('VERIFIER_JOB_TITLE')
 * .str.strip_chars().str.to_lowercase() != 'finance officer').fill_null(True)`
 * was a heading on the results page. The shapes AI-written checks use are few —
 * a column missing, present, compared with another column or with a value,
 * joined by and/or — so they are read back as a sentence here. Anything outside
 * those shapes returns null and the caller says so rather than guessing.
 */

const ACRONYMS = new Set(['id', 'po', 'grn', 'pr', 'gl', 'vat', 'gst', 'ntn', 'iban', 'fx', 'kyc', 'sla', 'sop', 'alco', 'swift', 'rcm', 'pkr', 'usd'])

/** `MAX_APPROVAL_AMOUNT` → `max approval amount`; `PO_NUMBER` → `PO number`. */
export function humanizeColumn(name: string): string {
  return name
    .split(/[_\s]+/)
    .filter(Boolean)
    .map(word => (ACRONYMS.has(word.toLowerCase()) ? word.toUpperCase() : word.toLowerCase()))
    .join(' ')
}

function capitalise(text: string): string {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text
}

/**
 * What a record is called: `INVOICE_ID` → `invoices`, `PO_NUMBER` → `POs`.
 * Falls back to the table, then to `records`.
 */
export function recordNoun(entityKey?: string | null, table?: string | null, count = 2): string {
  const source = (entityKey ?? '').replace(/_(ID|NO|NUMBER|KEY|REF|CODE)$/i, '')
    || (table ?? '').replace(/_(data|details|file|table|master)$/i, '')
  if (!source) return count === 1 ? 'record' : 'records'
  const noun = humanizeColumn(source)
  if (count === 1) return noun.endsWith('s') && !/ss$/.test(noun) ? noun.slice(0, -1) : noun
  if (noun.endsWith('s')) return noun
  if (/[^aeiou]y$/.test(noun)) return `${noun.slice(0, -1)}ies`
  return `${noun}s`
}

const COMPARISONS: Array<[string, string]> = [
  ['>=', 'is at least'],
  ['<=', 'is at most'],
  ['!=', 'is not'],
  ['==', 'equals'],
  ['>', 'is above'],
  ['<', 'is below'],
]

/** Strip the wrappers that change nothing a reader cares about. */
function unwrap(expression: string): string {
  let text = expression.trim()
  let changed = true
  while (changed) {
    changed = false
    const fill = /^(.*)\.fill_null\((?:True|False)\)$/s.exec(text)
    if (fill) { text = fill[1].trim(); changed = true }
    if (text.startsWith('(') && text.endsWith(')') && balanced(text.slice(1, -1))) {
      text = text.slice(1, -1).trim()
      changed = true
    }
  }
  return text
}

function balanced(text: string): boolean {
  let depth = 0
  for (const char of text) {
    if (char === '(') depth += 1
    if (char === ')') depth -= 1
    if (depth < 0) return false
  }
  return depth === 0
}

/** Split on a top-level operator (`&` or `|`), ignoring ones inside brackets. */
function splitTop(text: string, operator: '&' | '|'): string[] {
  const parts: string[] = []
  let depth = 0
  let start = 0
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]
    if (char === '(') depth += 1
    else if (char === ')') depth -= 1
    else if (char === operator && depth === 0) {
      parts.push(text.slice(start, index))
      start = index + 1
    }
  }
  parts.push(text.slice(start))
  return parts.map(part => part.trim()).filter(Boolean)
}

/** A column reference, with the text clean-ups that do not change its meaning. */
function column(operand: string): string | null {
  const match = /^pl\.col\(\s*['"]([^'"]+)['"]\s*\)((?:\.str\.(?:strip_chars|to_lowercase|to_uppercase)\(\))*)$/
    .exec(operand.trim())
  return match ? match[1] : null
}

function operandWords(operand: string): string | null {
  const name = column(operand)
  if (name) return humanizeColumn(name)
  const text = operand.trim()
  const quoted = /^['"](.*)['"]$/.exec(text)
  if (quoted) return `“${quoted[1]}”`
  if (/^-?\d+(\.\d+)?$/.test(text)) return Number(text).toLocaleString()
  if (text === 'True' || text === 'False') return text.toLowerCase()
  return null
}

/** One clause: a missing/present test or a comparison. */
function clause(text: string): { words: string; subject: string | null } | null {
  const body = unwrap(text)
  const nullCheck = /^(.*)\.(is_null|is_not_null)\(\)$/.exec(body)
  if (nullCheck) {
    const name = column(nullCheck[1])
    if (!name) return null
    return { words: `${humanizeColumn(name)} is ${nullCheck[2] === 'is_null' ? 'missing' : 'present'}`, subject: name }
  }
  for (const [operator, words] of COMPARISONS) {
    const at = body.indexOf(` ${operator} `)
    if (at < 0) continue
    const left = operandWords(body.slice(0, at))
    const right = operandWords(body.slice(at + operator.length + 2))
    if (!left || !right) return null
    return { words: `${left} ${words} ${right}`, subject: column(body.slice(0, at)) }
  }
  return null
}

/** Whether a reason string contains code/expression syntax rather than prose. */
export function looksLikeCode(text: string): boolean {
  const trimmed = text.trim()
  return (
    /\bpl\./.test(trimmed)
    || /\btables\s*\[/.test(trimmed)
    || /\.\w+\(/.test(trimmed)
    || /\s(?:==|!=|>=|<=|&|\|)\s/.test(trimmed)
    || /\s[<>]\s/.test(trimmed)
    || trimmed.startsWith('(')
  )
}

/** Humanize `ALL_CAPS_SNAKE` and `lower_snake` identifiers inside a sentence. */
function humanizeIdentifiers(text: string): string {
  return text
    .replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g, name => humanizeColumn(name))
    .replace(/\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/g, name => humanizeColumn(name))
}

/**
 * The condition in plain words, or null where its shape is an unparsed code
 * expression. Plain-language labels and run-authored sentences with column
 * names (`GRN_DATE is later than SUPERVISOR_APPROVAL_DATE`, `Identify
 * requisitions without matching purchase orders`) pass through humanized so
 * prose is never shown in monospace code font.
 */
export function plainCondition(label: string): string | null {
  const trimmed = label.trim()
  if (!trimmed) return null
  const already = /^([A-Za-z][A-Za-z0-9_]*) is (missing|present)$/.exec(trimmed)
  if (already) return capitalise(`${humanizeColumn(already[1])} is ${already[2]}`)

  if (!looksLikeCode(trimmed)) {
    return capitalise(humanizeIdentifiers(trimmed))
  }

  const body = unwrap(trimmed)
  const alternatives = splitTop(body, '|')
  const sentences: string[] = []
  for (const alternative of alternatives) {
    const parts = splitTop(unwrap(alternative), '&')
    const clauses = parts.map(clause)
    if (clauses.some(item => item === null)) return null
    const read = clauses as Array<{ words: string; subject: string | null }>
    // "X is present and X is above Y" says the same as "X is above Y".
    const kept = read.filter(item => !(
      item.words.endsWith(' is present')
      && read.some(other => other !== item && item.subject && other.words.includes(humanizeColumn(item.subject)))
    ))
    sentences.push(kept.map(item => item.words).join(' and '))
  }
  return sentences.length ? capitalise(sentences.join(', or ')) : null
}

/** The first sentence of a check's instruction, for the one-line description. */
export function firstSentence(text: string): string {
  const trimmed = text.trim()
  const match = /^(.+?[.!?])(\s|$)/s.exec(trimmed)
  return (match ? match[1] : trimmed).trim()
}
