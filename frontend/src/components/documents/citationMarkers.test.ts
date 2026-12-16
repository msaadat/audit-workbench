import { describe, expect, it } from 'vitest'

import type { DocumentAnalysisCitation } from '../../types'
import { chipCitationsInMarkdown, citeIdsFromHref, citedIds, splitCitations } from './citationMarkers'

const cite = (id: string, page: number): DocumentAnalysisCitation => ({ id, page, source_sha1: 'x', excerpt: `e ${id}` })
const citations = [cite('ac01-c1', 1), cite('ac01-c2', 1), cite('ac01-c3', 2), cite('ac02-c7', 5)]

describe('chipCitationsInMarkdown', () => {
  it('turns a run into one chip per page, in order of first mention', () => {
    const out = chipCitationsInMarkdown('Stated. [ac01-c1] [ac01-c3] [ac01-c2] Next.', citations)
    expect(out).toBe('Stated. [p.1](#cite-ac01-c1,ac01-c2) [p.2](#cite-ac01-c3) Next.')
  })

  it('links a planning implication to its visual source', () => {
    expect(chipCitationsInMarkdown('Chart [v002-c1]', [cite('v002-c1', 2)]))
      .toBe('Chart [p.2](#cite-v002-c1)')
  })

  it('leaves a marker the analysis does not hold as written', () => {
    expect(chipCitationsInMarkdown('Said. [ac09-c9]', citations)).toBe('Said. [ac09-c9]')
  })

  it('resolves the neighbours of an unresolved marker and keeps that marker as written', () => {
    const out = chipCitationsInMarkdown('Said. [ac01-c1] [ac09-c9]', citations)
    expect(out).toBe('Said. [p.1](#cite-ac01-c1) [ac09-c9]')
  })

  it('is a no-op without citations or markers', () => {
    expect(chipCitationsInMarkdown('Plain text.', citations)).toBe('Plain text.')
    expect(chipCitationsInMarkdown('A [ac01-c1]', [])).toBe('A [ac01-c1]')
  })
})

describe('splitCitations', () => {
  it('removes resolved markers and returns their chips', () => {
    const { text, chips } = splitCitations('Policy timing is unclear [ac01-c3] [ac02-c7].', citations)
    expect(text).toBe('Policy timing is unclear.')
    expect(chips).toEqual([{ page: 2, ids: ['ac01-c3'] }, { page: 5, ids: ['ac02-c7'] }])
  })

  it('keeps a marker that resolves to nothing', () => {
    expect(splitCitations('Odd [ac09-c9]', citations)).toEqual({ text: 'Odd [ac09-c9]', chips: [] })
  })
})

describe('citeIdsFromHref / citedIds', () => {
  it('reads the ids a chip link names', () => {
    expect(citeIdsFromHref('#cite-ac01-c1,ac01-c2')).toEqual(['ac01-c1', 'ac01-c2'])
    expect(citeIdsFromHref('https://example.com')).toBeNull()
    expect(citeIdsFromHref(null)).toBeNull()
  })

  it('collects every id the prose cites', () => {
    expect([...citedIds('A [ac01-c1] [ac01-c1]', 'B [ac02-c7]')].sort()).toEqual(['ac01-c1', 'ac02-c7'])
  })
})
