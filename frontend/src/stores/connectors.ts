import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiGet, asApiError, fetchAll, type ApiRequestError } from '../api/client'
import type { Connector } from '../api/types'

export const useConnectorsStore = defineStore('connectors', () => {
  const items = ref<Connector[]>([])
  const current = ref<Connector | null>(null)
  const loading = ref(false)
  const error = ref<ApiRequestError | null>(null)

  async function loadList(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      items.value = await fetchAll<Connector>('/api/connectors')
    } catch (caught) {
      error.value = asApiError(caught)
      items.value = []
    } finally {
      loading.value = false
    }
  }

  async function loadOne(slug: string): Promise<void> {
    loading.value = true
    error.value = null
    try {
      current.value = await apiGet<Connector>(`/api/connectors/${slug}`)
    } catch (caught) {
      error.value = asApiError(caught)
      current.value = null
    } finally {
      loading.value = false
    }
  }

  return { items, current, loading, error, loadList, loadOne }
})
