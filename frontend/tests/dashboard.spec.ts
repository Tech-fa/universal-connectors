import { afterEach, expect, it, vi } from 'vitest'
import { json, mountApp, signedInSession } from './helpers'

const integrations = [
  {
    id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
    connector_slug: 'demo',
    name: 'Active one',
    status: 'active',
    settings: {},
    created_at: '2026-12-01T12:00:00Z',
    updated_at: '2026-12-01T12:00:00Z',
    last_sync_at: null,
    last_error: null,
    last_error_hint: null,
    last_test: { ok: true },
  },
  {
    id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
    connector_slug: 'demo',
    name: 'Paused one',
    status: 'paused',
    settings: {},
    created_at: '2026-12-02T12:00:00Z',
    updated_at: '2026-12-02T12:00:00Z',
    last_sync_at: null,
    last_error: null,
    last_error_hint: null,
    last_test: { ok: true },
  },
  {
    id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
    connector_slug: 'demo',
    name: 'Broken one',
    status: 'error',
    settings: {},
    created_at: '2026-12-03T12:00:00Z',
    updated_at: '2026-12-03T12:00:00Z',
    last_sync_at: null,
    last_error: 'The connection test failed.',
    last_error_hint: 'Correct the saved settings and run the test again.',
    last_test: {
      ok: false,
      problems: [
        {
          field: 'account_name',
          message: 'The connection test failed.',
          hint: 'Correct the saved settings and run the test again.',
        },
      ],
    },
  },
  {
    id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
    connector_slug: 'demo',
    name: 'Draft one',
    status: 'draft',
    settings: {},
    created_at: '2026-12-04T12:00:00Z',
    updated_at: '2026-12-04T12:00:00Z',
    last_sync_at: null,
    last_error: null,
    last_error_hint: null,
    last_test: null,
  },
]

afterEach(() => {
  vi.unstubAllGlobals()
})

it('shows integration counts by status and each error with its hint', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === '/api/integrations') {
        return json({ items: integrations, next_cursor: null })
      }
      return json({ items: [], next_cursor: null })
    }),
  )

  const { wrapper } = await mountApp('/')
  expect(wrapper.get('[data-status="active"]').text()).toBe('1')
  expect(wrapper.get('[data-status="paused"]').text()).toBe('1')
  expect(wrapper.get('[data-status="error"]').text()).toBe('1')
  expect(wrapper.get('[data-status="draft"]').text()).toBe('1')
  expect(wrapper.get('[data-status="connecting"]').text()).toBe('0')
  expect(wrapper.get('[data-status="disconnected"]').text()).toBe('0')
  expect(wrapper.get('[data-status="deleting"]').text()).toBe('0')
  expect(wrapper.text()).toContain('The connection test failed.')
  expect(wrapper.text()).toContain('Correct the saved settings and run the test again.')
})
