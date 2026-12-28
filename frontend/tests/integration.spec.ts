import { flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const connector = {
  slug: 'demo',
  name: 'Demo',
  description: 'Fake connector used by tests.',
  icon: 'demo',
  form_schema: { properties: {} },
  resources: ['message'],
  oauth: false,
}

function integration(status: string) {
  return {
    id: INTEGRATION_ID,
    connector_slug: 'demo',
    name: 'Demo account',
    status,
    settings: {},
    created_at: '2026-12-01T12:00:00Z',
    updated_at: '2026-12-01T12:00:00Z',
    last_sync_at: null,
    last_error: null,
    last_error_hint: null,
    last_test: { ok: true },
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

it('pauses, resumes, syncs and deletes after confirmation', async () => {
  let status = 'active'
  const calls: { method: string; path: string; body: unknown }[] = []

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost')
      const method = (init?.method ?? 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : null
      if (url.pathname !== '/api/auth/session') {
        calls.push({ method, path: url.pathname, body })
      }
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}` && method === 'GET') {
        return json(integration(status))
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/activity`) {
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/pause` && method === 'POST') {
        status = 'paused'
        return json(integration(status))
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/resume` && method === 'POST') {
        status = 'active'
        return json(integration(status))
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/sync` && method === 'POST') {
        return json({ run_id: 'run-1' }, 202)
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}` && method === 'DELETE') {
        return json({ status: 'deleting' }, 202)
      }
      if (url.pathname === '/api/integrations') {
        return json({ items: [], next_cursor: null })
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )

  const { wrapper, router } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  expect(wrapper.get('h1').text()).toBe('Demo account')

  const pause = wrapper.findAll('button').find((button) => button.text() === 'Pause')
  await pause!.trigger('click')
  await flushPromises()
  expect(calls.some((call) => call.method === 'POST' && call.path.endsWith('/pause'))).toBe(true)
  expect(wrapper.text()).toContain('Paused')

  const resume = wrapper.findAll('button').find((button) => button.text() === 'Resume')
  await resume!.trigger('click')
  await flushPromises()
  expect(calls.some((call) => call.method === 'POST' && call.path.endsWith('/resume'))).toBe(true)
  expect(wrapper.text()).toContain('Active')

  const sync = wrapper.findAll('button').find((button) => button.text() === 'Sync now')
  await sync!.trigger('click')
  await flushPromises()
  const syncCall = calls.find((call) => call.method === 'POST' && call.path.endsWith('/sync'))
  expect(syncCall?.body).toEqual({ resource: 'message', mode: 'incremental' })

  const del = wrapper.findAll('button').find((button) => button.text() === 'Delete')
  await del!.trigger('click')
  await flushPromises()
  expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
  expect(wrapper.text()).toContain('Delete this integration?')

  const confirm = wrapper.findAll('button').find((button) => button.text() === 'Delete integration')
  await confirm!.trigger('click')
  await flushPromises()
  expect(calls.some((call) => call.method === 'DELETE' && call.path === `/api/integrations/${INTEGRATION_ID}`)).toBe(
    true,
  )
  expect(router.currentRoute.value.path).toBe('/')
})

it('loads the session CSRF token before pause when the session answer is slow', async () => {
  let status = 'active'
  const csrfHeaders: string[] = []

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost')
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.pathname === '/api/auth/session') {
        await new Promise((resolve) => setTimeout(resolve, 40))
        return json(signedInSession)
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}` && method === 'GET') {
        return json(integration(status))
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/activity`) {
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/pause` && method === 'POST') {
        csrfHeaders.push(new Headers(init?.headers).get('X-CSRF-Token') ?? '')
        status = 'paused'
        return json(integration(status))
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )

  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  const pause = wrapper.findAll('button').find((button) => button.text() === 'Pause')
  await pause!.trigger('click')
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 80))
  await flushPromises()
  expect(csrfHeaders).toEqual(['csrf-token'])
  expect(wrapper.text()).toContain('Paused')
})

it('shows the Gmail address, message count, and Pub/Sub warning after a passing test', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost')
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}` && method === 'GET') {
        return json({
          ...integration('active'),
          connector_slug: 'gmail',
          last_test: {
            ok: true,
            email: 'review.user@gmail.com',
            messages_total: 42,
            warnings: [
              {
                field: 'pubsub_topic',
                message: 'The Pub/Sub topic does not exist.',
                hint: 'Create the topic in Google Cloud Console under Pub/Sub → Topics. Until then this integration polls.',
              },
            ],
          },
        })
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/activity`) {
        if (url.searchParams.get('kind') === 'runs') {
          return json({
            items: [
              {
                id: 'run-1',
                job_type: 'gmail.backfill',
                resource: 'gmail.message',
                mode: 'full',
                status: 'running',
                attempt: 1,
                started_at: '2026-12-01T12:00:00Z',
                ended_at: null,
                records_added: 12,
                records_updated: 0,
                records_deleted: 0,
                error: null,
                hint: null,
                created_at: '2026-12-01T12:00:00Z',
                progress_done: 12,
                progress_total: 50,
              },
            ],
            next_cursor: null,
          })
        }
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/gmail') {
        return json({ ...connector, slug: 'gmail', name: 'Gmail', oauth: true })
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )

  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  expect(wrapper.text()).toContain('Connected address: review.user@gmail.com')
  expect(wrapper.text()).toContain('Messages: 42')
  expect(wrapper.text()).toContain('12 / 50')
  expect(wrapper.text()).toContain('The Pub/Sub topic does not exist.')
  expect(wrapper.text()).toContain('Create the topic in Google Cloud Console')
})
