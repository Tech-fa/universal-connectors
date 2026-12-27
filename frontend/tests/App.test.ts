import { mount } from '@vue/test-utils'
import { afterEach, expect, test, vi } from 'vitest'
import App from '../src/App.vue'
import router from '../src/router'

afterEach(() => {
  vi.unstubAllGlobals()
})

test('the root route shows the product name when signed in', async () => {
  const session = { signed_in: true, setup_required: false }
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json(session)),
  )

  await router.push('/')
  const wrapper = mount(App, { global: { plugins: [router] } })

  expect(wrapper.get('h1').text()).toBe('Universal Connectors')
})
