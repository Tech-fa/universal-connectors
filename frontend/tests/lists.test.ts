import { afterEach, expect, it, vi } from 'vitest'
import { fetchAll } from '../src/lists'

afterEach(() => {
  vi.unstubAllGlobals()
})

it('reads a list to its last page', async () => {
  const cursors: (string | null)[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string) => {
      const cursor = new URL(input, 'http://localhost').searchParams.get('cursor')
      cursors.push(cursor)
      return Response.json(
        cursor ? { items: [3], next_cursor: null } : { items: [1, 2], next_cursor: 'after-2' },
      )
    }),
  )

  expect(await fetchAll<number>('/api/keys')).toEqual([1, 2, 3])
  expect(cursors).toEqual([null, 'after-2'])
})

it('fails when a page is refused', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({}, { status: 401 })),
  )
  await expect(fetchAll('/api/keys')).rejects.toThrow('The request failed (401).')
})
