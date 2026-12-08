import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import { isDestination } from '../../composables/useWorkspaceNavigation'
import { HEADING_COPY, NO_FACTS, createOptions, newMenu } from './binderCreate'
import type { CreateFacts, CreatableHeading, CreateOption } from './binderCreate'

const HEADINGS = Object.keys(HEADING_COPY) as CreatableHeading[]
const FILLED: CreateFacts = {
  documents: 3, tables: 2, matrices: 1, registers: 1, tests: 4,
  skills: [{ id: 'skill.limits', title: 'approval-limits' }],
}

function every(facts: CreateFacts): CreateOption[] {
  return [...HEADINGS.flatMap(heading => createOptions(heading, facts)), ...newMenu(facts).flatMap(group => group.items)]
}

describe('binder additions', () => {
  it('offers every heading at least one way to add to it', () => {
    for (const heading of HEADINGS) {
      expect(createOptions(heading, NO_FACTS).length, heading).toBeGreaterThan(0)
      expect(createOptions(heading, FILLED).length, heading).toBeGreaterThan(0)
    }
  })

  it('asks the agent only for outcomes the backend declares', () => {
    // The capabilities the audit graph registers, read from their declarations:
    // a request naming one that was renamed would start a run that does nothing.
    const folder = resolve(process.cwd(), '../backend/app/agent/capabilities')
    const declared = new Set(readdirSync(folder)
      .filter(name => name.endsWith('.py'))
      .flatMap(name => [...readFileSync(resolve(folder, name), 'utf8').matchAll(/Capability\(\s*"([a-z_.]+)"/g)].map(match => match[1])))
    expect(declared.size).toBeGreaterThan(20)
    for (const option of [...every(NO_FACTS), ...every(FILLED)]) {
      if (option.action.kind !== 'agent') continue
      for (const outcome of option.action.outcomes) expect(declared.has(outcome), outcome).toBe(true)
    }
  })

  it('opens only destinations the app routes to', () => {
    for (const option of [...every(NO_FACTS), ...every(FILLED)]) {
      if (option.action.kind === 'navigate') expect(isDestination(option.action.link.destination), option.id).toBe(true)
    }
  })

  it('says why an addition waits on something the engagement lacks', () => {
    const empty = Object.fromEntries(HEADINGS.map(heading => [heading, createOptions(heading, NO_FACTS)]))
    expect(empty.analysis.find(option => option.id === 'run-analysis')?.disabled).toMatch(/tables/)
    expect(empty.registers.find(option => option.id === 'checklist')?.disabled).toMatch(/document/)
    expect(empty.testing.find(option => option.id === 'draft-tests')?.disabled).toMatch(/criteria/)
    for (const option of HEADINGS.flatMap(heading => createOptions(heading, FILLED))) expect(option.disabled, option.id).toBeUndefined()
  })

  it('starts a first matrix three ways and a further one in the matrix page\'s dialog', () => {
    expect(createOptions('rcm', NO_FACTS).map(option => option.id)).toEqual(['draft-rcm', 'import-rcm', 'write-rcm'])
    expect(createOptions('rcm', FILLED).map(option => option.action)).toEqual([
      { kind: 'navigate', link: { destination: 'rcm', state: { create: 'matrix' } } },
    ])
  })

  it('offers a skill to run from + New once there is one', () => {
    const labels = (facts: CreateFacts) => newMenu(facts).flatMap(group => group.items).map(option => option.label)
    expect(labels(NO_FACTS).some(label => label.startsWith('Run '))).toBe(false)
    expect(labels(FILLED)).toContain('Run approval-limits')
  })
})
