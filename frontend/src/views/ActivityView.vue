<script setup lang="ts">
import { onMounted, ref } from 'vue'

type ApiCall = {
  id: string
  time: string
  key_id: string | null
  integration_id: string | null
  method: string
  path: string
  status: number
  duration_ms: number
  request_id: string
}

type KeyOption = { id: string; name: string; prefix: string }

const LIMIT = 100

const calls = ref<ApiCall[]>([])
const keys = ref<KeyOption[]>([])
const keyId = ref('')
const integrationId = ref('')
const status = ref('')
const error = ref('')
const pending = ref(false)
const loaded = ref(false)

function keyLabel(id: string | null): string {
  if (!id) return '—'
  const key = keys.value.find((item) => item.id === id)
  return key ? `${key.name} (${key.prefix})` : id
}

async function loadKeys() {
  try {
    const response = await fetch('/api/keys', { credentials: 'include' })
    if (!response.ok) throw new Error()
    keys.value = ((await response.json()) as { keys: KeyOption[] }).keys
  } catch {
    error.value = 'Could not load the API keys for the filter.'
  }
}

async function loadCalls() {
  error.value = ''
  pending.value = true
  const query = new URLSearchParams({ limit: String(LIMIT) })
  if (keyId.value) query.set('key_id', keyId.value)
  if (integrationId.value.trim()) query.set('integration_id', integrationId.value.trim())
  if (status.value.trim()) query.set('status', status.value.trim())
  try {
    const response = await fetch(`/api/call-log?${query}`, { credentials: 'include' })
    if (response.status === 422) {
      error.value = 'Enter a full integration id and a status from 100 to 599.'
      return
    }
    if (!response.ok) throw new Error()
    calls.value = ((await response.json()) as { calls: ApiCall[] }).calls
    loaded.value = true
  } catch {
    error.value = 'Could not load the activity log.'
  } finally {
    pending.value = false
  }
}

onMounted(async () => {
  await loadCalls()
  await loadKeys()
})
</script>

<template>
  <main class="activity-page">
    <h1>Activity log</h1>
    <p>API calls, newest first. At most {{ LIMIT }} are shown; use the filters to narrow them.</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>

    <form @submit.prevent="loadCalls">
      <label>
        Key
        <select v-model="keyId" name="key">
          <option value="">All</option>
          <option v-for="key in keys" :key="key.id" :value="key.id">
            {{ key.name }} ({{ key.prefix }})
          </option>
        </select>
      </label>
      <label>
        Integration id
        <input v-model="integrationId" name="integration" />
      </label>
      <label>
        Status
        <input v-model="status" name="status" inputmode="numeric" placeholder="200" />
      </label>
      <button type="submit" :disabled="pending">Filter</button>
    </form>

    <p v-if="loaded && calls.length === 0">No matching calls.</p>
    <div v-else-if="loaded" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Key</th>
            <th>Integration</th>
            <th>Method</th>
            <th>Path</th>
            <th>Status</th>
            <th>Duration</th>
            <th>Request id</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="call in calls" :key="call.id">
            <td>{{ new Date(call.time).toLocaleString() }}</td>
            <td>{{ keyLabel(call.key_id) }}</td>
            <td>{{ call.integration_id ?? '—' }}</td>
            <td>{{ call.method }}</td>
            <td><code>{{ call.path }}</code></td>
            <td>{{ call.status }}</td>
            <td>{{ call.duration_ms }} ms</td>
            <td><code>{{ call.request_id }}</code></td>
          </tr>
        </tbody>
      </table>
    </div>
  </main>
</template>
