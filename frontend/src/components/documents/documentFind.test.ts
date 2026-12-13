import { describe, expect, it } from 'vitest'

import type { DocumentPage } from '../../types'
import { findPassages } from './documentFind'

describe('find in extracted text', () => {
  const pages = [
    { page: 2, text: 'A [ref] $4.50\nA [REF]   $4.50' },
    { page: 3, text: '' },
    { page: 4, text: 'Approval for [ref]\n$4.50' },
  ] as DocumentPage[]

  it('maps literal, case-insensitive matches back to the original text and page numbers', () => {
    const found = findPassages(pages, ' [ref] $4.50 ')
    expect(found.map(hit => hit.page)).toEqual([2, 2, 4])
    expect(found.map(hit => pages.find(p => p.page === hit.page)!.text.slice(hit.start, hit.end)))
      .toEqual(['[ref] $4.50', '[REF]   $4.50', '[ref]\n$4.50'])
  })

  it('ignores blank input and does not interpret expressions or cross pages', () => {
    expect(findPassages(pages, '   ')).toEqual([])
    expect(findPassages(pages, '.*')).toEqual([])
    expect(findPassages(pages, '4.50 Approval')).toEqual([])
  })
})
