import { flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
// The server makes these commands too: backend/tests/test_integration_docs.py compares them and runs them.
import description from './fixtures/integration-openapi.json'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const PUBLIC_URL = 'http://127.0.0.1:8000'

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

const notFound = { error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubBrowser(answer: () => Response = () => json(description)) {
  const answers: Record<string, () => Response> = {
    '/api/auth/session': () => json(signedInSession),
    [`/api/integrations/${INTEGRATION_ID}`]: () => json(integration),
    [`/api/integrations/${INTEGRATION_ID}/sync-runs`]: () => json({ items: [], next_cursor: null }),
    '/api/connectors/demo': () => json(connector),
    [`/demo-integration/${INTEGRATION_ID}/openapi.json`]: answer,
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const { pathname } = new URL(String(input), 'http://localhost')
      return answers[pathname]?.() ?? json(notFound, 404)
    }),
  )
}

function stubClipboard(writeText: (text: string) => Promise<void>) {
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
}

async function openApiTab() {
  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  await wrapper.get('#tab-api').trigger('click')
  await flushPromises()
  await flushPromises()
  return wrapper
}

it('copies commands with the integration id and the public address', async () => {
  const copied: string[] = []
  stubBrowser()
  stubClipboard(async (text) => {
    copied.push(text)
  })
  const wrapper = await openApiTab()

  const examples = wrapper.findAll('[data-example]')
  expect(examples).toHaveLength(3)
  for (const example of examples) {
    await example.get('button').trigger('click')
    await flushPromises()
    expect(example.text()).toContain('Copied.')
    expect(wrapper.text().match(/Copied\./g)).toHaveLength(1)
  }

  const samples = Object.values(description.paths).flatMap((item) =>
    Object.values(item).flatMap((operation) => operation['x-codeSamples'].map((sample) => sample.source)),
  )
  expect(copied).toEqual(samples)
  for (const command of copied) {
    expect(command).toContain(`${PUBLIC_URL}/demo-integration/${INTEGRATION_ID}/`)
    expect(command).toContain('YOUR_API_KEY')
  }
})

it('says why an endpoint has no command', async () => {
  const path = `/demo-integration/${INTEGRATION_ID}/records/{resource}/{external_id}`
  stubBrowser(() =>
    json({ paths: { ...description.paths, [path]: { get: { summary: 'Read one stored record' } } } }),
  )
  const wrapper = await openApiTab()

  expect(wrapper.findAll('[data-example]')).toHaveLength(3)
  const [item, ...others] = wrapper.findAll('[data-without-command]')
  expect(others).toHaveLength(0)
  expect(item.text()).toContain(`GET ${path}`)
  expect(item.text()).toContain('Sync the integration')
  expect(item.find('button').exists()).toBe(false)
})

it('links to the docs of the integration',async () => {
  stubBrowser()
  const wrapper = await openApiTab()
  const link = wrapper.get(`a[href="/demo-integration/${INTEGRATION_ID}/docs"]`)
  expect(link.attributes('target')).toBe('_blank')
  expect(link.text()).toContain('docs')
})

it('shows the error when the examples cannot be loaded', async () => {
  stubBrowser(() => json(notFound, 404))
  const wrapper = await openApiTab()
  expect(wrapper.get('#panel-api').text()).toContain('No such path.')
  expect(wrapper.findAll('[data-example]')).toHaveLength(0)
})

it('says what to do when the browser refuses to copy', async () => {
  stubBrowser()
  stubClipboard(async () => {
    throw new Error('denied')
  })
  const wrapper = await openApiTab()
  await wrapper.get('[data-example] button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('The command could not be copied.')
  expect(wrapper.text()).not.toContain('Copied.')
})
