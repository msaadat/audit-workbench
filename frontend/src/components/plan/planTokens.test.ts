import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const styleCss = readFileSync(resolve(process.cwd(), 'src/style.css'), 'utf8')

// The plan workspace was first drawn with colours of its own: tokens style.css
// never defined, each followed by a light-theme fallback, so the dark theme
// rendered white panels. These read the source so it cannot drift back.

const files = Object.entries({
  ...import.meta.glob<string>(['./*.vue'], { query: '?raw', import: 'default', eager: true }),
  ...import.meta.glob<string>(['../../views/PlanWorkspaceView.vue'], { query: '?raw', import: 'default', eager: true }),
}).map(([path, text]) => ({ path, text }))

const defined = new Set([...styleCss.matchAll(/(--aw-[a-z0-9-]+)\s*:/g)].map(m => m[1]))

/** The template and style blocks: what is drawn. Script holds data, such as a methodology's own colours. */
function drawn(text: string): string {
  return text.replace(/<script[\s\S]*?<\/script>/g, '')
}

function lineOf(text: string, index: number): number {
  return text.slice(0, index).split('\n').length
}

describe('plan workspace colours', () => {
  it('reads the plan components', () => {
    expect(files.length).toBeGreaterThanOrEqual(8)
    expect(defined.size).toBeGreaterThan(40)
  })

  it('names only tokens style.css defines', () => {
    const offenders = files.flatMap(({ path, text }) =>
      [...text.matchAll(/var\((--aw-[a-z0-9-]+)/g)]
        .filter(m => !defined.has(m[1]))
        .map(m => `${path}:${lineOf(text, m.index!)} ${m[1]}`),
    )
    expect(offenders).toEqual([])
  })

  it('gives no token a literal fallback', () => {
    const offenders = files.flatMap(({ path, text }) =>
      [...text.matchAll(/var\(--aw-[a-z0-9-]+\s*,/g)].map(m => `${path}:${lineOf(text, m.index!)}`),
    )
    expect(offenders).toEqual([])
  })

  it('draws no literal colour', () => {
    const offenders = files.flatMap(({ path, text }) => {
      const body = drawn(text)
      return [...body.matchAll(/#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/g)].map(m => `${path} ${m[0]}`)
    })
    expect(offenders).toEqual([])
  })
})
