import { flushPromises } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  INTEGRATION_ID,
  json,
  mountApp,
  reloadApp,
  signedInSession,
  signedOutSession,
} from './helpers'

const connector = {
  slug: 'demo',
  name: 'Demo',
  description: 'Fake connector used by tests.',
  icon: 'demo',
  form_schema: { properties: {} },
  resources: ['message'],
  oauth: false,
}

const integration = {
  id: INTEGRATION_ID,
  connector_slug: 'demo',
  name: 'Demo account',
  status: 'active',
  settings: {},
  created_at: '2026-12-01T12:00:00Z',
  updated_at: '2026-12-01T12:00:00Z',
  last_sync_at: null,
  last_error: null,
  last_error_hint: null,
  last_test: { ok: true },
}

function stubSignedIn() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === '/api/integrations') {
        return json({ items: [integration], next_cursor: null })
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}`) return json(integration)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/sync-runs`) {
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors') {
        return json({ items: [connector], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === '/api/keys') return json({ items: [], next_cursor: null })
      if (url.pathname === '/api/call-log') return json({ items: [], next_cursor: null })
      return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
    }),
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('web app pages', () => {
  it('renders the sign-in page and keeps it after a reload', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json(signedOutSession)),
    )
    const { wrapper, router } = await mountApp('/sign-in')
    expect(router.currentRoute.value.path).toBe('/sign-in')
    expect(wrapper.get('h1').text()).toBe('Sign in')

    const { wrapper: again, router: reloaded } = await reloadApp('/sign-in')
    expect(reloaded.currentRoute.value.path).toBe('/sign-in')
    expect(again.get('h1').text()).toBe('Sign in')
  })

  it.each([
    ['/', 'Dashboard'],
    ['/connectors', 'Connectors'],
    ['/connectors/demo/start', 'Start integration'],
    [`/integrations/${INTEGRATION_ID}`, 'Demo account'],
    [`/integrations/${INTEGRATION_ID}/edit`, 'Edit integration'],
    ['/keys', 'API keys'],
    ['/activity', 'Activity log'],
  ])('loads %s and keeps it after a reload', async (path, heading) => {
    stubSignedIn()
    const { wrapper, router } = await mountApp(path)
    expect(router.currentRoute.value.path).toBe(path)
    expect(wrapper.get('h1').text()).toBe(heading)

    const { wrapper: again, router: reloaded } = await reloadApp(path)
    expect(reloaded.currentRoute.value.path).toBe(path)
    expect(again.get('h1').text()).toBe(heading)
  })

  it('opens each menu item', async () => {
    stubSignedIn()
    const { wrapper, router } = await mountApp('/')
    const labels = ['Dashboard', 'Connectors', 'API keys', 'Activity']
    for (const label of labels) {
      const link = wrapper.findAll('nav a').find((item) => item.text() === label)
      expect(link, label).toBeTruthy()
      await link!.trigger('click')
      await flushPromises()
      await flushPromises()
    }
    expect(router.currentRoute.value.path).toBe('/activity')
    expect(wrapper.get('h1').text()).toBe('Activity log')
  })
})
