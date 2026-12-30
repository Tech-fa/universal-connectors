import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Webhook, WebhookDelivery } from '../src/api/types'
import IntegrationWebhooks from '../src/pages/IntegrationWebhooks.vue'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const BASE = `/api/integrations/${INTEGRATION_ID}/webhooks`
const HOOK: Webhook = {
  id: '22222222-2222-4222-8222-222222222222',
  integration_id: INTEGRATION_ID,
  host: 'app.example.com',
  resource_types: ['message'],
  events: ['record.added', 'record.deleted'],
  enabled: true,
  disabled_reason: null,
  waiting: 0,
  retry_at: null,
  created_at: '2026-01-02T03:04:05Z',
}
const DELIVERY: WebhookDelivery = {
  id: '33333333-3333-4333-8333-333333333333',
  type: 'record.added',
  resource_type: 'message',
  external_id: 'm-1',
  time: '2026-01-02T03:04:05Z',
  status: 'failed',
  attempts: 2,
  last_attempt_at: '2026-01-02T03:05:05Z',
  last_error: 'The receiver answered with status 500.',
}

let hooks: Webhook[] = []
let answers: Record<string, (url: URL) => Response> = {}
let calls: { key: string; init?: RequestInit }[] = []

beforeEach(() => {
  hooks = []
  calls = []
  answers = {
    'GET /api/auth/session': () => json(signedInSession),
    [`GET ${BASE}`]: () => json({ items: hooks, next_cursor: null }),
    [`POST ${BASE}`]: () => {
      hooks = [HOOK]
      return json({ ...HOOK, secret: 'whsec_made-up' }, 201)
    },
    [`PATCH ${BASE}/${HOOK.id}`]: () => {
      hooks = [{ ...HOOK, enabled: !hooks[0]?.enabled }]
      return json(hooks[0])
    },
    [`DELETE ${BASE}/${HOOK.id}`]: () => {
      hooks = []
      return json({ deleted: true })
    },
    [`GET ${BASE}/${HOOK.id}/deliveries`]: (url) =>
      url.searchParams.get('cursor')
        ? json({ items: [{ ...DELIVERY, id: 'older', external_id: 'm-0' }], next_cursor: null })
        : json({ items: [DELIVERY], next_cursor: 'more' }),
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost')
      const key = `${init?.method ?? 'GET'} ${url.pathname}`
      calls.push({ key, init })
      return answers[key]?.(url) ?? json({}, 404)
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

async function open() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(IntegrationWebhooks, {
    props: { integrationId: INTEGRATION_ID, resources: ['message', 'label'] },
    global: { plugins: [pinia] },
    attachTo: document.body,
  })
  await flushPromises()
  const click = async (text: string) => {
    const button = wrapper.findAll('button').find((item) => item.text() === text)
    if (!button) throw new Error(`No button ${text}`)
    await button.trigger('click')
    await flushPromises()
  }
  return { wrapper, click }
}

it('adds a webhook and shows its secret once', async () => {
  const { wrapper, click } = await open()
  expect(wrapper.text()).toContain('No webhooks yet.')
  await wrapper.get('input[name="webhook-url"]').setValue(' https://app.example.com/hooks/made-up ')
  await wrapper.get('input[name="event"][value="record.updated"]').setValue(false)
  await wrapper.get('form').trigger('submit')
  await flushPromises()

  const call = calls.find((item) => item.key === `POST ${BASE}`)
  expect(JSON.parse(String(call?.init?.body))).toEqual({
    url: 'https://app.example.com/hooks/made-up',
    resource_types: ['message'],
    events: ['record.added', 'record.deleted'],
  })
  expect(call?.init?.headers).toMatchObject({ 'X-CSRF-Token': 'csrf-token' })
  expect(wrapper.get('[data-secret]').text()).toBe('whsec_made-up')
  expect(wrapper.get('[data-webhook]').text()).toContain('Reports message: added, deleted.')
  await click('I have saved it')
  expect(wrapper.text()).not.toContain('whsec_made-up')
  wrapper.unmount()
})

it('shows why an address is refused and keeps what was typed', async () => {
  const error = { code: 'invalid_request', message: 'The address must start with https.', hint: 'Use https.' }
  answers[`POST ${BASE}`] = () => json({ error }, 400)
  const { wrapper } = await open()
  const field = wrapper.get<HTMLInputElement>('input[name="webhook-url"]')
  await field.setValue('http://app.example.com/x')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('The address must start with https.')
  expect(field.element.value).toBe('http://app.example.com/x')
  wrapper.unmount()
})

it('needs a resource type and an event', async () => {
  const { wrapper } = await open()
  await wrapper.get('input[name="webhook-url"]').setValue('https://app.example.com/x')
  const submit = wrapper.get('form button[type="submit"]')
  expect(submit.attributes('disabled')).toBeUndefined()
  await wrapper.get('input[name="resource-type"][value="message"]').setValue(false)
  expect(submit.attributes('disabled')).toBeDefined()
  wrapper.unmount()
})

it('lists deliveries with their errors', async () => {
  hooks = [{ ...HOOK, waiting: 1, retry_at: '2026-01-02T03:09:05Z' }]
  const { wrapper, click } = await open()
  expect(wrapper.get('[data-webhook]').text()).toContain('Events waiting: 1.')
  expect(wrapper.get('[data-webhook]').text()).toContain('Next try:')
  await click('Show deliveries')
  expect(wrapper.get('[data-delivery]').text()).toContain('message m-1')
  expect(wrapper.get('[data-delivery]').text()).toContain('The receiver answered with status 500.')
  await click('Load more')
  expect(wrapper.findAll('[data-delivery]')).toHaveLength(2)
  await click('Hide deliveries')
  expect(wrapper.find('[data-delivery]').exists()).toBe(false)
  wrapper.unmount()
})

it('turns on a webhook that the app turned off', async () => {
  hooks = [{ ...HOOK, enabled: false, disabled_reason: '8 tries in a row failed.' }]
  const { wrapper, click } = await open()
  expect(wrapper.get('[data-webhook]').text()).toContain('Turned off by the app. 8 tries in a row failed.')
  await click('Turn on')
  const call = calls.find((item) => item.key.startsWith('PATCH'))
  expect(JSON.parse(String(call?.init?.body))).toEqual({ enabled: true })
  expect(wrapper.get('[data-webhook]').text()).not.toContain('Turned off by the app')
  wrapper.unmount()
})

it('asks before it deletes a webhook', async () => {
  hooks = [HOOK]
  const { wrapper, click } = await open()
  await click('Delete webhook')
  expect(calls.some((item) => item.key.startsWith('DELETE'))).toBe(false)
  await click('Yes, delete it')
  expect(wrapper.find('[data-webhook]').exists()).toBe(false)
  expect(wrapper.text()).toContain('The webhook is deleted.')
  expect(document.activeElement?.textContent).toBe('Webhooks')
  wrapper.unmount()
})

it('is a tab of the integration', async () => {
  hooks = [HOOK]
  const integration = {
    id: INTEGRATION_ID,
    connector_slug: 'demo',
    name: 'Demo',
    status: 'active',
    settings: {},
    created_at: HOOK.created_at,
    updated_at: HOOK.created_at,
    last_sync_at: null,
    last_error: null,
    last_error_hint: null,
    last_test: null,
  }
  answers[`GET /api/integrations/${INTEGRATION_ID}`] = () => json(integration)
  answers['GET /api/connectors/demo'] = () =>
    json({ slug: 'demo', name: 'Demo', description: '', icon: '', form_schema: {}, resources: ['message'], oauth: false })
  answers[`GET /api/integrations/${INTEGRATION_ID}/activity`] = () => json({ items: [], next_cursor: null })
  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}?tab=webhooks`)
  await flushPromises()
  expect(wrapper.get('#tab-webhooks').attributes('aria-selected')).toBe('true')
  expect(wrapper.get('[data-webhook]').text()).toContain('app.example.com')
  wrapper.unmount()
})
