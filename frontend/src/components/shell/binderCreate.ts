/**
 * What can be added under each heading of the binder (docs/ui-redesign.md §3),
 * and how. One table, read by the three places that offer an addition: the
 * rail's inline `+`, the page an empty heading opens, and the header's
 * `+ New` menu — so the same choice reaches the same flow from all three.
 *
 * An option names an action, not a component. The shell carries each kind out
 * (`useBinderCreate`): the agent kinds send the request the engagement record
 * already sends for that work product, so a draft started here is the same
 * run, budgeted and visible the same way; the dialogs are the pages' own
 * (`ChecklistDialog`, `AssessDialog`) or the small forms the pages already
 * post; and "start by hand" opens the page where the thing is written.
 *
 * Pure, so the choices are tested as data.
 */
import { filesIn } from '../files/fileTree'
import type { FileTree } from '../files/fileTree'
import { RAIL_HEADING } from './binderRail'
import type { RailHeading, RailLink } from './binderRail'

/** The headings that hold workpapers or sources someone can add to. */
export type CreatableHeading = Exclude<RailHeading, 'skills'>

export type CreateDialog = 'register' | 'checklist' | 'assessment' | 'markdown' | 'folder'
export type CreateUpload = 'rcm-workbook' | 'register-workbook' | 'free-file'

export type CreateAction =
  /** Ask the agent for an outcome, the way the record's row does. */
  | { kind: 'agent'; prompt: string; outcomes: string[] }
  /** The shell's import: the file picker, then staging and classification. */
  | { kind: 'import' }
  /** The page where it is made, with the state that opens its own form. */
  | { kind: 'navigate'; link: RailLink }
  | { kind: 'dialog'; dialog: CreateDialog }
  | { kind: 'upload'; upload: CreateUpload }

export interface CreateOption {
  id: string
  label: string
  icon: string
  action: CreateAction
  /** Why it cannot be done yet; absent when it can. */
  disabled?: string
}

/** What the engagement holds, as far as the choices depend on it. */
export interface CreateFacts {
  documents: number
  tables: number
  /** Matrices holding rows. */
  matrices: number
  registers: number
  /** Data and document tests together. */
  tests: number
  skills: Array<{ id: string; title: string }>
}

export const NO_FACTS: CreateFacts = { documents: 0, tables: 0, matrices: 0, registers: 0, tests: 0, skills: [] }

/** The facts, read from the same tree the rail is drawn from. */
export function createFacts(tree: FileTree | null): CreateFacts {
  const nodes = (tree?.folders ?? []).flatMap(filesIn)
  const count = (heading: RailHeading) => nodes.filter(node => RAIL_HEADING[node.kind] === heading).length
  const members = (kind: string) => nodes
    .filter(node => node.kind === kind)
    .reduce((sum, node) => sum + (node.member_count || 0), 0)
  return {
    documents: count('documents'),
    tables: count('data'),
    matrices: count('rcm'),
    registers: count('registers'),
    tests: members('datatest') + members('doctest'),
    skills: nodes.filter(node => node.kind === 'skill').map(node => ({ id: node.id, title: node.title })),
  }
}

/** What each heading is, said once where it holds nothing yet. */
export const HEADING_COPY: Record<CreatableHeading, { label: string; description: string }> = {
  files: {
    label: 'Files',
    description: 'Source documents from the auditee and working files your team writes, in one place.',
  },
  documents: {
    label: 'Documents',
    description: 'What the auditee gave you to read: policies, procedures, contracts and evidence packs. Imported documents are read, classified and searched here.',
  },
  data: {
    label: 'Data',
    description: 'The auditee\'s tables: exports, listings and ledgers, profiled and queried on this machine.',
  },
  planning: {
    label: 'Planning memorandum',
    description: 'The engagement\'s objective, scope, key risks and planned response, drafted from the documents and the data analysis.',
  },
  analysis: {
    label: 'Data analysis',
    description: 'Memos written from the analyses run over the auditee\'s tables: what the data holds, what it shows, and what it cannot answer.',
  },
  rcm: {
    label: 'Risk & control matrix',
    description: 'The risks the engagement addresses and the controls meant to meet them, written against the process cycle the memorandum describes.',
  },
  registers: {
    label: 'Requirement registers',
    description: 'Requirements and the columns answering them: a checklist filled in by hand, or a regulation assessed against the auditee\'s own policies.',
  },
  testing: {
    label: 'Testing',
    description: 'The data and document tests that check each criterion, written against a matrix row or a register requirement.',
  },
  findings: {
    label: 'Findings',
    description: 'Exceptions written up for reporting, each tied to the criterion, test and evidence it rests on.',
  },
  report: {
    label: 'Draft report',
    description: 'The draft audit report, assembled from the confirmed findings.',
  },
  other: {
    label: 'Working files',
    description: 'Organize notes, uploads and results in folders for your team.',
  },
}

export function isCreatableHeading(value: string): value is CreatableHeading {
  return value in HEADING_COPY
}

const IMPORT: CreateOption = { id: 'import', label: 'Import files', icon: 'aw-icon aw-icon-upload', action: { kind: 'import' } }

function agent(id: string, label: string, prompt: string, outcome: string, disabled?: string): CreateOption {
  return { id, label, icon: 'aw-icon aw-icon-sparkles', action: { kind: 'agent', prompt, outcomes: [outcome] }, disabled }
}

/** One option per way to add to the heading, the usual one first. */
export function createOptions(heading: CreatableHeading, facts: CreateFacts): CreateOption[] {
  const noDocuments = facts.documents ? undefined : 'Import the document first.'
  const noCriteria = facts.matrices || facts.registers
    ? undefined
    : 'Written against criteria: add a matrix or a register first.'
  switch (heading) {
    case 'files':
      return [
        { ...IMPORT, label: 'Import source documents' },
        { id: 'new-markdown', label: 'New working note', icon: 'aw-icon aw-icon-file-text', action: { kind: 'dialog', dialog: 'markdown' } },
        { id: 'upload-file', label: 'Upload working file', icon: 'aw-icon aw-icon-upload', action: { kind: 'upload', upload: 'free-file' } },
        { id: 'new-folder', label: 'New folder', icon: 'aw-icon aw-icon-folder-plus', action: { kind: 'dialog', dialog: 'folder' } },
      ]
    case 'documents':
    case 'data':
      return [IMPORT]
    case 'planning':
      return [
        agent('draft-apm', 'Draft with the agent', 'Draft the APM.', 'planning.apm_ready'),
        { id: 'write-apm', label: 'Write it by hand', icon: 'aw-icon aw-icon-pencil', action: { kind: 'navigate', link: { destination: 'apm', state: { create: '1' } } } },
      ]
    case 'analysis':
      return [
        agent('run-analysis', 'Run data analysis', 'Analyse the imported tables.', 'analysis.summarized',
          facts.tables ? undefined : 'Import the auditee\'s tables first.'),
        ...(facts.tables ? [] : [{ ...IMPORT, label: 'Import tables' }]),
      ]
    case 'rcm':
      // The engagement's first matrix needs no record of its own; another is
      // made in the matrix page's own dialog, which offers the same three ways.
      return facts.matrices
        ? [{ id: 'new-matrix', label: 'New matrix', icon: 'aw-icon aw-icon-table-properties', action: { kind: 'navigate', link: { destination: 'rcm', state: { create: 'matrix' } } } }]
        : [
            agent('draft-rcm', 'Draft with the agent', 'Generate the RCM.', 'planning.rcm_ready'),
            { id: 'import-rcm', label: 'Import a workbook', icon: 'aw-icon aw-icon-file-spreadsheet', action: { kind: 'upload', upload: 'rcm-workbook' } },
            { id: 'write-rcm', label: 'Start by hand', icon: 'aw-icon aw-icon-pencil', action: { kind: 'navigate', link: { destination: 'rcm' } } },
          ]
    case 'registers':
      return [
        { id: 'new-register', label: 'New checklist', icon: 'aw-icon aw-icon-list-checks', action: { kind: 'dialog', dialog: 'register' } },
        { id: 'checklist', label: 'Checklist from a document', icon: 'aw-icon aw-icon-file-check', action: { kind: 'dialog', dialog: 'checklist' }, disabled: noDocuments },
        { id: 'assessment', label: 'Gap assessment from a regulation', icon: 'aw-icon aw-icon-sparkles', action: { kind: 'dialog', dialog: 'assessment' }, disabled: noDocuments },
        { id: 'import-register', label: 'Import a workbook', icon: 'aw-icon aw-icon-file-spreadsheet', action: { kind: 'upload', upload: 'register-workbook' } },
      ]
    case 'testing':
      return [
        agent('draft-tests', 'Draft tests with the agent', 'Draft the tests the RCM rows still need.', 'tests.specified', noCriteria),
        { id: 'new-data-test', label: 'New data test', icon: 'aw-icon aw-icon-shield', action: { kind: 'navigate', link: { destination: 'data-tests', state: { create: '1' } } } },
        { id: 'new-doc-test', label: 'New document test', icon: 'aw-icon aw-icon-badge-check', action: { kind: 'navigate', link: { destination: 'doc-tests', state: { create: '1' } } } },
      ]
    case 'findings':
      return [agent('draft-findings', 'Draft findings with the agent', 'Draft findings.', 'findings.drafted', noCriteria)]
    case 'report':
      return [agent('draft-report', 'Draft the report', 'Generate the report.', 'report.working_draft')]
    case 'other':
      return [
        { id: 'new-markdown', label: 'New working note', icon: 'aw-icon aw-icon-file-text', action: { kind: 'dialog', dialog: 'markdown' } },
        { id: 'upload-file', label: 'Upload working file', icon: 'aw-icon aw-icon-upload', action: { kind: 'upload', upload: 'free-file' } },
        { id: 'new-folder', label: 'New folder', icon: 'aw-icon aw-icon-folder-plus', action: { kind: 'dialog', dialog: 'folder' } },
      ]
  }
}

export interface NewMenuGroup {
  label: string
  items: CreateOption[]
}

/**
 * The header's `+ New`: the additions an engagement makes more than once,
 * offered from any page. Drafting a workpaper is on its heading, not here —
 * it is something done once, where the workpaper is.
 */
export function newMenu(facts: CreateFacts): NewMenuGroup[] {
  const pick = (heading: CreatableHeading, ids: string[]) =>
    createOptions(heading, facts).filter(option => ids.includes(option.id))
  // A first matrix is started from its heading's page, which offers drafting,
  // importing and writing it; a further one from the matrix page's dialog.
  const matrix: CreateOption = facts.matrices
    ? pick('rcm', ['new-matrix'])[0]
    : { id: 'new-matrix', label: 'New matrix', icon: 'aw-icon aw-icon-table-properties', action: { kind: 'navigate', link: { destination: 'start', state: { heading: 'rcm' } } } }
  return [
    { label: '', items: [IMPORT] },
    { label: 'Criteria', items: [...pick('registers', ['new-register', 'checklist', 'assessment']), matrix] },
    { label: 'Testing', items: pick('testing', ['new-data-test', 'new-doc-test']) },
    {
      label: 'Files',
      items: [
        ...pick('other', ['new-markdown', 'upload-file', 'new-folder']),
        ...facts.skills.map(skill => ({
          id: `skill:${skill.id}`,
          label: `Run ${skill.title}`,
          icon: 'aw-icon aw-icon-wand-sparkles',
          action: { kind: 'navigate', link: { destination: 'skills', state: { skill: skill.id.replace(/^skill\./, '') } } } as CreateAction,
        })),
      ],
    },
  ]
}
