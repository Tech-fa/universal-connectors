import { mount } from '@vue/test-utils'
import { expect, test } from 'vitest'
import App from '../src/App.vue'
import router from '../src/router'

test('the root route shows the product name', async () => {
  await router.push('/')
  const wrapper = mount(App, { global: { plugins: [router] } })

  expect(wrapper.get('h1').text()).toBe('Universal Connectors')
})
