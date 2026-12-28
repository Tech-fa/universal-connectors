import { flushPromises, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useApiKeysStore } from '../src/stores/apiKeys'
import { json, mountApp, reloadApp, signedInSession } from './helpers'

const FULL_KEY = 'ck_abcd1234_secretsecretsecretsecretsecr'
const KEY_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'

type KeyRow = {
  id: string
  name: string
  prefix: string
  scopes: { integrations: 'all'; permissions: string[] }
  created_at: string
  last_used_at: string | null
  expires_at: string | null
  status: string
}

function keyRow(status: string, extra: Partial<KeyRow> = {}): KeyRow {
  return {
    id: KEY_ID,
    name: 'ci-bot',
    prefix: 'abcd1234',
    scopes: { integrations: 'all', permissions: ['read'] },
    created_at: '2026-12-01T12:00:00Z',
    last_used_at: null,
    expires_at: null,
    status,
    ...extra,
  }
}

function buttonByText(wrapper: VueWrapper, label: string) {
  return wrapper.findAll('button').find((button) => button.text() === label)
}

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('API keys page', () => {
  it('shows a new key once with Copy and a warning, then drops it after I have saved it', async () => {
    const writes: string[] = []
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: {
        writeText: async (value: string) => {
          writes.push(value)
        },
      },
    })

    let created = false
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/integrations') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/connectors') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/keys' && method === 'GET') {
          return json({ items: created ? [keyRow('active')] : [], next_cursor: null })
        }
        if (url.pathname === '/api/keys' && method === 'POST') {
          created = true
          const body = JSON.parse(String(init?.body)) as {
            name: string
            scopes: { permissions: string[] }
          }
          expect(body.name).toBe('ci-bot')
          expect(body.scopes.permissions).toEqual(['read'])
          return json({ ...keyRow('active'), key: FULL_KEY }, 201)
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/keys')
    expect(wrapper.get('h1').text()).toBe('API keys')
    expect(wrapper.get('input[name="permission-read"]').element).toHaveProperty('checked', true)
    expect(wrapper.get('input[name="permission-write"]').element).toHaveProperty('checked', false)
    expect(wrapper.get('input[name="permission-manage"]').element).toHaveProperty('checked', false)

    await wrapper.get('input[name="name"]').setValue('ci-bot')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"][aria-labelledby="saved-key-title"]')
    expect(dialog.text()).toContain(FULL_KEY)
    expect(dialog.text().toLowerCase()).toMatch(/only time|cannot be shown again|shown once/)
    expect(dialog.text()).toContain('Copy')
    expect(buttonByText(wrapper, 'I have saved it')).toBeTruthy()

    await dialog.get('button.copy-key').trigger('click')
    await flushPromises()
    expect(writes).toEqual([FULL_KEY])

    await dialog.trigger('click')
    await wrapper.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(wrapper.text()).toContain(FULL_KEY)

    await buttonByText(wrapper, 'I have saved it')!.trigger('click')
    await flushPromises()

    const store = useApiKeysStore()
    expect(wrapper.text()).not.toContain(FULL_KEY)
    expect(store.revealedKey).toBe('')
    expect(JSON.stringify(store.$state)).not.toContain(FULL_KEY)
  })

  it('does not replace the one-time key if create is submitted again before I have saved it', async () => {
    const secondKey = 'ck_zzzz9999_otherotherotherotherothe'
    let posts = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/integrations') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/connectors') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/keys' && method === 'GET') {
          return json({ items: posts ? [keyRow('active')] : [], next_cursor: null })
        }
        if (url.pathname === '/api/keys' && method === 'POST') {
          posts += 1
          const key = posts === 1 ? FULL_KEY : secondKey
          return json({ ...keyRow('active'), key }, 201)
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/keys')
    await wrapper.get('input[name="name"]').setValue('ci-bot')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain(FULL_KEY)

    await wrapper.get('input[name="name"]').setValue('second-bot')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const store = useApiKeysStore()
    expect(posts).toBe(1)
    expect(wrapper.text()).toContain(FULL_KEY)
    expect(wrapper.text()).not.toContain(secondKey)
    expect(store.revealedKey).toBe(FULL_KEY)
  })

  it('does not keep the new key after a reload', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/integrations') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/connectors') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/keys' && method === 'GET') {
          return json({ items: [keyRow('active')], next_cursor: null })
        }
        if (url.pathname === '/api/keys' && method === 'POST') {
          return json({ ...keyRow('active'), key: FULL_KEY }, 201)
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/keys')
    await wrapper.get('input[name="name"]').setValue('ci-bot')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain(FULL_KEY)

    const { wrapper: again } = await reloadApp('/keys')
    const store = useApiKeysStore()
    expect(again.text()).not.toContain(FULL_KEY)
    expect(store.revealedKey).toBe('')
    expect(JSON.stringify(store.$state)).not.toContain(FULL_KEY)
  })

  it('asks before revoke and calls the API only after confirm', async () => {
    let status = 'active'
    const revokeCalls: string[] = []

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/integrations') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/connectors') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/keys' && method === 'GET') {
          return json({ items: [keyRow(status)], next_cursor: null })
        }
        if (url.pathname === `/api/keys/${KEY_ID}/revoke` && method === 'POST') {
          revokeCalls.push(url.pathname)
          status = 'revoked'
          return json(keyRow(status))
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/keys')
    expect(wrapper.text()).toContain('ci-bot')
    expect(wrapper.text()).toMatch(/Active|active/)

    await buttonByText(wrapper, 'Revoke')!.trigger('click')
    await flushPromises()
    expect(revokeCalls).toHaveLength(0)
    expect(wrapper.text()).toMatch(/Revoke this key/)

    await buttonByText(wrapper, 'Cancel')!.trigger('click')
    await flushPromises()
    expect(revokeCalls).toHaveLength(0)
    expect(wrapper.text()).toMatch(/Active|active/)

    await buttonByText(wrapper, 'Revoke')!.trigger('click')
    await flushPromises()
    await buttonByText(wrapper, 'Revoke key')!.trigger('click')
    await flushPromises()
    expect(revokeCalls).toHaveLength(1)
    expect(wrapper.text()).toMatch(/Revoked|revoked/)
  })

  it('asks before rotate, starts grace at 1 day, and calls the API only after confirm', async () => {
    let status = 'active'
    const rotateCalls: { path: string; body: unknown }[] = []

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/integrations') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/connectors') return json({ items: [], next_cursor: null })
        if (url.pathname === '/api/keys' && method === 'GET') {
          return json({ items: [keyRow(status)], next_cursor: null })
        }
        if (url.pathname === `/api/keys/${KEY_ID}/rotate` && method === 'POST') {
          rotateCalls.push({ path: url.pathname, body: JSON.parse(String(init?.body)) })
          status = 'active'
          return json({
            ...keyRow('active', { id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', prefix: 'efgh5678' }),
            key: FULL_KEY,
          })
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/keys')
    await buttonByText(wrapper, 'Rotate')!.trigger('click')
    await flushPromises()
    expect(rotateCalls).toHaveLength(0)
    expect(wrapper.text()).toMatch(/how many days|keep working/i)
    const grace = wrapper.get<HTMLInputElement>('input[name="grace-days"]')
    expect(grace.element.value).toBe('1')

    await buttonByText(wrapper, 'Cancel')!.trigger('click')
    await flushPromises()
    expect(rotateCalls).toHaveLength(0)

    await buttonByText(wrapper, 'Rotate')!.trigger('click')
    await flushPromises()
    await wrapper.get('input[name="grace-days"]').setValue('0')
    await buttonByText(wrapper, 'Rotate key')!.trigger('click')
    await flushPromises()
    expect(rotateCalls).toHaveLength(1)
    expect(rotateCalls[0]?.body).toEqual({ grace_days: 0 })
    expect(wrapper.text()).toContain(FULL_KEY)
    expect(wrapper.text()).toMatch(/Active|active/)
  })
})
