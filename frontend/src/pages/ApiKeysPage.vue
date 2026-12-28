<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { asApiError } from '../api/client'
import { fetchSession, postJson } from '../auth'
import { fetchAll } from '../lists'

type Scopes = {
  integrations: 'all' | string | string[]
  permissions: string[]
}

type ApiKey = {
  id: string
  name: string
  prefix: string
  scopes: Scopes
  created_at: string
  last_used_at: string | null
  expires_at: string | null
  status: string
}

const keys = ref<ApiKey[]>([])
const csrfToken = ref('')
const error = ref('')
const hint = ref('')
const pending = ref(false)
const loading = ref(true)
const name = ref('')
const expiry = ref('')
const integrationMode = ref<'all' | 'ids' | 'connector'>('all')
const integrationIds = ref('')
const connectorSlug = ref('')
const permRead = ref(true)
const permWrite = ref(false)
const permManage = ref(false)
const revealedKey = ref('')
const copied = ref(false)
const rotateGrace = ref<Record<string, number>>({})

const canCreate = computed(
  () => name.value.trim().length > 0 && selectedPermissions().length > 0 && integrationsChosen(),
)

function integrationsChosen(): boolean {
  if (integrationMode.value === 'all') return true
  const { integrations } = scopesPayload()
  // "all" is the wildcard, so it must not be typed in as a connector slug.
  return integrations.length > 0 && integrations !== 'all'
}

function graceIsValid(id: string): boolean {
  // An emptied number input is '', which Number() would turn into 0: revoke at once.
  const grace: unknown = rotateGrace.value[id]
  return typeof grace === 'number' && Number.isInteger(grace) && grace >= 0 && grace <= 7
}

async function failure(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { error: { message: string; hint?: string } }
    hint.value = body.error.hint ?? ''
    return body.error.message || fallback
  } catch {
    hint.value = ''
    return fallback
  }
}

function selectedPermissions(): string[] {
  const permissions: string[] = []
  if (permRead.value) permissions.push('read')
  if (permWrite.value) permissions.push('write')
  if (permManage.value) permissions.push('manage')
  return permissions
}

function scopesPayload(): Scopes {
  let integrations: Scopes['integrations'] = 'all'
  if (integrationMode.value === 'ids') {
    integrations = integrationIds.value
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean)
  } else if (integrationMode.value === 'connector') {
    integrations = connectorSlug.value.trim()
  }
  return { integrations, permissions: selectedPermissions() }
}

function formatWhen(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

function formatScopes(scopes: Scopes): string {
  const integrations = Array.isArray(scopes.integrations)
    ? scopes.integrations.join(', ')
    : scopes.integrations
  return `${integrations}; ${scopes.permissions.join(', ')}`
}

async function loadKeys() {
  keys.value = await fetchAll<ApiKey>('/api/keys')
  for (const key of keys.value) {
    if (rotateGrace.value[key.id] === undefined) {
      rotateGrace.value[key.id] = 1
    }
  }
}

onMounted(async () => {
  const session = await fetchSession()
  csrfToken.value = session.csrf_token ?? ''
  try {
    await loadKeys()
  } catch (caught) {
    const apiError = asApiError(caught)
    error.value = apiError.message
    hint.value = apiError.hint
  } finally {
    loading.value = false
  }
})

async function createKey() {
  error.value = ''
  copied.value = false
  pending.value = true
  try {
    const body: Record<string, unknown> = {
      name: name.value.trim(),
      scopes: scopesPayload(),
    }
    if (expiry.value) {
      // The key works through the chosen day, in the user's own time zone.
      body.expires_at = new Date(`${expiry.value}T23:59:59`).toISOString()
    }
    const response = await postJson('/api/keys', body, csrfToken.value)
    if (!response.ok) {
      error.value = await failure(response, 'Could not create the API key.')
      return
    }
    const created = (await response.json()) as ApiKey & { key: string }
    revealedKey.value = created.key
    name.value = ''
    expiry.value = ''
    await loadKeys()
  } catch {
    error.value = 'Could not create the API key.'
  } finally {
    pending.value = false
  }
}

async function copyKey() {
  if (!revealedKey.value) return
  try {
    await navigator.clipboard.writeText(revealedKey.value)
    copied.value = true
  } catch {
    error.value = 'Could not copy the key. Select it and copy manually.'
  }
}

async function revokeKey(id: string) {
  error.value = ''
  pending.value = true
  try {
    const response = await postJson(`/api/keys/${id}/revoke`, {}, csrfToken.value)
    if (!response.ok) {
      error.value = await failure(response, 'Could not revoke the API key.')
      return
    }
    await loadKeys()
  } catch {
    error.value = 'Could not revoke the API key.'
  } finally {
    pending.value = false
  }
}

async function rotateKey(id: string) {
  if (!graceIsValid(id)) return
  error.value = ''
  copied.value = false
  pending.value = true
  try {
    const response = await postJson(
      `/api/keys/${id}/rotate`,
      { grace_days: rotateGrace.value[id] },
      csrfToken.value,
    )
    if (!response.ok) {
      error.value = await failure(response, 'Could not rotate the API key.')
      return
    }
    const rotated = (await response.json()) as ApiKey & { key: string }
    revealedKey.value = rotated.key
    await loadKeys()
  } catch {
    error.value = 'Could not rotate the API key.'
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <section class="keys-page">
    <h1>API keys</h1>
    <p>Create a key for agents and scripts. The full key is shown once and cannot be recovered.</p>
    <p v-if="loading" role="status">Loading API keys…</p>
    <div v-if="error" class="error-block" role="alert">
      <p class="error">{{ error }}</p>
      <p v-if="hint" class="hint">{{ hint }}</p>
    </div>

    <section v-if="revealedKey" class="revealed" aria-live="polite">
      <h2>Copy this key now</h2>
      <p>This is the only time the full key is shown.</p>
      <code class="full-key">{{ revealedKey }}</code>
      <button type="button" @click="copyKey">{{ copied ? 'Copied' : 'Copy' }}</button>
    </section>

    <form @submit.prevent="createKey">
      <h2>Create a key</h2>
      <label>
        Name
        <input v-model="name" name="name" maxlength="255" required />
      </label>
      <label>
        Expiry (optional)
        <input v-model="expiry" type="date" name="expiry" />
      </label>
      <fieldset>
        <legend>Integrations</legend>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="all" />
          All
        </label>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="ids" />
          Specific ids
        </label>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="connector" />
          Connector slug
        </label>
        <label v-if="integrationMode === 'ids'">
          Integration ids
          <input v-model="integrationIds" name="integration-ids" placeholder="id-1, id-2" />
        </label>
        <label v-if="integrationMode === 'connector'">
          Connector slug
          <input v-model="connectorSlug" name="connector-slug" />
        </label>
      </fieldset>
      <fieldset>
        <legend>Permissions</legend>
        <label class="inline"><input v-model="permRead" type="checkbox" /> Read</label>
        <label class="inline"><input v-model="permWrite" type="checkbox" /> Write</label>
        <label class="inline"><input v-model="permManage" type="checkbox" /> Manage</label>
      </fieldset>
      <button type="submit" :disabled="pending || !canCreate">Create key</button>
    </form>

    <h2>Existing keys</h2>
    <p v-if="!loading && !error && keys.length === 0">No API keys yet.</p>
    <div v-else-if="!loading" class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Name</th>
          <th>Prefix</th>
          <th>Scopes</th>
          <th>Created</th>
          <th>Last used</th>
          <th>Expiry</th>
          <th>Status</th>
          <th>Actions</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="key in keys" :key="key.id">
          <td>{{ key.name }}</td>
          <td><code>{{ key.prefix }}</code></td>
          <td>{{ formatScopes(key.scopes) }}</td>
          <td>{{ formatWhen(key.created_at) }}</td>
          <td>{{ formatWhen(key.last_used_at) }}</td>
          <td>{{ formatWhen(key.expires_at) }}</td>
          <td>{{ key.status }}</td>
          <td class="actions">
            <button
              type="button"
              :disabled="pending || key.status === 'revoked'"
              @click="revokeKey(key.id)"
            >
              Revoke
            </button>
            <label class="grace">
              Grace days
              <input
                v-model.number="rotateGrace[key.id]"
                type="number"
                min="0"
                max="7"
                :disabled="key.status !== 'active'"
              />
            </label>
            <button
              type="button"
              :disabled="pending || key.status !== 'active' || !graceIsValid(key.id)"
              @click="rotateKey(key.id)"
            >
              Rotate
            </button>
          </td>
        </tr>
      </tbody>
    </table>
    </div>
  </section>
</template>
