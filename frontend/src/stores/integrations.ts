import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { apiGet, apiSend, asApiError, fetchAll, type ApiRequestError } from '../api/client'
import type { Integration, SyncRun } from '../api/types'
import { INTEGRATION_STATUSES } from '../status'
import { useSessionStore } from './session'

export const useIntegrationsStore = defineStore('integrations', () => {
  const items = ref<Integration[]>([])
  const current = ref<Integration | null>(null)
  const runs = ref<SyncRun[]>([])
  const loading = ref(false)
  const error = ref<ApiRequestError | null>(null)

  const counts = computed(() => {
    const next: Record<string, number> = {}
    for (const status of INTEGRATION_STATUSES) next[status] = 0
    for (const item of items.value) {
      next[item.status] = (next[item.status] ?? 0) + 1
    }
    return next
  })

  const recentErrors = computed(() =>
    items.value.filter((item) => item.status === 'error' || Boolean(item.last_error)),
  )

  async function loadList(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      items.value = await fetchAll<Integration>('/api/integrations')
    } catch (caught) {
      error.value = asApiError(caught)
      items.value = []
    } finally {
      loading.value = false
    }
  }

  async function loadOne(id: string): Promise<void> {
    loading.value = true
    error.value = null
    try {
      current.value = await apiGet<Integration>(`/api/integrations/${id}`)
    } catch (caught) {
      error.value = asApiError(caught)
      current.value = null
    } finally {
      loading.value = false
    }
  }

  async function loadRuns(id: string): Promise<void> {
    try {
      runs.value = await fetchAll<SyncRun>(`/api/integrations/${id}/sync-runs`)
    } catch (caught) {
      error.value = asApiError(caught)
      runs.value = []
    }
  }

  async function csrf(): Promise<string> {
    const session = useSessionStore()
    await session.ensure()
    return session.csrfToken
  }

  async function create(body: {
    connector_slug: string
    settings: Record<string, unknown>
    name?: string
    draft?: boolean
  }): Promise<Integration> {
    current.value = await apiSend<Integration>('/api/integrations', 'POST', await csrf(), body)
    return current.value
  }

  async function update(
    id: string,
    body: {
      settings?: Record<string, unknown>
      name?: string
      draft?: boolean
    },
  ): Promise<Integration> {
    current.value = await apiSend<Integration>(`/api/integrations/${id}`, 'PATCH', await csrf(), body)
    replaceCurrent()
    return current.value
  }

  async function pause(id: string): Promise<void> {
    current.value = await apiSend<Integration>(`/api/integrations/${id}/pause`, 'POST', await csrf(), {})
    replaceCurrent()
  }

  async function resume(id: string): Promise<void> {
    current.value = await apiSend<Integration>(`/api/integrations/${id}/resume`, 'POST', await csrf(), {})
    replaceCurrent()
  }

  async function test(id: string): Promise<void> {
    await apiSend(`/api/integrations/${id}/test`, 'POST', await csrf(), {})
    await loadOne(id)
  }

  async function syncNow(id: string, resource: string): Promise<void> {
    await apiSend(`/api/integrations/${id}/sync`, 'POST', await csrf(), {
      resource,
      mode: 'incremental',
    })
    await loadOne(id)
    await loadRuns(id)
  }

  async function connect(id: string): Promise<string> {
    const started = await apiSend<{ authorization_url: string }>(
      `/api/integrations/${id}/connect`,
      'POST',
      await csrf(),
      {},
    )
    return started.authorization_url
  }

  async function remove(id: string): Promise<void> {
    await apiSend(`/api/integrations/${id}`, 'DELETE', await csrf())
    items.value = items.value.filter((item) => item.id !== id)
    if (current.value?.id === id) current.value = null
  }

  function replaceCurrent(): void {
    if (!current.value) return
    items.value = items.value.map((item) => (item.id === current.value?.id ? current.value : item))
  }

  return {
    items,
    current,
    runs,
    loading,
    error,
    counts,
    recentErrors,
    loadList,
    loadOne,
    loadRuns,
    create,
    update,
    pause,
    resume,
    test,
    syncNow,
    connect,
    remove,
  }
})
