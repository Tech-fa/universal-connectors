import { flushPromises, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { json, mountApp, signedInSession, signedOutSession } from './helpers'

const LINK = 'https://connectors.example/invite#made-up-token'
const me = {
  id: 'me',
  email: 'admin@example.com',
  created_at: '2026-12-01T12:00:00Z',
  is_you: true,
  active_api_keys: 1,
}
const sam = { ...me, id: 'sam', email: 'sam@example.com', is_you: false, active_api_keys: 2 }
const invite = {
  id: 'invite-1',
  email: 'kim@example.com',
  invited_by: 'admin@example.com',
  created_at: '2026-12-01T12:00:00Z',
  expires_at: '2026-12-08T12:00:00Z',
  status: 'pending',
}

type Call = { method: string; path: string; body: unknown; csrf: string | undefined }
type Answers = Record<string, () => Response>

function stubApi(answers: Answers): Call[] {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'http://localhost').pathname
      const method = init?.method ?? 'GET'
      const headers = (init?.headers ?? {}) as Record<string, string>
      if (method !== 'GET') {
        calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null, csrf: headers['X-CSRF-Token'] })
      }
      const answer = answers[`${method} ${path}`]
      if (answer) return answer()
      if (path === '/api/auth/session') return json(signedInSession)
      return json({ items: [], next_cursor: null })
    }),
  )
  return calls
}

function list(...items: unknown[]) {
  return () => json({ items, next_cursor: null })
}

async function click(wrapper: VueWrapper, label: string) {
  const button = wrapper.findAll('button').find((item) => item.text() === label)
  if (!button) throw new Error(`no button ${label}: ${wrapper.text()}`)
  await button.trigger('click')
  await flushPromises()
}

async function submit(wrapper: VueWrapper) {
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}

const error = (code: string, message: string, status: number) => () =>
  json({ error: { code, message, hint: 'Do this.' } }, status)

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('people page', () => {
  it('makes an invite link to copy', async () => {
    const copied: string[] = []
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText: async (text: string) => void copied.push(text) },
    })
    const calls = stubApi({
      'GET /api/people': list(me),
      'GET /api/people/invites': list(invite),
      'POST /api/people/invites': () => json({ ...invite, link: LINK }, 201),
      'DELETE /api/people/invites/invite-1': () => json({ cancelled: true }),
    })
    const { wrapper } = await mountApp('/people')
    expect(wrapper.text()).toContain('The last admin cannot be removed.')
    await wrapper.get('input[name="invite-email"]').setValue('kim@example.com')
    await submit(wrapper)
    expect(calls[0]).toEqual({
      method: 'POST',
      path: '/api/people/invites',
      body: { email: 'kim@example.com' },
      csrf: 'csrf-token',
    })
    expect(wrapper.get('.revealed').text()).toContain(LINK)
    await click(wrapper, 'Copy link')
    expect(copied).toEqual([LINK])

    await click(wrapper, 'Cancel invite')
    expect(calls[1]).toMatchObject({ method: 'DELETE', path: '/api/people/invites/invite-1' })
    expect(wrapper.find('.revealed').exists()).toBe(false)
  })

  it('says what happens to API keys before a person is removed', async () => {
    let people = [me, sam]
    const calls = stubApi({
      'GET /api/people': () => list(...people)(),
      'DELETE /api/people/sam': () => {
        people = [me]
        return json({ removed: true, stopped_api_keys: 3 })
      },
    })
    const { wrapper } = await mountApp('/people')
    document.body.appendChild(wrapper.element.parentElement!) // only an attached element takes focus
    people = [me, { ...sam, active_api_keys: 3 }]
    await wrapper.findAll('table.people button')[1].trigger('click')
    await flushPromises()
    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.text()).toContain('Remove sam@example.com?')
    expect(dialog.text()).toContain('3 API keys that they made stop working at once.')
    expect(calls).toEqual([])

    expect(document.activeElement).toBe(dialog.element)

    await click(wrapper, 'Cancel')
    expect(document.activeElement?.textContent?.trim()).toBe('Remove')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(calls).toEqual([])

    await wrapper.findAll('table.people button')[1].trigger('click')
    await flushPromises()
    await click(wrapper, 'Remove person')
    expect(calls).toMatchObject([{ method: 'DELETE', path: '/api/people/sam', csrf: 'csrf-token' }])
    expect(wrapper.text()).not.toContain('sam@example.com')
  })

  it('does not ask with an old number of API keys', async () => {
    let answer = list(me, { ...sam, active_api_keys: 0 })
    stubApi({ 'GET /api/people': () => answer() })
    const { wrapper } = await mountApp('/people')
    answer = error('internal_error', 'The server could not complete the call.', 500)
    await wrapper.findAll('table.people button')[1].trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('The server could not complete the call.')
  })

  it('shows the current list when someone else removed the person already', async () => {
    let people = [me, sam]
    stubApi({
      'GET /api/people': () => list(...people)(),
      'DELETE /api/people/sam': () => {
        people = [me]
        return error('person_not_found', 'Person not found.', 404)()
      },
    })
    const { wrapper } = await mountApp('/people')
    await wrapper.findAll('table.people button')[1].trigger('click')
    await flushPromises()
    await click(wrapper, 'Remove person')
    expect(wrapper.text()).toContain('Person not found.')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('sam@example.com')
  })

  it('goes to sign-in after removing your own account', async () => {
    let session: object = signedInSession
    stubApi({
      'GET /api/auth/session': () => json(session),
      'GET /api/people': list(me, sam),
      'DELETE /api/people/me': () => {
        session = signedOutSession
        return json({ removed: true, stopped_api_keys: 1 })
      },
    })
    const { wrapper, router } = await mountApp('/people')
    await wrapper.findAll('table.people button')[0].trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="dialog"]').text()).toContain('1 API key that you made stops working at once.')
    await click(wrapper, 'Remove my account')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/sign-in')
  })
})

describe('invite page', () => {
  it('lets the invited person choose a password', async () => {
    let session: object = signedOutSession
    const calls = stubApi({
      'GET /api/auth/session': () => json(session),
      'POST /api/auth/invite': () => json({ email: 'kim@example.com', expires_at: invite.expires_at }),
      'POST /api/auth/accept-invite': () => {
        session = { ...signedInSession, email: 'kim@example.com' }
        return json({ email: 'kim@example.com', csrf_token: 'c' })
      },
    })
    const { wrapper, router } = await mountApp('/invite#made-up-token')
    expect(calls[0].body).toEqual({ token: 'made-up-token' })
    expect(wrapper.text()).toContain('kim@example.com')

    await wrapper.get('input[name="password"]').setValue('one')
    await wrapper.get('input[name="password-again"]').setValue('two')
    expect(wrapper.text()).toContain('not the same')
    await submit(wrapper)
    expect(calls).toHaveLength(1)

    await wrapper.get('input[name="password-again"]').setValue('one')
    await submit(wrapper)
    expect(calls[1].body).toEqual({ token: 'made-up-token', password: 'one' })
    expect(router.currentRoute.value.fullPath).toBe('/')
    expect(wrapper.get('.signed-in').text()).toBe('kim@example.com')
  })

  it('refuses a link that does not work', async () => {
    stubApi({
      'GET /api/auth/session': () => json(signedOutSession),
      'POST /api/auth/invite': error('invalid_invite', 'The invite link does not work.', 400),
    })
    const { wrapper } = await mountApp('/invite')
    expect(wrapper.text()).toContain('The invite link does not work.')
    expect(wrapper.find('form').exists()).toBe(false)
  })

  it('asks a signed-in person to sign out first', async () => {
    let session: object = signedInSession
    stubApi({
      'GET /api/auth/session': () => json(session),
      'POST /api/auth/invite': () => json({ email: 'kim@example.com', expires_at: invite.expires_at }),
      'POST /api/auth/sign-out': () => {
        session = signedOutSession
        return json({ signed_out: true })
      },
    })
    const { wrapper } = await mountApp('/invite#made-up-token')
    expect(wrapper.text()).toContain('you are signed in as admin@example.com')
    expect(wrapper.find('form').exists()).toBe(false)
    await click(wrapper, 'Sign out')
    expect(wrapper.find('input[name="password"]').exists()).toBe(true)
  })
})

describe('account page', () => {
  it('changes the password', async () => {
    let answer = error('invalid_credentials', 'The current password is not correct.', 401)
    const calls = stubApi({ 'POST /api/auth/password': () => answer() })
    const { wrapper } = await mountApp('/account')
    await wrapper.get('input[name="current-password"]').setValue('old')
    await wrapper.get('input[name="new-password"]').setValue('new')
    await wrapper.get('input[name="new-password-again"]').setValue('other')
    await submit(wrapper)
    expect(calls).toEqual([])
    await wrapper.get('input[name="new-password-again"]').setValue('new')
    await submit(wrapper)
    expect(wrapper.text()).toContain('The current password is not correct.')

    answer = () => json({ changed: true, ended_sessions: 2 })
    await submit(wrapper)
    expect(calls[1]).toMatchObject({ body: { current_password: 'old', new_password: 'new' }, csrf: 'csrf-token' })
    expect(wrapper.text()).toContain('Password changed. 2 other sessions were signed out.')
    expect(wrapper.get<HTMLInputElement>('input[name="current-password"]').element.value).toBe('')
  })
})

describe('an ended session', () => {
  it('uses the new session after signing in again, without a reload', async () => {
    let session: object = signedInSession
    const calls = stubApi({
      'GET /api/auth/session': () => json(session),
      'GET /api/people': list(me),
      'POST /api/people/invites': error('conflict', 'x', 409),
      'POST /api/auth/sign-in': () => {
        session = { ...signedInSession, email: 'sam@example.com', csrf_token: 'new-token' }
        return json({ email: 'sam@example.com', csrf_token: 'new-token' })
      },
    })
    const { wrapper, router } = await mountApp('/')
    session = signedOutSession
    await router.push('/people')
    expect(router.currentRoute.value.path).toBe('/sign-in')
    await flushPromises()
    await submit(wrapper)
    expect(wrapper.get('.signed-in').text()).toBe('sam@example.com')

    await router.push('/people')
    await flushPromises()
    await wrapper.get('input[name="invite-email"]').setValue('kim@example.com')
    await submit(wrapper)
    expect(calls.at(-1)?.csrf).toBe('new-token')
  })

  it('does not show a new API key to the next person on this tab', async () => {
    let session: object = signedInSession
    stubApi({
      'GET /api/auth/session': () => json(session),
      'POST /api/keys': () => json({ id: 'k', key: 'made-up-full-key' }, 201),
      'POST /api/auth/sign-in': () => {
        session = { ...signedInSession, email: 'sam@example.com' }
        return json({})
      },
    })
    const { wrapper, router } = await mountApp('/keys')
    await wrapper.get('input[name="name"]').setValue('bot')
    await submit(wrapper)
    expect(wrapper.text()).toContain('made-up-full-key')

    session = signedOutSession
    await router.push('/activity')
    expect(router.currentRoute.value.path).toBe('/sign-in')
    await flushPromises()
    await submit(wrapper)
    await router.push('/keys')
    await flushPromises()
    expect(wrapper.get('.signed-in').text()).toBe('sam@example.com')
    expect(wrapper.text()).not.toContain('made-up-full-key')
  })

  it('says that you are signed out, and not that an API key is missing', async () => {
    stubApi({ 'GET /api/people': error('invalid_api_key', 'The API key is missing or not valid.', 401) })
    const { wrapper } = await mountApp('/people')
    expect(wrapper.text()).toContain('You are signed out.')
    expect(wrapper.text()).not.toContain('API key is missing')
  })
})
