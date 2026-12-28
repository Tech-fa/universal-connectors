import { flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const connector = {
  slug: 'demo',
  name: 'Demo',
  description: 'Fake connector used by tests.',
  icon: 'demo',
  form_schema: { properties: {} },
  resources: ['message', 'contact'],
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

const resources = {
  items: [
    {
      name: 'message',
      record_count: 2,
      searchable: true,
      fields: ['id', 'subject', 'body', 'size', 'unread', 'sent_at'],
      filterable_fields: [
        { path: 'subject', type: 'string' },
        { path: 'size', type: 'number' },
        { path: 'unread', type: 'boolean' },
      ],
    },
    {
      name: 'contact',
      record_count: 3,
      searchable: false,
      fields: ['id', 'title', 'email', 'notes', 'active', 'score'],
      filterable_fields: [{ path: 'title', type: 'string' }],
    },
  ],
  next_cursor: null,
}

function record(
  externalId: string,
  data: Record<string, unknown>,
  resourceType: string,
): Record<string, unknown> {
  return {
    id: `00000000-0000-4000-8000-${externalId.padStart(12, '0')}`,
    integration_id: INTEGRATION_ID,
    resource_type: resourceType,
    external_id: externalId,
    schema_version: 1,
    provider_updated_at: null,
    created_at: '2026-12-01T12:00:00Z',
    updated_at: '2026-12-01T12:00:00Z',
    deleted_at: null,
    data,
  }
}

const messageRows = [
  record('m-1', { id: 'm-1', subject: 'Hello', body: 'World', size: 12, unread: true, sent_at: '2026-01-02' }, 'message'),
  record('m-2', { id: 'm-2', subject: 'Second', body: 'Mail', size: 8, unread: false, sent_at: '2026-01-03' }, 'message'),
]

const contactRows = [
  record(
    'c-1',
    {
      id: 'c-1',
      title: 'Ann',
      email: 'ann@example.com',
      notes: '<img src="x" onerror="alert(1)"><b>bold</b>',
      active: true,
      score: 3,
    },
    'contact',
  ),
  record(
    'c-2',
    { id: 'c-2', title: 'Bob', email: 'bob@example.com', notes: 'plain', active: false, score: 1 },
    'contact',
  ),
]

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubBrowser(options?: { contactCursor?: string | null }) {
  const calls: { path: string; search: string }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      calls.push({ path: url.pathname, search: url.search })
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}`) return json(integration)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/sync-runs`) {
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/resources`) return json(resources)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/message`) {
        return json({ items: messageRows, next_cursor: null })
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/contact`) {
        const title = url.searchParams.get('title[contains]') ?? url.searchParams.get('title')
        const cursor = url.searchParams.get('cursor')
        if (cursor === 'page-2') {
          return json({
            items: [
              record(
                'c-3',
                { id: 'c-3', title: 'Cara', email: 'cara@example.com', notes: '', active: true, score: 2 },
                'contact',
              ),
            ],
            next_cursor: null,
          })
        }
        const items = title
          ? contactRows.filter((row) => String((row.data as { title: string }).title).includes(title))
          : contactRows
        return json({ items, next_cursor: options?.contactCursor ?? null })
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/contact/c-1`) {
        return json(contactRows[0])
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/contact/c-3`) {
        return json(
          record(
            'c-3',
            { id: 'c-3', title: 'Cara', email: 'cara@example.com', notes: '', active: true, score: 2 },
            'contact',
          ),
        )
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/message/m-1`) {
        return json(messageRows[0])
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )
  return calls
}

async function openDataTab() {
  const mounted = await mountApp(`/integrations/${INTEGRATION_ID}`)
  const dataTab = mounted.wrapper.findAll('button').find((button) => button.text() === 'Data')
  expect(dataTab).toBeTruthy()
  await dataTab!.trigger('click')
  await flushPromises()
  await flushPromises()
  return mounted
}

it('lists the chosen type with the filters sent to the API', async () => {
  const calls = stubBrowser()
  const { wrapper, router } = await openDataTab()

  expect(wrapper.text()).toContain('message')
  expect(wrapper.text()).toContain('2')
  expect(wrapper.text()).toContain('contact')
  expect(wrapper.text()).toContain('3')

  const contact = wrapper.findAll('button').find((button) => button.text().includes('contact'))
  expect(contact).toBeTruthy()
  await contact!.trigger('click')
  await flushPromises()
  await flushPromises()

  const title = wrapper.get('input[name="title"]')
  await title.setValue('Ann')
  const filter = wrapper.findAll('button').find((button) => button.text() === 'Filter')
  await filter!.trigger('click')
  await flushPromises()
  await flushPromises()

  const listCall = [...calls]
    .reverse()
    .find((call) => call.path === `/api/integrations/${INTEGRATION_ID}/records/contact`)
  expect(listCall).toBeTruthy()
  expect(listCall!.search).toContain('title')
  expect(decodeURIComponent(listCall!.search)).toMatch(/title(\[contains\])?=Ann/)

  const table = wrapper.get('[data-records]')
  expect(table.text()).toContain('Ann')
  expect(table.text()).not.toContain('Bob')
  expect(router.currentRoute.value.query.tab).toBe('data')
  expect(router.currentRoute.value.query.type).toBe('contact')
  expect(String(router.currentRoute.value.fullPath)).toContain('title')
})

it('shows a record with HTML as JSON text', async () => {
  stubBrowser()
  const { wrapper } = await openDataTab()

  const contact = wrapper.findAll('button').find((button) => button.text().includes('contact'))
  await contact!.trigger('click')
  await flushPromises()
  await flushPromises()

  const open = wrapper.findAll('button').find((button) => button.text() === 'Open c-1')
  expect(open).toBeTruthy()
  await open!.trigger('click')
  await flushPromises()
  await flushPromises()

  const jsonView = wrapper.get('[data-record-json]')
  expect(jsonView.element.tagName).toBe('PRE')
  expect(jsonView.text()).toContain('<img src=\\"x\\" onerror=\\"alert(1)\\"><b>bold</b>')
  expect(jsonView.text()).toContain('"title": "Ann"')
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.find('b').exists()).toBe(false)
  expect(jsonView.element.querySelector('img')).toBeNull()
  expect(jsonView.element.querySelector('b')).toBeNull()
  expect(jsonView.html()).not.toContain('<img')
  expect(jsonView.html()).toContain('&lt;img')
})

it('loads the next page and searches when the resource supports it', async () => {
  const calls = stubBrowser({ contactCursor: 'page-2' })
  const { wrapper } = await openDataTab()

  expect(wrapper.find('input[name="q"]').exists()).toBe(true)

  const contact = wrapper.findAll('button').find((button) => button.text().includes('contact'))
  await contact!.trigger('click')
  await flushPromises()
  await flushPromises()
  expect(wrapper.find('input[name="q"]').exists()).toBe(false)

  const more = wrapper.findAll('button').find((button) => button.text() === 'Load more')
  expect(more).toBeTruthy()
  await more!.trigger('click')
  await flushPromises()
  await flushPromises()
  expect(wrapper.get('[data-records]').text()).toContain('Cara')
  expect(calls.some((call) => call.search.includes('cursor=page-2'))).toBe(true)

  const open = wrapper.findAll('button').find((button) => button.text() === 'Open c-3')
  expect(open).toBeTruthy()
  await open!.trigger('click')
  await flushPromises()
  await flushPromises()
  expect(wrapper.get('[data-records]').text()).toContain('Cara')
  expect(wrapper.get('[data-record-json]').text()).toContain('"title": "Cara"')
})

it('clears the previous type while the next list loads', async () => {
  let releaseContact: (() => void) | undefined
  const contactGate = new Promise<void>((resolve) => {
    releaseContact = resolve
  })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}`) return json(integration)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/sync-runs`) {
        return json({ items: [], next_cursor: null })
      }
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/resources`) return json(resources)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/message`) {
        return json({ items: messageRows, next_cursor: null })
      }
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/records/contact`) {
        await contactGate
        return json({ items: contactRows, next_cursor: null })
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )

  const { wrapper } = await openDataTab()
  expect(wrapper.get('[data-records]').text()).toContain('Hello')

  const contact = wrapper.findAll('button').find((button) => button.text().includes('contact'))
  await contact!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Loading records…')
  expect(wrapper.find('[data-records]').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('Hello')

  releaseContact!()
  await flushPromises()
  await flushPromises()
  expect(wrapper.get('[data-records]').text()).toContain('Ann')
  expect(wrapper.get('[data-records]').text()).not.toContain('Hello')
})

it('restores the type and filters from the address', async () => {
  const calls = stubBrowser()
  const { wrapper } = await mountApp(
    `/integrations/${INTEGRATION_ID}?tab=data&type=contact&title%5Bcontains%5D=Ann`,
  )
  await flushPromises()
  await flushPromises()

  expect(wrapper.get('[data-records]').text()).toContain('Ann')
  expect(wrapper.get('[data-records]').text()).not.toContain('Bob')
  const listCall = calls.find((call) => call.path === `/api/integrations/${INTEGRATION_ID}/records/contact`)
  expect(decodeURIComponent(listCall!.search)).toMatch(/title(\[contains\])?=Ann/)
})
