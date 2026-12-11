/**
 * A reply split at its embed fences: prose, and the results placed in it.
 *
 * The grammar is `app/chat_results.py`'s (itself the EDA memo's, keyed by a
 * chat artifact): a fence of `embed` holding `artifact: <id>` and an optional
 * `caption: ...`. A fence naming no artifact is dropped rather than printed.
 */

export type AnswerSegment =
  | { kind: 'text'; markdown: string }
  | { kind: 'embed'; artifactId: string; caption: string }

const EMBED_BLOCK = /^```embed[ \t]*\n([\s\S]*?)^```[ \t]*$/gm

export function answerSegments(content: string): AnswerSegment[] {
  const segments: AnswerSegment[] = []
  let last = 0
  const text = (value: string) => {
    if (value.trim()) segments.push({ kind: 'text', markdown: value.trim() })
  }
  for (const match of (content ?? '').matchAll(EMBED_BLOCK)) {
    text(content.slice(last, match.index))
    last = (match.index ?? 0) + match[0].length
    const fields: Record<string, string> = {}
    for (const line of match[1].split('\n')) {
      const field = /^([a-z_]+)\s*:\s*(.*)$/.exec(line.trim())
      if (field) fields[field[1]] = field[2].trim()
    }
    if (fields.artifact) segments.push({ kind: 'embed', artifactId: fields.artifact, caption: fields.caption ?? '' })
  }
  text((content ?? '').slice(last))
  return segments
}
