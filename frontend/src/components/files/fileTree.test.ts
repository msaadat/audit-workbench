import { describe, expect, it } from 'vitest'

import { awaiting, filterFolder, findFile, signOffFor, skillName, viewerFor } from './fileTree'
import type { FileFolder, FileNode } from './fileTree'

function node(over: Partial<FileNode>): FileNode {
  return {
    id: 'x', ref: 'file:x', kind: 'file', title: 'X', mode: 'projected', grain: 'item',
    viewer: null, member_count: 0, updated: null, sign_off: 'not_applicable', ...over,
  }
}

const voucher = node({ id: 'document.D2', kind: 'document', title: 'Voucher 1', viewer: 'documents', sign_off: 'open' })
const pack = node({ id: 'document.D1', kind: 'document', title: 'Vouchers', viewer: 'documents', sign_off: 'signed', children: [voucher] })
const note = node({ id: 'F1', ref: 'file:F1', title: 'Request list', mode: 'native', sign_off: 'changed_since', content_type: 'markdown' })
const inputs: FileFolder = { id: 'inputs', label: 'Inputs', items: [pack], folders: [] }
const files: FileFolder = {
  id: 'files', label: 'Files', items: [],
  folders: [{ id: 'files/working', label: 'Working files', items: [note], folders: [] }],
}

describe('the folder view', () => {
  it('opens a file on its page with the state that names it', () => {
    expect(viewerFor(pack)).toEqual({ destination: 'documents', state: { doc: 'D1' } })
    expect(viewerFor(node({ id: 'requirement_register.R1', kind: 'requirement_register', viewer: 'registers' })))
      .toEqual({ destination: 'registers', state: { register: 'R1' } })
    expect(viewerFor(node({ id: 'rcm.default', kind: 'rcm', viewer: 'rcm' }))).toEqual({ destination: 'rcm', state: {} })
  })

  it('shows a file no page shows, or a viewer this build does not know, in place', () => {
    expect(viewerFor(note)).toBeNull()
    expect(viewerFor(node({ viewer: 'somewhere-new' }))).toBeNull()
  })

  it('finds a file inside a pack and a subfolder', () => {
    const tree = { folders: [inputs, files], count: 3 }
    expect(findFile(tree, 'document.D2')?.title).toBe('Voucher 1')
    expect(findFile(tree, 'F1')?.title).toBe('Request list')
    expect(findFile(tree, 'missing')).toBeNull()
  })

  it('counts what awaits a person, the vouchers in a pack included', () => {
    expect(awaiting(inputs)).toBe(1)
    expect(awaiting(files)).toBe(1)
  })

  it('keeps a pack when one of its vouchers matches the search', () => {
    const found = filterFolder(inputs, 'voucher 1')
    expect(found.items.map(item => item.id)).toEqual(['document.D1'])
    expect(found.items[0].children?.map(item => item.id)).toEqual(['document.D2'])
    expect(filterFolder(inputs, 'nothing').items).toEqual([])
  })

  it('reads a skill as accepted, or as a draft awaiting acceptance', () => {
    const draft = node({ id: 'skill.customer-count', kind: 'skill', sign_off: 'open' })
    expect(skillName(draft)).toBe('customer-count')
    expect(skillName(note)).toBeNull()
    expect(signOffFor(draft)).toEqual({ state: 'not_started', label: 'Draft, awaits acceptance' })
    expect(signOffFor({ ...draft, sign_off: 'signed' })?.label).toBe('Accepted')
    // Every other kind keeps the sign-off words.
    expect(signOffFor(note)?.label).toBe('Changed since sign-off')
  })
})
