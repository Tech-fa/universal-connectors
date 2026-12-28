import { createPinia } from 'pinia'
import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ApiKeysView from '../src/views/ApiKeysView.vue'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

async function flushUi(): Promise<void> {
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

async function waitForTable(root: HTMLElement): Promise<HTMLTableElement> {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    await flushUi()
    const table = root.querySelector('table')
    if (table) return table
    await new Promise((resolve) => setTimeout(resolve, 10))
  }
  throw new Error(`keys table did not render: ${root.textContent}`)
}

describe('API keys table', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    document.body.innerHTML = ''
  })

  it('shows name, prefix, scopes, created, last used, expiry and status', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/auth/session')) {
          return jsonResponse({
            signed_in: true,
            setup_required: false,
            email: 'admin@example.com',
            csrf_token: 'csrf-token',
          })
        }
        if (url.includes('/api/keys')) {
          return jsonResponse({
            next_cursor: null,
            items: [
              {
                id: 'key-1',
                name: 'ci-bot',
                prefix: 'abcd1234',
                scopes: { integrations: 'all', permissions: ['read'] },
                created_at: '2026-12-01T12:00:00Z',
                last_used_at: '2026-12-20T08:30:00Z',
                expires_at: '2027-01-01T00:00:00Z',
                status: 'active',
              },
            ],
          })
        }
        if (url.includes('/api/integrations') || url.includes('/api/connectors')) {
          return jsonResponse({ items: [], next_cursor: null })
        }
        return jsonResponse({}, 404)
      }),
    )

    const root = document.createElement('div')
    document.body.appendChild(root)
    const app = createApp(ApiKeysView)
    app.use(createPinia())
    app.mount(root)
    const table = await waitForTable(root)
    expect(table).not.toBeNull()
    const text = table?.textContent ?? ''
    expect(text).toContain('ci-bot')
    expect(text).toContain('abcd1234')
    expect(text.toLowerCase()).toContain('all')
    expect(text.toLowerCase()).toContain('read')
    expect(text).toMatch(/2026-12-01|12\/1\/2026|1 Dec 2026|Dec/)
    expect(text).toMatch(/2026-12-20|12\/20\/2026|20 Dec 2026|Dec/)
    expect(text).toMatch(/2027-01-01|1\/1\/2027|12\/31\/2026|1 Jan 2027|Jan/)
    expect(text.toLowerCase()).toContain('active')
    expect(text).not.toContain('ck_')

    const headers = [...(table?.querySelectorAll('th') ?? [])].map((cell) =>
      (cell.textContent ?? '').toLowerCase(),
    )
    expect(headers.some((header) => header.includes('name'))).toBe(true)
    expect(headers.some((header) => header.includes('prefix'))).toBe(true)
    expect(headers.some((header) => header.includes('scope'))).toBe(true)
    expect(headers.some((header) => header.includes('created'))).toBe(true)
    expect(headers.some((header) => header.includes('last used'))).toBe(true)
    expect(headers.some((header) => header.includes('expir'))).toBe(true)
    expect(headers.some((header) => header.includes('status'))).toBe(true)

    const rotate = [...table.querySelectorAll('button')].find(
      (button) => button.textContent?.trim() === 'Rotate',
    )!
    rotate.click()
    await flushUi()
    const grace = root.querySelector<HTMLInputElement>('input[name="grace-days"]')!
    const confirm = [...root.querySelectorAll('button')].find(
      (button) => button.textContent?.trim() === 'Rotate key',
    )!
    expect(grace.value).toBe('1')
    expect(confirm.disabled).toBe(false)
    for (const [value, disabled] of [['', true], ['8', true], ['1.5', true], ['0', false]] as const) {
      grace.value = value
      grace.dispatchEvent(new Event('input'))
      await flushUi()
      expect(confirm.disabled, `grace "${value}"`).toBe(disabled)
    }

    app.unmount()
  })
})
