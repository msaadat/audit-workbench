import type { DocumentAnalysisCitation } from '../../types'

/**
 * A reading cites its sources inline as `[ac01-c1] [ac01-c2]` — the id of a
 * citation the analysis froze. Left as text that is noise the reader cannot
 * follow; this turns each run into one chip per page it touches, so a
 * statement reads "… not stated. p.1" and the chip opens that page.
 */

const MARKER = /\[((?:ac|v)\d+-c\d+)\]/g
/** One or more markers, with the spaces between them. */
const RUN = /(?:\[(?:ac|v)\d+-c\d+\][ \t]*)+/g

export const CITE_HREF_PREFIX = '#cite-'

export interface CitationChip {
  page: number
  /** Every cited id on that page, in the order the prose cited them. */
  ids: string[]
}

function byId(citations: readonly DocumentAnalysisCitation[]): Map<string, DocumentAnalysisCitation> {
  return new Map(citations.map(citation => [citation.id, citation]))
}

/** The chips a run of ids stands for: distinct pages, in order of first mention. */
function chipsFor(ids: readonly string[], lookup: Map<string, DocumentAnalysisCitation>): CitationChip[] {
  const pages = new Map<number, string[]>()
  for (const id of ids) {
    const citation = lookup.get(id)
    if (!citation) continue
    const held = pages.get(citation.page)
    if (held) { if (!held.includes(id)) held.push(id) } else pages.set(citation.page, [id])
  }
  return [...pages].map(([page, held]) => ({ page, ids: held }))
}

/**
 * Markdown with each citation run replaced by `[p.N](#cite-<ids>)` links. A
 * marker the analysis does not hold is left as written: dropping it would
 * hide that the prose cites something that no longer resolves.
 */
export function chipCitationsInMarkdown(markdown: string, citations: readonly DocumentAnalysisCitation[]): string {
  if (!markdown || !citations.length) return markdown
  const lookup = byId(citations)
  return markdown.replace(RUN, run => {
    const ids = [...run.matchAll(MARKER)].map(match => match[1])
    const chips = chipsFor(ids, lookup)
    if (!chips.length) return run
    const unresolved = ids.filter(id => !lookup.has(id)).map(id => `[${id}]`)
    const trailing = /[ \t]+$/.test(run) ? ' ' : ''
    return [
      ...chips.map(chip => `[p.${chip.page}](${CITE_HREF_PREFIX}${chip.ids.join(',')})`),
      ...unresolved,
    ].join(' ') + trailing
  })
}

/** Plain text with its markers removed, and the chips they stood for. */
export function splitCitations(
  text: string,
  citations: readonly DocumentAnalysisCitation[],
): { text: string; chips: CitationChip[] } {
  const lookup = byId(citations)
  const ids = [...text.matchAll(MARKER)].map(match => match[1])
  const chips = chipsFor(ids, lookup)
  const resolved = new Set(chips.flatMap(chip => chip.ids))
  const stripped = text
    .replace(MARKER, (marker, id: string) => (resolved.has(id) ? '' : marker))
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\s+([.,;:])/g, '$1')
    .trim()
  return { text: stripped, chips }
}

/** The citation ids a link produced by `chipCitationsInMarkdown` names, or null. */
export function citeIdsFromHref(href: string | null | undefined): string[] | null {
  if (!href || !href.startsWith(CITE_HREF_PREFIX)) return null
  const ids = href.slice(CITE_HREF_PREFIX.length).split(',').filter(Boolean)
  return ids.length ? ids : null
}

/** Every citation id the given prose cites. */
export function citedIds(...texts: readonly string[]): Set<string> {
  const found = new Set<string>()
  for (const text of texts) for (const match of (text || '').matchAll(MARKER)) found.add(match[1])
  return found
}
