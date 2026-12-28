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

const integration = {
  id: INTEGRATION_ID,
  connector_slug: 'demo',
  name: 'Demo account',
  status: 'error',
  settings: {},
  created_at: '2026-12-01T12:00:00Z',
  updated_at: '2026-12-01T12:00:00Z',
  last_sync_at: null,
  last_error: 'temporary demo failure',
  last_error_hint: 'Correct the integration, then wait for the next scheduled run or sync now.',
  last_test: { ok: true },
}

const failedRun = {
  id: 'run-failed',
  job_type: 'demo.incremental',
  resource: 'message',
  mode: 'incremental',
  status: 'failed',
  attempt: 1,
  started_at: '2026-12-02T12:00:00Z',
  ended_at: '2026-12-02T12:01:00Z',
  records_added: 3,
  records_updated: 2,
  records_deleted: 1,
  error: 'temporary demo failure',
  hint: 'Correct the integration, then wait for the next scheduled run or sync now.',
  created_at: '2026-12-02T12:00:00Z',
}

const succeededRun = {
  ...failedRun,
  id: 'run-ok',
  status: 'succeeded',
  records_added: 8,
  records_updated: 0,
  records_deleted: 0,
  error: null,
  hint: null,
}

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubActivity(options?: { errorsOnlyRuns?: boolean }) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/auth/session') return json(signedInSession)
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}`) return json(integration)
      if (url.pathname === '/api/connectors/demo') return json(connector)
      if (url.pathname === `/demo-integration/${INTEGRATION_ID}/openapi.json`) return json({ paths: {} })
      if (url.pathname === `/api/integrations/${INTEGRATION_ID}/activity`) {
        const kind = url.searchParams.get('kind')
        const errors = url.searchParams.get('errors') === 'true'
        if (kind === 'status') {
          const items = [
            {
              id: 'status-error',
              old_status: 'active',
              new_status: 'error',
              reason: 'The connection test failed.',
              fix_hint: 'Correct the saved settings and run the test again.',
              changed_at: '2026-12-02T11:00:00Z',
            },
            {
              id: 'status-active',
              old_status: null,
              new_status: 'active',
              reason: 'The connection test passed.',
              fix_hint: 'Use the integration.',
              changed_at: '2026-12-01T12:00:00Z',
            },
          ]
          return json({
            items: errors ? items.filter((item) => item.new_status === 'error') : items,
            next_cursor: null,
          })
        }
        if (kind === 'runs') {
          const items = errors || options?.errorsOnlyRuns ? [failedRun] : [failedRun, succeededRun]
          return json({ items, next_cursor: null })
        }
        if (kind === 'calls') {
          const items = [
            {
              id: 'call-fail',
              time: '2026-12-02T12:02:00Z',
              key_id: null,
              integration_id: INTEGRATION_ID,
              method: 'GET',
              path: `/demo-integration/${INTEGRATION_ID}/ping`,
              status: 500,
              duration_ms: 12,
              request_id: 'req-fail',
            },
            {
              id: 'call-ok',
              time: '2026-12-02T12:01:00Z',
              key_id: null,
              integration_id: INTEGRATION_ID,
              method: 'GET',
              path: `/demo-integration/${INTEGRATION_ID}/ok`,
              status: 200,
              duration_ms: 4,
              request_id: 'req-ok',
            },
          ]
          return json({
            items: errors ? items.filter((item) => item.status >= 400) : items,
            next_cursor: null,
          })
        }
      }
      return json({ error: { code: 'not_found', message: 'No such path.', hint: 'Check the path.' } }, 404)
    }),
  )
}

it('shows a failed run with its counts, error and hint', async () => {
  stubActivity()
  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  const runsTab = wrapper.findAll('button').find((button) => button.text() === 'Sync runs')
  await runsTab!.trigger('click')
  await flushPromises()
  const runs = wrapper.get('#panel-runs').text()
  expect(runs).toContain('3')
  expect(runs).toContain('2')
  expect(runs).toContain('1')
  expect(runs).toContain('temporary demo failure')
  expect(runs).toContain('Correct the integration, then wait for the next scheduled run or sync now.')
})

it('shows status history, API calls, and the errors-only filter', async () => {
  stubActivity()
  const { wrapper } = await mountApp(`/integrations/${INTEGRATION_ID}`)
  expect(wrapper.text()).toContain('The connection test failed.')
  expect(wrapper.text()).toContain('Correct the saved settings and run the test again.')

  const apiTab = wrapper.findAll('button').find((button) => button.text() === 'API')
  await apiTab!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain(`/demo-integration/${INTEGRATION_ID}/ping`)
  expect(wrapper.text()).toContain('500')

  const filter = wrapper.get('#panel-api input[name="errors-only"]')
  await filter.setValue(true)
  await flushPromises()
  expect(wrapper.get('#panel-api').text()).toContain(`/demo-integration/${INTEGRATION_ID}/ping`)
  expect(wrapper.get('#panel-api').text()).not.toContain(`/demo-integration/${INTEGRATION_ID}/ok`)
})
