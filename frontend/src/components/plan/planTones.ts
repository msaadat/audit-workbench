// Colours for the plan's ratings and coverage, drawn from the app's semantic
// tokens so both themes hold. A methodology names its own ratings, ordered
// highest risk first. They are read at a glance in long columns, so each rung
// differs in hue *and* weight: the highest risk is a solid red fill, the next a
// lighter amber fill, and the lowest a yellow tint. Tints alone were all warm near-whites,
// and High, Medium and Low ran together. Green is kept for coverage: a low
// risk is still a risk, not an all-clear.

export interface Tone {
  bg: string
  ink: string
  border: string
}

// A solid fill takes the panel colour as its ink: white on the light sheet,
// near-black on the dark one, where the fills themselves are lighter.
const DANGER_SOLID: Tone = { bg: 'var(--aw-danger)', ink: 'var(--aw-panel)', border: 'var(--aw-danger)' }
// Medium is amber thinned toward the panel: full strength it sat too close to
// High's red, and a plain tint too close to Low's yellow.
const WARN_SOLID: Tone = {
  bg: 'color-mix(in srgb, var(--aw-warn) 45%, var(--aw-panel))',
  ink: 'var(--aw-warn-ink)',
  border: 'var(--aw-warn)',
}
const LOW: Tone = { bg: 'var(--aw-low-soft)', ink: 'var(--aw-low-ink)', border: 'var(--aw-low)' }
const OK: Tone = { bg: 'var(--aw-ok-soft)', ink: 'var(--aw-ok)', border: 'var(--aw-ok)' }
export const NEUTRAL_TONE: Tone = { bg: 'var(--aw-raised)', ink: 'var(--aw-ink-soft)', border: 'var(--aw-border)' }

/** The tones a scale of ``count`` ratings uses, highest risk first. */
function scale(count: number): Tone[] {
  if (count <= 1) return [DANGER_SOLID]
  if (count === 2) return [DANGER_SOLID, LOW]
  if (count === 3) return [DANGER_SOLID, WARN_SOLID, LOW]
  // A fourth rung (a "very low") recedes to neutral rather than turning green.
  return [DANGER_SOLID, WARN_SOLID, LOW, NEUTRAL_TONE]
}

/** Tone per rating id, for ratings listed highest risk first. */
export function ratingTones(ratings: Array<{ id: string }>): Record<string, Tone> {
  const tones = scale(ratings.length)
  const map: Record<string, Tone> = {}
  ratings.forEach((rating, idx) => {
    map[rating.id] = idx < tones.length ? tones[idx] : NEUTRAL_TONE
  })
  return map
}

export function toneStyle(tone: Tone | null | undefined) {
  const t = tone ?? NEUTRAL_TONE
  return { backgroundColor: t.bg, color: t.ink, borderColor: t.border }
}

/** Coverage: planned this year, covered last year, a later year. */
export const COVERAGE_TONES: Record<string, Tone> = {
  planned: { bg: 'var(--aw-info-soft)', ink: 'var(--aw-info)', border: 'var(--aw-info-line)' },
  covered_last_year: OK,
  subsequent: NEUTRAL_TONE,
}
