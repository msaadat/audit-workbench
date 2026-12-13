import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { WorkspaceOverviewProgress, WorkspaceProgress as Progress } from '../types'
import WorkspaceProgress from './WorkspaceProgress.vue'

function strip(props: { tables: number; progress?: Progress | null; overview?: WorkspaceOverviewProgress | null }) {
  const wrapper = mount(WorkspaceProgress, { props })
  return wrapper.findAll('.segment').map(segment => ({
    label: segment.text(),
    state: segment.attributes('data-state'),
    title: segment.attributes('title'),
  }))
}

const working: Progress = {
  planning: 'complete',
  fieldwork: 'attention',
  report: 'in_progress',
}

describe('WorkspaceProgress', () => {
  it('draws the four stages in the order the engagement runs them', () => {
    expect(strip({ tables: 18, progress: working }).map(item => item.label)).toEqual([
      'Data', 'Planning', 'Fieldwork', 'Report',
    ])
  })

  it('takes each phase state from the backend without recomputing it', () => {
    expect(strip({ tables: 18, progress: working }).map(item => item.state)).toEqual([
      'complete', 'complete', 'attention', 'in_progress',
    ])
  })

  it('answers the data stage from the table count the listing already carries', () => {
    const [data] = strip({ tables: 0, progress: working })

    expect(data.state).toBe('not_started')
    expect(data.title).toBe('Data: nothing imported yet')
  })

  it('names the state in words, since colour alone is not an answer', () => {
    expect(strip({ tables: 18, progress: working }).map(item => item.title)).toEqual([
      'Data: 18 tables imported',
      'Planning: Complete',
      'Fieldwork: Needs attention',
      'Report: In progress',
    ])
  })

  it('reads a workspace it has no status for as unavailable, not as unstarted', () => {
    const segments = strip({ tables: 18, progress: null })

    expect(segments.map(item => item.state)).toEqual([
      'complete', 'unknown', 'unknown', 'unknown',
    ])
    expect(segments[1].title).toBe('Planning: Unavailable')
  })

  it('prefers the file-driven overview derivation when supplied', () => {
    const overview: WorkspaceOverviewProgress = {
      segments: [
        { id: 'sources', label: 'Sources', state: 'complete' },
        { id: 'work', label: 'Criteria', state: 'in_progress' },
        { id: 'execution', label: 'Findings', state: 'complete' },
        { id: 'report', label: 'Report', state: 'not_started' },
      ],
      awaiting_review: 2,
    }
    const segments = strip({ tables: 0, progress: null, overview })
    expect(segments.map(item => item.label)).toEqual(['Sources', 'Criteria', 'Findings', 'Report'])
    expect(segments.map(item => item.state)).toEqual(['complete', 'in_progress', 'complete', 'not_started'])
    expect(segments[1].title).toBe('Criteria: In progress')
  })
})
