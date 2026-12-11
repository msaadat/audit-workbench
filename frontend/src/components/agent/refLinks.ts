/**
 * Refs in the agent's prose, made into links to the page that shows them.
 *
 * The agent names what it wrote and read the way the tools name them — a
 * typed ref (`file:FILE-AA2D179DFF`, `rcm:RCM-015E88`), a bare id
 * (`FILE-AA2D179DFF`, `F-0696E9`) or a document's file name — and the reply
 * printed them as inert text, so finding the file it had just written meant
 * opening the Files page and searching. This finds them in the rendered HTML,
 * outside code blocks and existing links, and wraps each in a link whose
 * route comes from `useWorkspaceNavigation`, which owns where things live.
 */

import type { WorkspaceDestination } from '../../composables/useWorkspaceNavigation'

export interface RefTarget {
  destination: WorkspaceDestination
  state: Record<string, string>
}

export interface LinkableDocument { id: string; source?: string | null; title?: string | null }

const TYPED = String.raw`\b(?:file|requirement_register|requirement|rcm|finding|datatest|doctest|document|analysis|analysis_summary|table|observation|planning|report):[A-Za-z0-9_.\-/]*[A-Za-z0-9_]`
const BARE = String.raw`\b(?:FILE|REG|DAT|OBS)-[0-9A-F]{6,}\b|\bRCM-[0-9A-F]{6}\b|\bF-[0-9A-F]{6}\b|\bDT-[0-9A-F]{8}\b|\bA-[0-9A-F]{8}\b`

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function escapeHtml(value: string): string {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

/** The names a document goes by in prose: the file as it arrived, and its slug. */
function documentNames(documents: LinkableDocument[]): Map<string, string> {
  const names = new Map<string, string>()
  for (const doc of documents) {
    for (const name of [doc.source, doc.title]) {
      const value = String(name ?? '').trim()
      // A short title ("Policy") would link every use of the word.
      if (value.length >= 8 && /[._]/.test(value)) names.set(escapeHtml(value), doc.id)
    }
  }
  return names
}

/** Where a ref opens, or `null` for one this build has no page for. */
export function refTarget(token: string, documents: LinkableDocument[] = []): RefTarget | null {
  const byName = documentNames(documents).get(token)
  if (byName) return { destination: 'documents', state: { doc: byName } }
  const typed = /^([a-z_]+):(.+)$/.exec(token)
  const kind = typed ? typed[1] : ''
  const id = typed ? typed[2] : token
  if (kind === 'file' || id.startsWith('FILE-')) return { destination: 'files', state: { file: id } }
  if (kind === 'requirement') return { destination: 'registers', state: { register: id.split('/')[0] } }
  if (kind === 'requirement_register' || id.startsWith('REG-')) {
    return { destination: 'registers', state: { register: id } }
  }
  if (kind === 'rcm' || id.startsWith('RCM-')) return { destination: 'rcm-row', state: { rcm: id } }
  if (kind === 'observation' || id.startsWith('OBS-')) return { destination: 'rcm', state: { observation: id } }
  if (kind === 'finding' || /^F-[0-9A-F]{6}$/.test(id)) return { destination: 'findings', state: { finding: id } }
  if (kind === 'datatest' || id.startsWith('DAT-')) return { destination: 'data-tests', state: { test: id } }
  if (kind === 'doctest' || /^DT-[0-9A-F]{8}$/.test(id)) return { destination: 'doc-tests', state: { test: id } }
  if (kind === 'document') return { destination: 'documents', state: { doc: id } }
  if (kind === 'analysis_summary') return { destination: 'analysis', state: { memo: id } }
  if (kind === 'analysis' || /^A-[0-9A-F]{8}$/.test(id)) return { destination: 'analysis', state: { analysis: id } }
  if (kind === 'table') return { destination: 'data', state: {} }
  if (kind === 'planning' && id === 'apm') return { destination: 'apm', state: {} }
  if (kind === 'report') return { destination: 'report', state: {} }
  return null
}

/**
 * Wrap every ref in `html` that `hrefFor` can place in a link.
 *
 * Text inside `<pre>` (code a reader may copy) and inside an existing `<a>`
 * is left alone; inline `<code>` is not, since that is how the agent marks an
 * id. Works on the HTML string so it is pure and testable without a DOM.
 */
export function linkRefsInHtml(
  html: string,
  hrefFor: (token: string) => string | null,
  documents: LinkableDocument[] = [],
): string {
  const names = [...documentNames(documents).keys()].sort((a, b) => b.length - a.length)
  const pattern = new RegExp(
    [...names.map(escapeRegex), TYPED, BARE].join('|'),
    'g',
  )
  let preDepth = 0
  let anchorDepth = 0
  return html.split(/(<[^>]+>)/g).map(part => {
    if (part.startsWith('<')) {
      const tag = /^<\/?\s*([a-zA-Z0-9]+)/.exec(part)?.[1]?.toLowerCase()
      const closing = part.startsWith('</')
      if (tag === 'pre') preDepth += closing ? -1 : 1
      if (tag === 'a') anchorDepth += closing ? -1 : 1
      return part
    }
    if (preDepth > 0 || anchorDepth > 0 || !part) return part
    return part.replace(pattern, token => {
      const href = hrefFor(token)
      if (!href) return token
      return `<a class="ref-link" href="${escapeHtml(href)}" data-ref="${escapeHtml(token)}">${token}</a>`
    })
  }).join('')
}
