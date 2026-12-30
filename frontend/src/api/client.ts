import type { ApiErrorBody, Page } from './types'

export class ApiRequestError extends Error {
  readonly code: string
  readonly hint: string
  readonly status: number
  readonly details: unknown

  constructor(status: number, code: string, message: string, hint: string, details: unknown = null) {
    super(message)
    this.name = 'ApiRequestError'
    this.status = status
    this.code = code
    this.hint = hint
    this.details = details
  }
}

export function asApiError(error: unknown): ApiRequestError {
  if (error instanceof ApiRequestError) return error
  return new ApiRequestError(0, 'internal_error', 'The request failed.', 'Try again.')
}

export async function readApiError(response: Response): Promise<ApiRequestError> {
  try {
    const body = (await response.json()) as ApiErrorBody
    if (body?.error?.code === 'invalid_api_key') {
      // The web app sends no API key, so here it means that the session ended.
      return new ApiRequestError(
        response.status,
        body.error.code,
        'You are signed out.',
        'Reload the page, then sign in again.',
      )
    }
    if (body?.error?.message) {
      return new ApiRequestError(
        response.status,
        body.error.code ?? 'internal_error',
        body.error.message,
        body.error.hint ?? '',
        body.error.details ?? null,
      )
    }
  } catch {
    // The body was not the documented error shape.
  }
  return new ApiRequestError(
    response.status,
    'internal_error',
    `The request failed (${response.status}).`,
    'Try again.',
  )
}

export async function apiGet<T>(path: string): Promise<T> {
  const response = await fetch(path, { credentials: 'include' })
  if (!response.ok) throw await readApiError(response)
  return (await response.json()) as T
}

export async function apiSend<T>(
  path: string,
  method: string,
  csrfToken: string,
  body?: unknown,
): Promise<T> {
  const headers: Record<string, string> = { 'X-CSRF-Token': csrfToken }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch(path, {
    method,
    credentials: 'include',
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) throw await readApiError(response)
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

/** Read every page of a list endpoint. */
export async function fetchAll<T>(path: string): Promise<T[]> {
  const items: T[] = []
  let cursor: string | null = null
  do {
    const query = new URLSearchParams({ limit: '500' })
    if (cursor) query.set('cursor', cursor)
    const join = path.includes('?') ? '&' : '?'
    const page = await apiGet<Page<T>>(`${path}${join}${query}`)
    items.push(...page.items)
    cursor = page.next_cursor
  } while (cursor)
  return items
}
