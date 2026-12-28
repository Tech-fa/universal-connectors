import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import ActivityView from '../src/views/ActivityView.vue'

const INTEGRATION_ID = '3f0c2a52-6f0e-4d0c-9d43-0c6f4a1b2c3d'
const CALLS = [
  {
    id: 'call-1',
    time: '2026-12-20T08:30:00Z',
    key_id: 'key-1',
    integration_id: INTEGRATION_ID,
    method: 'GET',
    path: `/demo-integration/${INTEGRATION_ID}/ping`,
    status: 200,
    duration_ms: 12,
    request_id: 'req-1',
  },
  {
    id: 'call-2',
    time: '2026-12-20T08:29:00Z',
    key_id: null,
    integration_id: null,
    method: 'POST',
    path: '/api/keys',
    status: 401,
    duration_ms: 3,
    request_id: 'req-2',
  },
]

afterEach(() => {
  vi.unstubAllGlobals()
})

it('shows the calls and sends the key, integration and status filters', async () => {
  const logUrls: URL[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname === '/api/keys') {
        return Response.json({
          items: [{ id: 'key-1', name: 'ci-bot', prefix: 'abcd1234' }],
          next_cursor: null,
        })
      }
      logUrls.push(url)
      if (url.searchParams.get('status') === 'abc') {
        return Response.json(
          {
            error: {
              code: 'validation_failed',
              message: 'The request is not valid.',
              hint: 'Enter a status from 100 to 599.',
              details: null,
              request_id: 'req-422',
            },
          },
          { status: 422 },
        )
      }
      return Response.json({ items: url.searchParams.has('status') ? [CALLS[0]] : CALLS })
    }),
  )

  const wrapper = mount(ActivityView)
  await flushPromises()

  const rows = wrapper.findAll('tbody tr')
  expect(rows).toHaveLength(2)
  for (const text of ['ci-bot (abcd1234)', INTEGRATION_ID, 'GET', '/ping', '200', '12 ms', 'req-1']) {
    expect(rows[0].text()).toContain(text)
  }
  expect([...logUrls[0].searchParams.keys()]).toEqual(['limit'])

  await wrapper.get('select[name="key"]').setValue('key-1')
  await wrapper.get('input[name="integration"]').setValue(INTEGRATION_ID)
  await wrapper.get('input[name="status"]').setValue('200')
  await wrapper.get('form').trigger('submit')
  await flushPromises()

  const sent = logUrls[1].searchParams
  expect(sent.get('key_id')).toBe('key-1')
  expect(sent.get('integration_id')).toBe(INTEGRATION_ID)
  expect(sent.get('status')).toBe('200')
  expect(wrapper.findAll('tbody tr')).toHaveLength(1)

  await wrapper.get('input[name="status"]').setValue('abc')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('The request is not valid.')
  expect(wrapper.get('[role="alert"]').text()).toContain('Enter a status from 100 to 599.')
})
