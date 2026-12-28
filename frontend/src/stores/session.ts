import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { apiSend } from '../api/client'
import type { SessionState } from '../api/types'
import { fetchSession } from '../auth'

export const useSessionStore = defineStore('session', () => {
  const state = ref<SessionState>({ signed_in: false, setup_required: false })
  const loaded = ref(false)

  const signedIn = computed(() => state.value.signed_in)
  const email = computed(() => state.value.email ?? '')
  const csrfToken = computed(() => state.value.csrf_token ?? '')

  async function load(): Promise<SessionState> {
    state.value = await fetchSession()
    loaded.value = true
    return state.value
  }

  async function ensure(): Promise<SessionState> {
    if (!loaded.value) return load()
    return state.value
  }

  async function signOut(): Promise<void> {
    await ensure()
    await apiSend('/api/auth/sign-out', 'POST', csrfToken.value, {})
    state.value = { signed_in: false, setup_required: false }
    loaded.value = true
  }

  return { state, loaded, signedIn, email, csrfToken, load, ensure, signOut }
})
