export type SessionState = {
  signed_in: boolean
  setup_required: boolean
  email?: string
  csrf_token?: string
}

export async function fetchSession(): Promise<SessionState> {
  try {
    const response = await fetch('/api/auth/session', { credentials: 'include' })
    if (!response.ok) {
      return { signed_in: false, setup_required: false }
    }
    return (await response.json()) as SessionState
  } catch {
    return { signed_in: false, setup_required: false }
  }
}

export async function postJson(
  path: string,
  body: unknown,
  csrfToken?: string,
): Promise<Response> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (csrfToken) {
    headers['X-CSRF-Token'] = csrfToken
  }
  return fetch(path, {
    method: 'POST',
    credentials: 'include',
    headers,
    body: JSON.stringify(body),
  })
}
