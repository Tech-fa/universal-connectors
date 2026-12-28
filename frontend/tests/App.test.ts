import { mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, expect, test, vi } from 'vitest'
import App from '../src/App.vue'
import { createAppRouter } from '../src/router'
import { createMemoryHistory } from 'vue-router'

afterEach(() => {
  vi.unstubAllGlobals()
})

test('the root route shows the dashboard when signed in', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/auth/session') {
        return Response.json({
          signed_in: true,
          setup_required: false,
          email: 'admin@example.com',
          csrf_token: 'csrf-token',
        })
      }
      return Response.json({ items: [], next_cursor: null })
    }),
  )

  const router = createAppRouter(createMemoryHistory())
  await router.push('/')
  await router.isReady()
  const wrapper = mount(App, { global: { plugins: [createPinia(), router] } })
  await wrapper.vm.$nextTick()
  await Promise.resolve()
  await wrapper.vm.$nextTick()

  expect(wrapper.get('h1').text()).toBe('Dashboard')
})
