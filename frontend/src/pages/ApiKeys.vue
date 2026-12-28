<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import ApiError from '../components/ApiError.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { ApiRequestError, asApiError } from '../api/client'
import type { ApiKeyScopes } from '../api/types'
import { useApiKeysStore } from '../stores/apiKeys'
import { useConnectorsStore } from '../stores/connectors'
import { useIntegrationsStore } from '../stores/integrations'

const keys = useApiKeysStore()
const integrations = useIntegrationsStore()
const connectors = useConnectorsStore()

const actionError = ref<ApiRequestError | null>(null)
const pending = ref(false)
const name = ref('')
const expiry = ref('')
const integrationMode = ref<'all' | 'ids' | 'connector'>('all')
const selectedIds = ref<string[]>([])
const connectorSlug = ref('')
const permRead = ref(true)
const permWrite = ref(false)
const permManage = ref(false)
const copied = ref(false)
const confirmRevokeId = ref('')
const confirmRotateId = ref('')
const graceDays = ref(1)

const canCreate = computed(
  () => name.value.trim().length > 0 && selectedPermissions().length > 0 && integrationsChosen(),
)

const confirmRevokeKey = computed(() => keys.items.find((item) => item.id === confirmRevokeId.value))
const confirmRotateKey = computed(() => keys.items.find((item) => item.id === confirmRotateId.value))

function integrationsChosen(): boolean {
  if (integrationMode.value === 'all') return true
  const { integrations: chosen } = scopesPayload()
  return chosen.length > 0 && chosen !== 'all'
}

function graceIsValid(): boolean {
  const grace: unknown = graceDays.value
  return typeof grace === 'number' && Number.isInteger(grace) && grace >= 0 && grace <= 7
}

function selectedPermissions(): string[] {
  const permissions: string[] = []
  if (permRead.value) permissions.push('read')
  if (permWrite.value) permissions.push('write')
  if (permManage.value) permissions.push('manage')
  return permissions
}

function scopesPayload(): ApiKeyScopes {
  let chosen: ApiKeyScopes['integrations'] = 'all'
  if (integrationMode.value === 'ids') {
    chosen = selectedIds.value.filter(Boolean)
  } else if (integrationMode.value === 'connector') {
    chosen = connectorSlug.value.trim()
  }
  return { integrations: chosen, permissions: selectedPermissions() }
}

function formatWhen(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

function formatScopes(scopes: ApiKeyScopes): string {
  const reach = Array.isArray(scopes.integrations) ? scopes.integrations.join(', ') : scopes.integrations
  return `${reach}; ${scopes.permissions.join(', ')}`
}

function toggleId(id: string, checked: boolean) {
  if (checked) {
    if (!selectedIds.value.includes(id)) selectedIds.value = [...selectedIds.value, id]
    return
  }
  selectedIds.value = selectedIds.value.filter((item) => item !== id)
}

onMounted(async () => {
  await Promise.all([keys.loadList(), integrations.loadList(), connectors.loadList()])
})

async function createKey() {
  actionError.value = null
  copied.value = false
  pending.value = true
  try {
    const body: { name: string; scopes: ApiKeyScopes; expires_at?: string } = {
      name: name.value.trim(),
      scopes: scopesPayload(),
    }
    if (expiry.value) {
      body.expires_at = new Date(`${expiry.value}T23:59:59`).toISOString()
    }
    await keys.create(body)
    name.value = ''
    expiry.value = ''
    selectedIds.value = []
    connectorSlug.value = ''
    integrationMode.value = 'all'
    permRead.value = true
    permWrite.value = false
    permManage.value = false
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

async function copyKey() {
  if (!keys.revealedKey) return
  try {
    await navigator.clipboard.writeText(keys.revealedKey)
    copied.value = true
  } catch {
    actionError.value = new ApiRequestError(
      0,
      'invalid_request',
      'Could not copy the key.',
      'Select it and copy it yourself.',
    )
  }
}

function savedKey() {
  keys.dismissRevealed()
  copied.value = false
}

function askRevoke(id: string) {
  confirmRotateId.value = ''
  confirmRevokeId.value = id
}

function askRotate(id: string) {
  confirmRevokeId.value = ''
  confirmRotateId.value = id
  graceDays.value = 1
}

function cancelConfirm() {
  confirmRevokeId.value = ''
  confirmRotateId.value = ''
}

async function revokeKey() {
  if (!confirmRevokeId.value) return
  actionError.value = null
  pending.value = true
  try {
    await keys.revoke(confirmRevokeId.value)
    confirmRevokeId.value = ''
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

async function rotateKey() {
  if (!confirmRotateId.value || !graceIsValid()) return
  actionError.value = null
  copied.value = false
  pending.value = true
  try {
    await keys.rotate(confirmRotateId.value, graceDays.value)
    confirmRotateId.value = ''
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <section class="keys-page">
    <h1>API keys</h1>
    <p>Create a key for agents and scripts. The full key is shown once and cannot be recovered.</p>
    <p v-if="keys.loading" role="status">Loading API keys…</p>
    <ApiError :error="keys.error" />
    <ApiError :error="actionError" />

    <div
      v-if="keys.revealedKey"
      class="key-window"
      role="dialog"
      aria-modal="true"
      aria-labelledby="saved-key-title"
    >
      <div class="key-window-panel">
        <h2 id="saved-key-title">Copy this key now</h2>
        <p class="warning">
          This is the only time the full key is shown. Copy it and store it somewhere safe. If you
          miss this, you must create another key.
        </p>
        <code class="full-key">{{ keys.revealedKey }}</code>
        <div class="actions-row">
          <button type="button" class="copy-key" @click="copyKey">{{ copied ? 'Copied' : 'Copy' }}</button>
          <button type="button" @click="savedKey">I have saved it</button>
        </div>
      </div>
    </div>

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
        <legend>Which integrations</legend>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="all" />
          All integrations
        </label>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="ids" />
          Selected integrations
        </label>
        <label class="inline">
          <input v-model="integrationMode" type="radio" value="connector" />
          One connector
        </label>
        <div v-if="integrationMode === 'ids'" class="choice-list">
          <p v-if="integrations.items.length === 0">No integrations yet. Choose all, or one connector.</p>
          <label v-for="item in integrations.items" :key="item.id" class="inline">
            <input
              type="checkbox"
              :checked="selectedIds.includes(item.id)"
              @change="toggleId(item.id, ($event.target as HTMLInputElement).checked)"
            />
            {{ item.name }}
          </label>
        </div>
        <label v-if="integrationMode === 'connector'">
          Connector
          <select v-model="connectorSlug" name="connector-slug">
            <option value="">Choose a connector</option>
            <option v-for="connector in connectors.items" :key="connector.slug" :value="connector.slug">
              {{ connector.name }}
            </option>
          </select>
        </label>
      </fieldset>
      <fieldset>
        <legend>Permissions</legend>
        <label class="permission">
          <span class="inline"><input v-model="permRead" type="checkbox" name="permission-read" /> Read</span>
          <span class="hint">View integrations, stored records and the call log.</span>
        </label>
        <label class="permission">
          <span class="inline"><input v-model="permWrite" type="checkbox" name="permission-write" /> Write</span>
          <span class="hint">Send data through a connector.</span>
        </label>
        <label class="permission">
          <span class="inline">
            <input v-model="permManage" type="checkbox" name="permission-manage" /> Manage
          </span>
          <span class="hint">Create, change, pause, test and delete integrations.</span>
        </label>
      </fieldset>
      <button type="submit" :disabled="pending || !canCreate">Create key</button>
    </form>

    <div v-if="confirmRevokeKey" class="confirm" role="dialog" aria-labelledby="revoke-title" aria-modal="true">
      <h2 id="revoke-title">Revoke this key?</h2>
      <p>{{ confirmRevokeKey.name }} stops working immediately. This cannot be undone.</p>
      <div class="actions-row">
        <button type="button" class="danger" :disabled="pending" @click="revokeKey">Revoke key</button>
        <button type="button" class="secondary" :disabled="pending" @click="cancelConfirm">Cancel</button>
      </div>
    </div>

    <div v-if="confirmRotateKey" class="confirm" role="dialog" aria-labelledby="rotate-title" aria-modal="true">
      <h2 id="rotate-title">Rotate this key?</h2>
      <p>A new key is created for {{ confirmRotateKey.name }}. Choose how many days the old key keeps working.</p>
      <label>
        Days the old key keeps working
        <input
          v-model.number="graceDays"
          type="number"
          name="grace-days"
          min="0"
          max="7"
        />
      </label>
      <p class="hint">0 to 7 days. Zero stops the old key at once.</p>
      <div class="actions-row">
        <button type="button" :disabled="pending || !graceIsValid()" @click="rotateKey">Rotate key</button>
        <button type="button" class="secondary" :disabled="pending" @click="cancelConfirm">Cancel</button>
      </div>
    </div>

    <h2>Existing keys</h2>
    <p v-if="!keys.loading && !keys.error && keys.items.length === 0">No API keys yet.</p>
    <div v-else-if="!keys.loading && keys.items.length > 0" class="table-wrap">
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
          <tr v-for="key in keys.items" :key="key.id">
            <td>{{ key.name }}</td>
            <td><code>{{ key.prefix }}</code></td>
            <td>{{ formatScopes(key.scopes) }}</td>
            <td>{{ formatWhen(key.created_at) }}</td>
            <td>{{ formatWhen(key.last_used_at) }}</td>
            <td>{{ formatWhen(key.expires_at) }}</td>
            <td><StatusBadge :status="key.status" /></td>
            <td class="actions">
              <button
                type="button"
                class="danger"
                :disabled="pending || key.status === 'revoked'"
                @click="askRevoke(key.id)"
              >
                Revoke
              </button>
              <button
                type="button"
                :disabled="pending || key.status !== 'active'"
                @click="askRotate(key.id)"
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
