type Page<T> = { items: T[]; next_cursor: string | null }

/** Read every page of a list endpoint. */
export async function fetchAll<T>(path: string): Promise<T[]> {
  const items: T[] = []
  let cursor: string | null = null
  do {
    const query = new URLSearchParams({ limit: '500' })
    if (cursor) query.set('cursor', cursor)
    const response = await fetch(`${path}?${query}`, { credentials: 'include' })
    if (!response.ok) throw new Error(`${path} answered ${response.status}`)
    const page = (await response.json()) as Page<T>
    items.push(...page.items)
    cursor = page.next_cursor
  } while (cursor)
  return items
}
