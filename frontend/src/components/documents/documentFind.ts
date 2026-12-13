import type { DocumentPage } from '../../types'

export interface PageMatch {
  page: number
  start: number
  end: number
}

/** Retain offsets in the original extraction. A line break in a PDF can
 * separate words that the reader typed with a space. */
export function findPassages(pages: DocumentPage[], query: string): PageMatch[] {
  const term = query.trim()
  if (!term) return []
  const pattern = term.split(/\s+/).map(word => word.replace(/[.*+?^$()|[\]{}\\]/g, '\\$&')).join('\\s+')
  const re = new RegExp(pattern, 'giu')
  const matches: PageMatch[] = []
  for (const page of pages) {
    for (const hit of (page.text || '').matchAll(re)) {
      matches.push({ page: page.page, start: hit.index, end: hit.index + hit[0].length })
    }
  }
  return matches
}
