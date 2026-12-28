<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import { apiGet, asApiError, fetchAll, type ApiRequestError } from '../api/client'
import type { Page, ResourceSummary, StoredRecord } from '../api/types'

const props = defineProps<{ integrationId: string }>()

const route = useRoute()
const router = useRouter()

const resources = ref<ResourceSummary[]>([])
const records = ref<StoredRecord[]>([])
const nextCursor = ref<string | null>(null)
const opened = ref<StoredRecord | null>(null)
const loadingResources = ref(false)
const loadingRecords = ref(false)
const error = ref<ApiRequestError | null>(null)
const copied = ref(false)
const draftSearch = ref('')
const draftFilters = ref<Record<string, string>>({})
const filterForm = ref<HTMLFormElement | null>(null)
let recordsRequest = 0
let openedRequest = 0
let loadedListKey = ''

const selectedType = computed(() => {
  const fromAddress = queryText('type')
  if (fromAddress && resources.value.some((item) => item.name === fromAddress)) return fromAddress
  return resources.value[0]?.name ?? ''
})

const current = computed(() => resources.value.find((item) => item.name === selectedType.value) ?? null)

const columns = computed(() => (current.value?.fields ?? []).slice(0, 5))

const formattedJson = computed(() => (opened.value ? JSON.stringify(opened.value, null, 2) : ''))

function queryText(name: string): string {
  const value = route.query[name]
  return typeof value === 'string' ? value : ''
}

function filterKey(field: { path: string; type: string }): string {
  if (field.type === 'string' || field.type === 'string list') return `${field.path}[contains]`
  return field.path
}

function cellText(record: StoredRecord, field: string): string {
  const value = record.data?.[field]
  if (value === null || value === undefined) return '—'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function listAddressKey(): string {
  const parts = [selectedType.value, current.value?.searchable ? queryText('q') : '']
  for (const field of current.value?.filterable_fields ?? []) {
    parts.push(`${filterKey(field)}=${queryText(filterKey(field))}`)
  }
  return parts.join('\n')
}

function addressQuery(extra: Record<string, string> = {}): Record<string, string> {
  const query: Record<string, string> = { tab: 'data' }
  if (selectedType.value) query.type = selectedType.value
  const search = extra.q ?? queryText('q')
  if (search) query.q = search
  for (const field of current.value?.filterable_fields ?? []) {
    const key = filterKey(field)
    const value = extra[key] ?? queryText(key)
    if (value) query[key] = value
  }
  const record = extra.record ?? queryText('record')
  if (record) query.record = record
  return query
}

async function writeAddress(extra: Record<string, string> = {}) {
  await router.replace({ query: addressQuery(extra) })
}

async function loadResources() {
  loadingResources.value = true
  error.value = null
  try {
    resources.value = await fetchAll<ResourceSummary>(`/api/integrations/${props.integrationId}/resources`)
    const nextDrafts: Record<string, string> = {}
    for (const field of current.value?.filterable_fields ?? []) {
      nextDrafts[field.path] = queryText(filterKey(field))
    }
    draftFilters.value = nextDrafts
    draftSearch.value = queryText('q')
    if (selectedType.value && queryText('type') !== selectedType.value) {
      await writeAddress()
    }
  } catch (caught) {
    error.value = asApiError(caught)
    resources.value = []
  } finally {
    loadingResources.value = false
  }
}

async function loadRecords(cursor: string | null = null) {
  const requestId = ++recordsRequest
  if (!cursor) loadedListKey = listAddressKey()
  if (!selectedType.value) {
    records.value = []
    nextCursor.value = null
    return
  }
  if (!cursor) {
    records.value = []
    nextCursor.value = null
  }
  loadingRecords.value = true
  error.value = null
  const query = new URLSearchParams()
  const search = queryText('q')
  if (search && current.value?.searchable) query.set('q', search)
  for (const field of current.value?.filterable_fields ?? []) {
    const key = filterKey(field)
    const value = queryText(key)
    if (value) query.set(key, value)
  }
  if (cursor) query.set('cursor', cursor)
  const suffix = query.toString() ? `?${query}` : ''
  try {
    const page = await apiGet<Page<StoredRecord>>(
      `/api/integrations/${props.integrationId}/records/${selectedType.value}${suffix}`,
    )
    if (requestId !== recordsRequest) return
    records.value = cursor ? [...records.value, ...page.items] : page.items
    nextCursor.value = page.next_cursor
  } catch (caught) {
    if (requestId !== recordsRequest) return
    error.value = asApiError(caught)
    if (!cursor) records.value = []
    nextCursor.value = null
  } finally {
    if (requestId === recordsRequest) loadingRecords.value = false
  }
}

async function loadOpened() {
  const requestId = ++openedRequest
  const externalId = queryText('record')
  if (!externalId || !selectedType.value) {
    opened.value = null
    copied.value = false
    return
  }
  try {
    const record = await apiGet<StoredRecord>(
      `/api/integrations/${props.integrationId}/records/${selectedType.value}/${externalId}`,
    )
    if (requestId !== openedRequest) return
    opened.value = record
    copied.value = false
  } catch (caught) {
    if (requestId !== openedRequest) return
    error.value = asApiError(caught)
    opened.value = null
  }
}

async function chooseType(name: string) {
  draftFilters.value = {}
  draftSearch.value = ''
  opened.value = null
  await router.replace({ query: { tab: 'data', type: name } })
}

async function applyFilters() {
  const form = filterForm.value
  if (!form) return
  const data = new FormData(form)
  const extra: Record<string, string> = { record: '' }
  const search = String(data.get('q') ?? '').trim()
  extra.q = current.value?.searchable ? search : ''
  draftSearch.value = extra.q
  for (const field of current.value?.filterable_fields ?? []) {
    const value = String(data.get(field.path) ?? '').trim()
    draftFilters.value[field.path] = value
    extra[filterKey(field)] = value
  }
  await writeAddress(extra)
}

async function loadMore() {
  if (!nextCursor.value) return
  await loadRecords(nextCursor.value)
}

async function openRecord(externalId: string) {
  await writeAddress({ record: externalId })
}

async function copyJson() {
  if (!formattedJson.value) return
  try {
    await navigator.clipboard.writeText(formattedJson.value)
    copied.value = true
  } catch {
    error.value = asApiError(new Error('copy failed'))
  }
}

watch(
  () => props.integrationId,
  async () => {
    await loadResources()
    await loadRecords()
    await loadOpened()
  },
  { immediate: true },
)

watch(
  () => route.query,
  async () => {
    if (route.query.tab !== 'data' && route.query.tab !== undefined) return
    const nextDrafts: Record<string, string> = {}
    for (const field of current.value?.filterable_fields ?? []) {
      nextDrafts[field.path] = queryText(filterKey(field))
    }
    draftFilters.value = nextDrafts
    draftSearch.value = queryText('q')
    if (listAddressKey() !== loadedListKey) await loadRecords()
    await loadOpened()
  },
)
</script>

<template>
  <div class="data-browser">
    <p v-if="loadingResources" role="status">Loading resource types…</p>
    <ApiError :error="error" />
    <p v-if="!loadingResources && resources.length === 0">This connector has no resource types.</p>

    <div v-if="resources.length" class="resource-types" role="group" aria-label="Resource types">
      <button
        v-for="resource in resources"
        :key="resource.name"
        type="button"
        :class="{ secondary: resource.name !== selectedType }"
        :aria-pressed="resource.name === selectedType"
        @click="chooseType(resource.name)"
      >
        {{ resource.name }} ({{ resource.record_count }})
      </button>
    </div>

    <form v-if="current" ref="filterForm" @submit.prevent="applyFilters">
      <label v-if="current.searchable">
        Search
        <input v-model="draftSearch" name="q" />
      </label>
      <label v-for="field in current.filterable_fields" :key="field.path">
        {{ field.path }}
        <select v-if="field.type === 'boolean'" v-model="draftFilters[field.path]" :name="field.path">
          <option value="">Any</option>
          <option value="true">true</option>
          <option value="false">false</option>
        </select>
        <input v-else v-model="draftFilters[field.path]" :name="field.path" />
      </label>
      <button type="button" @click="applyFilters">Filter</button>
    </form>

    <p v-if="loadingRecords && records.length === 0" role="status">Loading records…</p>
    <p v-else-if="current && !loadingRecords && records.length === 0">No records.</p>
    <div v-else-if="records.length" class="table-wrap" data-records>
      <table>
        <thead>
          <tr>
            <th v-for="column in columns" :key="column">{{ column }}</th>
            <th>Record</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in records" :key="item.id">
            <td v-for="column in columns" :key="column">{{ cellText(item, column) }}</td>
            <td>
              <button type="button" class="secondary" @click="openRecord(item.external_id)">
                Open {{ item.external_id }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <button v-if="nextCursor" type="button" class="secondary" :disabled="loadingRecords" @click="loadMore">
      Load more
    </button>

    <div v-if="opened" class="record-view">
      <h2>Record {{ opened.external_id }}</h2>
      <button type="button" @click="copyJson">Copy</button>
      <p v-if="copied" role="status">Copied.</p>
      <pre data-record-json>{{ formattedJson }}</pre>
    </div>
  </div>
</template>
