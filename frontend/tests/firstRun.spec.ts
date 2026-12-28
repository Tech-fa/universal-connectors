import { flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
// The server makes these commands too: backend/tests/test_integration_docs.py compares them and runs them.
import description from './fixtures/integration-openapi.json'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const PUBLIC_URL = 'http://127.0.0.1:8000'
const NAMES = ['public_url', 'integration', 'api_key', 'first_call']
const failed = { error: { code: 'internal_error', message: 'The server failed.', hint: 'Try later.' } }

let done: string[] = []
let dismissed = false
let integration: { id: string; connector_slug: string } | null = null
let calls: { path: string; init?: RequestInit }[] = []

function checklist() {
  return {
    steps: NAMES.map((name) => ({ name, done: done.includes(name) })),
    done: NAMES.every((name) => done.includes(name)),
    dismissed,
    public_url: PUBLIC_URL,
    integration,
  }
}

async function openDashboard(answers: Record<string, () => Response> = {}) {
  calls = []
  const all: Record<string, () => Response> = {
    '/api/auth/session': () => json(signedInSession),
    '/api/integrations': () => json({ items: [], next_cursor: null }),
    '/api/first-run': () => json(checklist()),
    '/api/first-run/dismiss': () => {
      dismissed = true
      return json(checklist())
    },
    [`/demo-integration/${INTEGRATION_ID}/openapi.json`]: () => json(description),
    ...answers,
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { pathname } = new URL(String(input), 'http://localhost')
      calls.push({ path: pathname, init })
      return all[pathname]?.() ?? json(failed, 404)
    }),
  )
  const { wrapper } = await mountApp('/')
  await flushPromises()
  return wrapper
}

afterEach(() => {
  vi.unstubAllGlobals()
  done = []
  dismissed = false
  integration = null
})

it('copies the first call with the public address and the integration id', async () => {
  const copied: string[] = []
  done = ['public_url', 'integration', 'api_key']
  integration = { id: INTEGRATION_ID, connector_slug: 'demo' }
  const wrapper = await openDashboard()
  vi.stubGlobal('navigator', {
    ...navigator,
    clipboard: { writeText: async (text: string) => void copied.push(text) },
  })

  const step = wrapper.get('[data-step="first_call"]')
  await step.get('button').trigger('click')
  await flushPromises()
  expect(copied).toEqual([
    `curl ${PUBLIC_URL}/demo-integration/${INTEGRATION_ID}/records/message \\\n  -H 'Authorization: Bearer YOUR_API_KEY'`,
  ])
  expect(step.get('pre').text()).toBe(copied[0])
  expect(step.text()).toContain('Copied.')
  expect(step.get('a').attributes('href')).toBe(`/integrations/${INTEGRATION_ID}?tab=api`)
})

it('gives each open step a button to the right page', async () => {
  const wrapper = await openDashboard()
  const links = NAMES.map((name) => wrapper.get(`[data-step="${name}"] a`).attributes('href'))
  expect(links[0]).toContain('/docs/knowledge/settings.md')
  expect(links.slice(1)).toEqual(['/connectors', '/keys', '/connectors'])
  expect(wrapper.get('[data-step="public_url"]').text()).toContain(PUBLIC_URL)
  expect(wrapper.find('[data-step="first_call"] pre').exists()).toBe(false)
})

it('shows no command before there is a key', async () => {
  done = ['integration']
  integration = { id: INTEGRATION_ID, connector_slug: 'demo' }
  const wrapper = await openDashboard()
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(wrapper.get('[data-step="integration"]').text()).toContain('Done')
  expect(wrapper.find('[data-step="integration"] a').exists()).toBe(false)
})

it('ticks a step when the person comes back to the window, and hides when all are done', async () => {
  done = ['public_url', 'integration', 'api_key']
  integration = { id: INTEGRATION_ID, connector_slug: 'demo' }
  const wrapper = await openDashboard()
  expect(wrapper.find('.first-run').exists()).toBe(true)

  done = NAMES
  window.dispatchEvent(new Event('focus'))
  await flushPromises()
  expect(wrapper.find('.first-run').exists()).toBe(false)
  wrapper.unmount()
})

it('dismisses the checklist on the server', async () => {
  const wrapper = await openDashboard()
  await wrapper.get('.first-run > button').trigger('click')
  await flushPromises()
  const sent = calls.find((call) => call.path === '/api/first-run/dismiss')
  expect(sent?.init?.method).toBe('POST')
  expect(sent?.init?.headers).toMatchObject({ 'X-CSRF-Token': signedInSession.csrf_token })
  expect(wrapper.find('.first-run').exists()).toBe(false)

  const again = await openDashboard()
  expect(again.find('.first-run').exists()).toBe(false)
})

it('keeps the checklist and shows the error when dismissing fails', async () => {
  const wrapper = await openDashboard({ '/api/first-run/dismiss': () => json(failed, 500) })
  await wrapper.get('.first-run > button').trigger('click')
  await flushPromises()
  expect(wrapper.get('.first-run').text()).toContain('The server failed.')
})
