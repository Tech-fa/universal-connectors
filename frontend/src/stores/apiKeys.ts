import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { apiSend, asApiError, fetchAll, type ApiRequestError } from '../api/client'
import type { ApiKey, ApiKeyScopes, CreatedApiKey } from '../api/types'
import { useSessionStore } from './session'

export type CreateApiKeyInput = {
  name: string
  scopes: ApiKeyScopes
  expires_at?: string
}

export const useApiKeysStore = defineStore('apiKeys', () => {
  const items = ref<ApiKey[]>([])
  const revealedKey = ref('')
  const loading = ref(false)
  const error = ref<ApiRequestError | null>(null)

  // The next person to sign in on this tab must not see a key that was shown to this one.
  const session = useSessionStore()
  watch(
    () => session.email,
    () => {
      items.value = []
      revealedKey.value = ''
    },
    { flush: 'sync' },
  )

  async function csrf(): Promise<string> {
    await session.ensure()
    return session.csrfToken
  }

  async function loadList(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      items.value = await fetchAll<ApiKey>('/api/keys')
    } catch (caught) {
      error.value = asApiError(caught)
      items.value = []
    } finally {
      loading.value = false
    }
  }

  async function create(input: CreateApiKeyInput): Promise<void> {
    const created = await apiSend<CreatedApiKey>('/api/keys', 'POST', await csrf(), input)
    revealedKey.value = created.key
    await loadList()
  }

  async function revoke(id: string): Promise<void> {
    await apiSend<ApiKey>(`/api/keys/${id}/revoke`, 'POST', await csrf(), {})
    await loadList()
  }

  async function rotate(id: string, graceDays: number): Promise<void> {
    const rotated = await apiSend<CreatedApiKey>(`/api/keys/${id}/rotate`, 'POST', await csrf(), {
      grace_days: graceDays,
    })
    revealedKey.value = rotated.key
    await loadList()
  }

  function dismissRevealed(): void {
    revealedKey.value = ''
  }

  return { items, revealedKey, loading, error, loadList, create, revoke, rotate, dismissRevealed }
})
