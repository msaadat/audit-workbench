/**
 * Whether a matrix row states its risk has no control — the backend's
 * `control_gaps.no_control`, read the same way: the control's own text, case
 * and punctuation dropped, matched exactly against the few forms a matrix
 * uses for none. The drafter writes "No control identified"; an imported
 * workbook may say "None". A blank control is not one: blank is unrecorded,
 * and the backend raises no gap from it.
 */
const NONE_STATED = new Set([
  'no control identified',
  'no controls identified',
  'no control',
  'no controls',
  'no control in place',
  'no control exists',
  'none identified',
  'none',
  'nil',
])

export const NO_CONTROL_TEXT = 'No control identified'

export function statesNoControl(control: unknown): boolean {
  const text = String(control ?? '')
    .replace(/[^\p{L}\p{N}_\s]/gu, ' ')
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .join(' ')
  return NONE_STATED.has(text)
}
