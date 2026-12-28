import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createMemoryHistory } from 'vue-router'
import App from '../src/App.vue'
import { createAppRouter } from '../src/router'

export const INTEGRATION_ID = '11111111-1111-4111-8111-111111111111'

export const signedInSession = {
  signed_in: true,
  setup_required: false,
  email: 'admin@example.com',
  csrf_token: 'csrf-token',
}

export const signedOutSession = {
  signed_in: false,
  setup_required: false,
}

export function json(body: unknown, status = 200): Response {
  return Response.json(body, { status })
}

export async function mountApp(path: string): Promise<{
  wrapper: VueWrapper
  router: ReturnType<typeof createAppRouter>
}> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createAppRouter(createMemoryHistory())
  await router.push(path)
  await router.isReady()
  const wrapper = mount(App, { global: { plugins: [pinia, router] } })
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

export async function reloadApp(path: string): Promise<{
  wrapper: VueWrapper
  router: ReturnType<typeof createAppRouter>
}> {
  return mountApp(path)
}
