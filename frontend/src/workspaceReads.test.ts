import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, resetApiState } from './api'
import { invalidateReads, snapshot } from './workspaceReads'

const url = '/api/workspaces/one/findings'
const result = (id: number) => new Response(JSON.stringify({ id, items: [] }))

afterEach(() => {
  resetApiState()
  vi.unstubAllGlobals()
})

describe('workspace reads', () => {
  it('shares an in-flight GET while giving each caller its own editable copy', async () => {
    const fetch = vi.fn(async () => result(1))
    vi.stubGlobal('fetch', fetch)
    const [a, b] = await Promise.all([api.get<{items: number[]}>(url), api.get(url)])
    expect(fetch).toHaveBeenCalledTimes(1)
    a.items.push(2)
    expect(b).toEqual({ id: 1, items: [] })
    expect(snapshot(url)).toEqual(b)
    await api.get(url)
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('does not reuse an older read or let it repopulate a snapshot after a change', async () => {
    let finish!: (value: Response) => void
    const fetch = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce(result(2))
    vi.stubGlobal('fetch', fetch)
    const old = api.get(url)
    invalidateReads('one')
    await api.get(url)
    finish(result(1))
    await old
    expect(snapshot(url)).toMatchObject({ id: 2 })
  })

  it('drops snapshots after writes and sign-out and keeps workspaces separate', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => result(3)))
    const other = url.replace('one', 'two')
    await Promise.all([api.get(url), api.get(other)])
    await api.patch(url + '/3', {})
    expect(snapshot(url)).toBeNull()
    expect(snapshot(other)).toMatchObject({ id: 3 })
    resetApiState()
    expect(snapshot(other)).toBeNull()
  })

  it('retries failures and never shares cancellable requests', async () => {
    const fetch = vi.fn().mockRejectedValueOnce(new Error('offline')).mockImplementation(async () => result(1))
    vi.stubGlobal('fetch', fetch)
    await expect(api.get(url)).rejects.toThrow('offline')
    await Promise.all([api.get(url), api.get(url, { signal: new AbortController().signal })])
    expect(fetch).toHaveBeenCalledTimes(3)
  })
})
