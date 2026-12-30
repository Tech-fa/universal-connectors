import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { AlertSettings } from '../src/api/types'
import { json, mountApp, signedInSession } from './helpers'

const OFF: AlertSettings = {
  enabled: false,
  webhook_host: null,
  last_sent_at: null,
  last_error: null,
  last_error_at: null,
}
const ON: AlertSettings = { ...OFF, enabled: true, webhook_host: 'hooks.example.com' }
const URL_VALUE = 'https://hooks.example.com/services/made-up'

let settings = OFF
let answers: Record<string, () => Response> = {}
let calls: { key: string; init?: RequestInit }[] = []

beforeEach(() => {
  settings = OFF
  calls = []
  answers = {
    'GET /api/auth/session': () => json(signedInSession),
    'GET /api/alerts': () => json(settings),
    'PUT /api/alerts': () => json((settings = ON)),
    'DELETE /api/alerts': () => json((settings = OFF)),
    'POST /api/alerts/test': () =>
      json({ ok: true, message: 'The receiver accepted the test alert.', hint: null }),
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? 'GET'} ${new URL(String(input), 'http://localhost').pathname}`
      calls.push({ key, init })
      return answers[key]?.() ?? json({}, 404)
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

async function open() {
  const { wrapper } = await mountApp('/alerts')
  document.body.append(wrapper.element.parentElement ?? wrapper.element) // only a page in the document has a focus
  const click = async (text: string) => {
    const button = wrapper.findAll('main button').find((item) => item.text() === text)
    if (!button) throw new Error(`No button ${text}`)
    await button.trigger('click')
    await flushPromises()
  }
  return { wrapper, click }
}

it('turns alerts on and does not keep the address on the page', async () => {
  const { wrapper } = await open()
  expect(wrapper.get('nav').text()).toContain('Alerts')
  expect(wrapper.text()).toContain('Alerts are off.')
  const field = wrapper.get<HTMLInputElement>('input[name="webhook-url"]')
  await field.setValue(` ${URL_VALUE} `)
  await wrapper.get('main form').trigger('submit')
  await flushPromises()

  const call = calls.find((item) => item.key === 'PUT /api/alerts')
  expect(JSON.parse(String(call?.init?.body))).toEqual({ webhook_url: URL_VALUE })
  expect(call?.init?.headers).toMatchObject({ 'X-CSRF-Token': 'csrf-token' })
  expect(wrapper.text()).toContain('Messages go to hooks.example.com')
  expect(field.element.value).toBe('')
})

it('shows why an address is refused and keeps what was typed', async () => {
  const error = { code: 'invalid_request', message: 'The address must start with https.', hint: 'Use https.' }
  answers['PUT /api/alerts'] = () => json({ error }, 400)
  const { wrapper } = await open()
  const field = wrapper.get<HTMLInputElement>('input[name="webhook-url"]')
  await field.setValue('http://hooks.example.com/x')
  await wrapper.get('main form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('The address must start with https.')
  expect(field.element.value).toBe('http://hooks.example.com/x')
})

it('sends a test alert and shows how it went', async () => {
  settings = ON
  const { wrapper, click } = await open()
  await click('Send a test alert')
  expect(wrapper.text()).toContain('The receiver accepted the test alert.')

  answers['POST /api/alerts/test'] = () => {
    const message = 'The receiver answered with status 404.'
    settings = { ...ON, last_error: message, last_error_at: '2026-01-15T09:30:00Z' }
    return json({ ok: false, message, hint: 'Check that the address is right.' })
  }
  await click('Send a test alert')
  expect(wrapper.text()).not.toContain('accepted the test alert')
  expect(wrapper.get('[role="alert"]').text()).toContain('Check that the address is right.')
  expect(wrapper.get('[data-last-error]').text()).toContain('status 404')
})

it('asks before it turns alerts off', async () => {
  settings = ON
  const { wrapper, click } = await open()
  await click('Turn off')
  expect(calls.some((item) => item.key.startsWith('DELETE'))).toBe(false)
  await click('Turn off alerts')
  expect(calls.some((item) => item.key === 'DELETE /api/alerts')).toBe(true)
  expect(wrapper.get('[role="status"]').text()).toBe('Alerts are turned off.')
  expect(document.activeElement).toBe(wrapper.get('h1').element)
  wrapper.unmount()
})

it('loads again after a failure', async () => {
  const load = answers['GET /api/alerts']
  answers['GET /api/alerts'] = () => json({}, 500)
  const { wrapper, click } = await open()
  expect(wrapper.find('[role="alert"]').exists()).toBe(true)
  answers['GET /api/alerts'] = load
  await click('Try again')
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('Alerts are off.')
})

it('says so when the saved address cannot be read', async () => {
  settings = { ...ON, webhook_host: null }
  const { wrapper } = await open()
  expect(wrapper.text()).toContain('The saved address cannot be read. Save it again.')
})
