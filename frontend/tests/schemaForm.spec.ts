import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import SchemaForm from '../src/components/SchemaForm.vue'
import { INTEGRATION_ID, json, mountApp, signedInSession } from './helpers'

const demoSchema = {
  properties: {
    account_name: {
      type: 'string',
      title: 'Account name',
      'x-ui': {
        label: 'Account name',
        help: 'Shown in the catalogue. See [docs](https://example.com/demo).',
        type: 'text',
        required: true,
        secret: false,
        step: 'account',
        pattern: '^[A-Za-z0-9_-]+$',
        min: 1,
        max: 64,
      },
    },
    api_token: {
      type: 'string',
      title: 'API token',
      'x-ui': {
        label: 'API token',
        help: 'Stored as a secret. See [token help](https://example.com/demo/token).',
        type: 'secret',
        required: true,
        secret: true,
        step: 'account',
      },
    },
    notes: {
      type: 'string',
      default: '',
      'x-ui': {
        label: 'Notes',
        help: 'Optional notes in **markdown**.',
        type: 'textarea',
        required: false,
        secret: false,
        step: 'options',
        default: '',
      },
    },
    page_size: {
      type: 'integer',
      default: 25,
      'x-ui': {
        label: 'Page size',
        help: 'How many records to fetch per page.',
        type: 'number',
        required: false,
        secret: false,
        step: 'options',
        default: 25,
        min: 1,
        max: 100,
      },
    },
    enabled: {
      type: 'boolean',
      default: true,
      'x-ui': {
        label: 'Enabled',
        help: 'Turn sync on or off.',
        type: 'boolean',
        required: false,
        secret: false,
        step: 'options',
        default: true,
      },
    },
    region: {
      type: 'string',
      'x-ui': {
        label: 'Region',
        help: 'Choose one region.',
        type: 'select',
        required: true,
        secret: false,
        step: 'options',
        options: ['us', 'eu'],
      },
    },
    labels: {
      type: 'array',
      'x-ui': {
        label: 'Labels',
        help: 'Choose one or more labels.',
        type: 'multi-select',
        required: false,
        secret: false,
        step: 'options',
        default: [],
        options: ['alpha', 'beta'],
      },
    },
    start_date: {
      type: 'string',
      default: null,
      'x-ui': {
        label: 'Start date',
        help: 'First day to sync.',
        type: 'date',
        required: false,
        secret: false,
        step: 'options',
        default: null,
      },
    },
    mapping_file: {
      type: 'string',
      default: null,
      'x-ui': {
        label: 'Mapping file',
        help: 'Upload a JSON mapping file.',
        type: 'json-file',
        required: false,
        secret: false,
        step: 'options',
        default: null,
      },
    },
  },
  required: ['account_name', 'api_token', 'region'],
  type: 'object',
  'x-ui': {
    steps: [
      { id: 'account', title: 'Account' },
      { id: 'options', title: 'Options' },
    ],
  },
}

const oauthSchema = {
  properties: {
    client_id: {
      type: 'string',
      'x-ui': {
        label: 'Client id',
        help: 'OAuth client id from the provider console.',
        type: 'text',
        required: true,
        secret: false,
      },
    },
    client_secret: {
      type: 'string',
      'x-ui': {
        label: 'Client secret',
        help: 'OAuth client secret from the provider console.',
        type: 'secret',
        required: true,
        secret: true,
      },
    },
  },
  required: ['client_id', 'client_secret'],
  type: 'object',
  'x-ui': {
    redirect_url: 'https://connectors.example/api/oauth/callback',
  },
}

function mountForm(
  props: Record<string, unknown> = {},
): ReturnType<typeof mount> {
  return mount(SchemaForm, {
    props: {
      schema: demoSchema,
      modelValue: {},
      ...props,
    },
  })
}

async function openStep(wrapper: ReturnType<typeof mount>, title: string): Promise<void> {
  const tab = wrapper.findAll('button').find((button) => button.text() === title)
  expect(tab, title).toBeTruthy()
  await tab!.trigger('click')
  await flushPromises()
}

function fieldControl(wrapper: ReturnType<typeof mount>, name: string) {
  return wrapper.get(`#field-${name}`)
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('schema form', () => {
  it('AC-1 draws every demo field type with its control, label, help and default', async () => {
    const wrapper = mountForm()

    const account = fieldControl(wrapper, 'account_name')
    expect(account.element.tagName).toBe('INPUT')
    expect(account.attributes('type')).toBe('text')
    expect(wrapper.get('label[for="field-account_name"]').text()).toContain('Account name')
    expect(wrapper.get('#help-account_name').text()).toContain('Shown in the catalogue.')
    const docs = wrapper.get('#help-account_name a')
    expect(docs.attributes('href')).toBe('https://example.com/demo')
    expect(docs.attributes('target')).toBe('_blank')
    expect((account.element as HTMLInputElement).value).toBe('')

    const secret = fieldControl(wrapper, 'api_token')
    expect(secret.element.tagName).toBe('INPUT')
    expect(secret.attributes('type')).toBe('password')
    expect(wrapper.get('label[for="field-api_token"]').text()).toContain('API token')
    expect(wrapper.get('#help-api_token').text()).toContain('Stored as a secret.')
    expect((secret.element as HTMLInputElement).value).toBe('')

    await openStep(wrapper, 'Options')

    const notes = fieldControl(wrapper, 'notes')
    expect(notes.element.tagName).toBe('TEXTAREA')
    expect(wrapper.get('label[for="field-notes"]').text()).toContain('Notes')
    expect(wrapper.get('#help-notes').html()).toContain('<strong>markdown</strong>')
    expect((notes.element as HTMLTextAreaElement).value).toBe('')

    const pageSize = fieldControl(wrapper, 'page_size')
    expect(pageSize.attributes('type')).toBe('number')
    expect(wrapper.get('label[for="field-page_size"]').text()).toContain('Page size')
    expect(wrapper.get('#help-page_size').text()).toContain('How many records to fetch per page.')
    expect((pageSize.element as HTMLInputElement).value).toBe('25')

    const enabled = fieldControl(wrapper, 'enabled')
    expect(enabled.attributes('type')).toBe('checkbox')
    expect(wrapper.get('label[for="field-enabled"]').text()).toContain('Enabled')
    expect(wrapper.get('#help-enabled').text()).toContain('Turn sync on or off.')
    expect((enabled.element as HTMLInputElement).checked).toBe(true)

    const region = fieldControl(wrapper, 'region')
    expect(region.element.tagName).toBe('SELECT')
    expect(wrapper.get('label[for="field-region"]').text()).toContain('Region')
    expect(wrapper.get('#help-region').text()).toContain('Choose one region.')
    expect((region.element as HTMLSelectElement).value).toBe('')
    expect(region.findAll('option').map((option) => option.attributes('value'))).toEqual(['', 'us', 'eu'])

    expect(wrapper.get('#help-labels').text()).toContain('Choose one or more labels.')
    expect(wrapper.get('fieldset#field-labels legend').text()).toContain('Labels')
    const labelBoxes = wrapper.get('#field-labels').findAll('input[type="checkbox"]')
    expect(labelBoxes).toHaveLength(2)
    expect(labelBoxes.every((box) => !(box.element as HTMLInputElement).checked)).toBe(true)

    const startDate = fieldControl(wrapper, 'start_date')
    expect(startDate.attributes('type')).toBe('date')
    expect(wrapper.get('label[for="field-start_date"]').text()).toContain('Start date')
    expect(wrapper.get('#help-start_date').text()).toContain('First day to sync.')
    expect((startDate.element as HTMLInputElement).value).toBe('')

    const mapping = fieldControl(wrapper, 'mapping_file')
    expect(mapping.attributes('type')).toBe('file')
    expect(wrapper.get('label[for="field-mapping_file"]').text()).toContain('Mapping file')
    expect(wrapper.get('#help-mapping_file').text()).toContain('Upload a JSON mapping file.')
    expect(wrapper.find('#file-name-mapping_file').exists()).toBe(false)
  })

  it('AC-2 shows each invalid value and server error on its own field for screen readers', async () => {
    const wrapper = mountForm({
      errors: { api_token: 'The demo provider rejected api_token.' },
    })

    await fieldControl(wrapper, 'account_name').setValue('not valid!')
    await fieldControl(wrapper, 'api_token').setValue('token-value')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const nameError = wrapper.get('#error-account_name')
    expect(nameError.text().length).toBeGreaterThan(0)
    expect(fieldControl(wrapper, 'account_name').attributes('aria-invalid')).toBe('true')
    expect(fieldControl(wrapper, 'account_name').attributes('aria-describedby')).toContain(
      'error-account_name',
    )
    expect(nameError.attributes('id')).toBe('error-account_name')

    const tokenError = wrapper.get('#error-api_token')
    expect(tokenError.text()).toContain('The demo provider rejected api_token.')
    expect(fieldControl(wrapper, 'api_token').attributes('aria-describedby')).toContain('error-api_token')
    expect(fieldControl(wrapper, 'api_token').attributes('aria-invalid')).toBe('true')
  })

  it('opens the step that holds a server error for a field on another step', async () => {
    const wrapper = mountForm({
      errors: { region: 'Choose one of the listed options.' },
    })
    await flushPromises()
    expect(wrapper.get('#error-region').text()).toContain('Choose one of the listed options.')
    expect(wrapper.find('#field-region').exists()).toBe(true)
  })

  it('AC-3 shows a saved secret as set and omits it from the save payload until Replace', async () => {
    const wrapper = mountForm({
      modelValue: {
        account_name: 'acme',
        api_token: { set: true, last4: 'alue' },
        region: 'us',
        notes: '',
        page_size: 25,
        enabled: true,
        labels: [],
        start_date: null,
        mapping_file: null,
      },
    })

    expect(wrapper.text()).toContain('Set')
    expect(wrapper.text()).toContain('alue')
    expect(wrapper.find('#field-api_token').exists()).toBe(false)
    const replace = wrapper.findAll('button').find((button) => button.text() === 'Replace')
    expect(replace).toBeTruthy()

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const saved = wrapper.emitted('save')
    expect(saved).toBeTruthy()
    const payload = saved![0][0] as { draft: boolean; settings: Record<string, unknown> }
    expect(payload.draft).toBe(false)
    expect(Object.prototype.hasOwnProperty.call(payload.settings, 'api_token')).toBe(false)
    expect(payload.settings.account_name).toBe('acme')
  })

  it('reads a JSON file in the browser and shows only the file name', async () => {
    const wrapper = mountForm()
    await openStep(wrapper, 'Options')
    const file = new File(['{"kind":"map"}'], 'mapping.json', { type: 'application/json' })
    const input = fieldControl(wrapper, 'mapping_file')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await flushPromises()
    expect(wrapper.get('#file-name-mapping_file').text()).toBe('mapping.json')
    expect(wrapper.text()).not.toContain('{"kind":"map"}')
  })

  it('shows a saved JSON file without the JSON itself', async () => {
    const wrapper = mountForm({
      modelValue: {
        account_name: 'acme',
        api_token: { set: true, last4: 'alue' },
        region: 'us',
        mapping_file: '{"kind":"map"}',
      },
    })
    await openStep(wrapper, 'Options')
    expect(wrapper.get('#file-name-mapping_file').text()).toBe('Saved file')
    expect(wrapper.text()).not.toContain('{"kind":"map"}')
  })

  it('shows the OAuth redirect address with Copy and a Connect button', async () => {
    const writeText = vi.fn(async () => undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const wrapper = mount(SchemaForm, {
      props: {
        schema: oauthSchema,
        modelValue: { client_id: 'abc', client_secret: 'secret-value' },
        oauth: true,
        redirectUrl: 'https://connectors.example/api/oauth/callback',
      },
    })
    expect(wrapper.text()).toContain('https://connectors.example/api/oauth/callback')
    const copy = wrapper.findAll('button').find((button) => button.text() === 'Copy')
    expect(copy).toBeTruthy()
    await copy!.trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('https://connectors.example/api/oauth/callback')
    expect(wrapper.findAll('button').some((button) => button.text() === 'Connect')).toBe(true)
  })
})

describe('integration form page', () => {
  it('saves a draft and keeps a saved secret when Replace is not used', async () => {
    const calls: { method: string; path: string; body: unknown }[] = []
    const connector = {
      slug: 'demo',
      name: 'Demo',
      description: 'Fake connector used by tests.',
      icon: 'demo',
      form_schema: demoSchema,
      resources: ['message'],
      oauth: false,
    }
    const integration = {
      id: INTEGRATION_ID,
      connector_slug: 'demo',
      name: 'Demo account',
      status: 'active',
      settings: {
        account_name: 'acme',
        api_token: { set: true, last4: 'alue' },
        region: 'us',
        notes: '',
        page_size: 25,
        enabled: true,
        labels: [],
      },
      created_at: '2026-12-01T12:00:00Z',
      updated_at: '2026-12-01T12:00:00Z',
      last_sync_at: null,
      last_error: null,
      last_error_hint: null,
      last_test: { ok: true },
    }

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
          return json(integration)
        }
        if (url.pathname === `/api/integrations/${INTEGRATION_ID}` && method === 'PATCH') {
          return json(integration)
        }
        if (url.pathname === '/api/connectors/demo') return json(connector)
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}/edit`)
    expect(wrapper.get('h1').text()).toBe('Edit integration')
    expect(wrapper.text()).toContain('Set')

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await flushPromises()

    const patch = calls.find((call) => call.method === 'PATCH')
    expect(patch).toBeTruthy()
    const settings = (patch!.body as { settings: Record<string, unknown> }).settings
    expect(Object.prototype.hasOwnProperty.call(settings, 'api_token')).toBe(false)
  })

  it('puts a validation_failed server error on its field', async () => {
    const connector = {
      slug: 'demo',
      name: 'Demo',
      description: 'Fake connector used by tests.',
      icon: 'demo',
      form_schema: demoSchema,
      resources: ['message'],
      oauth: false,
    }

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), 'http://localhost')
        const method = (init?.method ?? 'GET').toUpperCase()
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/connectors/demo') return json(connector)
        if (url.pathname === '/api/integrations' && method === 'POST') {
          return json(
            {
              error: {
                code: 'validation_failed',
                message: 'Some fields are invalid.',
                hint: 'Correct the fields and try again.',
                details: [{ field: 'account_name', message: 'This field is required.' }],
                request_id: 'req-1',
              },
            },
            422,
          )
        }
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )

    const { wrapper } = await mountApp('/connectors/demo/start')
    await wrapper.get('#field-account_name').setValue('acme')
    await wrapper.get('#field-api_token').setValue('token-value')
    const options = wrapper.findAll('button').find((button) => button.text() === 'Options')
    await options!.trigger('click')
    await wrapper.get('#field-region').setValue('us')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await flushPromises()

    expect(wrapper.get('#error-account_name').text()).toContain('This field is required.')
    expect(wrapper.get('#field-account_name').attributes('aria-describedby')).toContain(
      'error-account_name',
    )
  })

  it('asks before leaving with unsaved changes', async () => {
    const connector = {
      slug: 'demo',
      name: 'Demo',
      description: 'Fake connector used by tests.',
      icon: 'demo',
      form_schema: demoSchema,
      resources: ['message'],
      oauth: false,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), 'http://localhost')
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/connectors/demo') return json(connector)
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { wrapper, router } = await mountApp('/connectors/demo/start')
    await wrapper.get('#field-account_name').setValue('changed')
    await router.push('/connectors')
    await flushPromises()
    expect(confirm).toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/connectors/demo/start')
  })

  it('asks before leaving after a name change, even if a schema field is put back', async () => {
    const connector = {
      slug: 'demo',
      name: 'Demo',
      description: 'Fake connector used by tests.',
      icon: 'demo',
      form_schema: demoSchema,
      resources: ['message'],
      oauth: false,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), 'http://localhost')
        if (url.pathname === '/api/auth/session') return json(signedInSession)
        if (url.pathname === '/api/connectors/demo') return json(connector)
        return json({ error: { code: 'not_found', message: 'No such path.', hint: '' } }, 404)
      }),
    )
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { wrapper, router } = await mountApp('/connectors/demo/start')
    await wrapper.get('input[name="integration-name"]').setValue('Renamed demo')
    await wrapper.get('#field-account_name').setValue('changed')
    await wrapper.get('#field-account_name').setValue('')
    await router.push('/connectors')
    await flushPromises()
    expect(confirm).toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/connectors/demo/start')
  })
})
