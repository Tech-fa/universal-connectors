import { createMemoryHistory } from 'vue-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createAppRouter } from '../src/router'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('signed-out navigation', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('sends a protected route to the sign-in screen', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        jsonResponse({
          signed_in: false,
          setup_required: false,
        }),
      ),
    )

    const router = createAppRouter(createMemoryHistory())
    await router.push('/')
    await router.isReady()

    expect(router.currentRoute.value.name).toBe('sign-in')
    expect(router.currentRoute.value.path).toBe('/sign-in')
  })
})
