import { describe, expect, it } from 'vitest'

import {
  awaiting, childPath, filterFolder, findFile, folderActions, folderOf, folderPaths, isFreeFile,
  renamedPath, signOffFor, skillName, viewerFor,
} from './fileTree'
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
const sales: FileFolder = { id: 'files/Follow-ups/Sales', label: 'Sales', path: 'Follow-ups/Sales', editable: true, items: [], folders: [] }
const followUps: FileFolder = { id: 'files/Follow-ups', label: 'Follow-ups', path: 'Follow-ups', editable: true, items: [], folders: [sales] }
const working: FileFolder = { id: 'files/Working files', label: 'Working files', path: 'Working files', editable: false, items: [note], folders: [] }
const files: FileFolder = { id: 'files', label: 'Files', path: '', items: [], folders: [followUps, working] }

describe('the folder view', () => {
  it('opens a file on its page with the state that names it', () => {
    expect(viewerFor(pack)).toEqual({ destination: 'documents', state: { doc: 'D1' } })
    expect(viewerFor(node({ id: 'requirement_register.R1', kind: 'requirement_register', viewer: 'registers' })))
      .toEqual({ destination: 'registers', state: { register: 'R1' } })
    expect(viewerFor(node({ id: 'rcm.default', kind: 'rcm', viewer: 'rcm' }))).toEqual({ destination: 'rcm', state: { matrix: 'default' } })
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
  it('offers on each folder only what can be done to it', () => {
    expect(folderActions(inputs)).toEqual(['import'])
    expect(folderActions({ id: 'planning', label: 'Planning', items: [], folders: [] })).toEqual([])
    // Files itself holds folders, not files.
    expect(folderActions(files)).toEqual(['new-folder'])
    // A default folder is filed into, never renamed or removed.
    expect(folderActions(working)).toEqual(['new-file', 'upload', 'new-folder'])
    // A person's folder is removed only once nothing is filed in it, its own folders included.
    expect(folderActions(sales)).toEqual(['new-file', 'upload', 'new-folder', 'rename', 'remove'])
    expect(folderActions({ ...followUps, folders: [{ ...sales, items: [note] }] })).not.toContain('remove')
  })

  it('lists where a free file can be filed, and where it is', () => {
    const tree = { folders: [inputs, files], count: 2 }
    expect(folderPaths(tree)).toEqual(['Follow-ups', 'Follow-ups/Sales', 'Working files'])
    expect(folderOf(tree, 'F1')).toBe('Working files')
    expect(folderOf(tree, 'document.D1')).toBeNull()
    expect(isFreeFile(note)).toBe(true)
    expect(isFreeFile(pack)).toBe(false)
  })

  it('names a new or renamed folder beside its parent', () => {
    expect(childPath('', ' Queries ')).toBe('Queries')
    expect(childPath('Follow-ups', 'Sales')).toBe('Follow-ups/Sales')
    expect(renamedPath('Follow-ups/Sales', 'Purchases')).toBe('Follow-ups/Purchases')
    expect(renamedPath('Follow-ups', 'Queries')).toBe('Queries')
  })
})
