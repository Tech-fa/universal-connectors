<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { ApiRequestError, asApiError } from '../api/client'
import IntegrationData from './IntegrationData.vue'
import { statusLook } from '../status'
import { useConnectorsStore } from '../stores/connectors'
import { useIntegrationsStore } from '../stores/integrations'

const TABS = [
  { id: 'status', label: 'Status' },
  { id: 'runs', label: 'Sync runs' },
  { id: 'data', label: 'Data' },
  { id: 'api', label: 'API' },
] as const

type TabId = (typeof TABS)[number]['id']

const route = useRoute()
const router = useRouter()
const integrations = useIntegrationsStore()
const connectors = useConnectorsStore()

const tab = computed<TabId>(() => {
  const value = route.query.tab
  if (value === 'runs' || value === 'data' || value === 'api') return value
  return 'status'
})
const actionError = ref<ApiRequestError | null>(null)
const pending = ref(false)
const confirmDelete = ref(false)
const runsLoading = ref(false)
const notice = ref('')

const integration = computed(() => integrations.current)
const deleting = computed(() => integration.value?.status === 'deleting')
const backfillProgress = computed(() => {
  const run = integrations.runs.find(
    (item) => item.progress_done != null && item.progress_total != null,
  )
  if (!run) return ''
  return `${run.progress_done} / ${run.progress_total}`
})

function formatProgress(run: { progress_done?: number | null; progress_total?: number | null }): string {
  if (run.progress_done == null || run.progress_total == null) return '—'
  return `${run.progress_done} / ${run.progress_total}`
}
const canPause = computed(() => integration.value?.status === 'active' || integration.value?.status === 'error')
const canResume = computed(() => integration.value?.status === 'paused')
const canSync = computed(() => integration.value?.status === 'active' || integration.value?.status === 'error')
const canTest = computed(
  () =>
    integration.value !== null &&
    !['draft', 'connecting', 'deleting'].includes(integration.value.status),
)
const canReconnect = computed(
  () =>
    Boolean(connectors.current?.oauth) &&
    (integration.value?.status === 'disconnected' || integration.value?.status === 'error'),
)
const canEdit = computed(() => integration.value !== null && !deleting.value)
const canDelete = computed(() => integration.value !== null && !deleting.value)

async function load() {
  actionError.value = null
  notice.value = ''
  confirmDelete.value = false
  const id = String(route.params.id)
  await integrations.loadOne(id)
  if (integrations.current) {
    await connectors.loadOne(integrations.current.connector_slug)
    runsLoading.value = true
    await integrations.loadRuns(id)
    runsLoading.value = false
  }
  const oauth = route.query.oauth
  if (oauth === 'connected') notice.value = 'The account is connected.'
  if (oauth === 'error') notice.value = 'The account could not be connected.'
}

onMounted(() => {
  void load()
})

watch(
  () => route.params.id,
  () => {
    void load()
  },
)

async function runAction(work: () => Promise<void>) {
  actionError.value = null
  pending.value = true
  try {
    await work()
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

async function pause() {
  if (!integration.value) return
  await runAction(() => integrations.pause(integration.value!.id))
}

async function resume() {
  if (!integration.value) return
  await runAction(() => integrations.resume(integration.value!.id))
}

async function testConnection() {
  if (!integration.value) return
  await runAction(() => integrations.test(integration.value!.id))
}

async function syncNow() {
  if (!integration.value) return
  const resource = connectors.current?.resources[0]
  if (!resource) {
    actionError.value = new ApiRequestError(
      0,
      'invalid_request',
      'This connector has no resource to sync.',
      'Add a resource to the connector declaration.',
    )
    return
  }
  await runAction(() => integrations.syncNow(integration.value!.id, resource))
}

async function reconnect() {
  if (!integration.value) return
  await runAction(async () => {
    const url = await integrations.connect(integration.value!.id)
    window.location.assign(url)
  })
}

async function remove() {
  if (!integration.value) return
  await runAction(async () => {
    await integrations.remove(integration.value!.id)
    await router.replace({ name: 'dashboard' })
  })
}

function formatWhen(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

function selectTab(id: TabId) {
  if (id === 'status') {
    void router.replace({ query: {} })
    return
  }
  if (id === 'data') {
    void router.replace({ query: { ...route.query, tab: 'data' } })
    return
  }
  void router.replace({ query: { tab: id } })
}
</script>

<template>
  <section>
    <p v-if="integrations.loading" role="status">Loading integration…</p>
    <ApiError :error="integrations.error" />
    <template v-if="!integrations.loading && integration">
      <h1>{{ integration.name }}</h1>
      <p>
        <StatusBadge :status="integration.status" />
        <span class="muted">{{ integration.connector_slug }}</span>
      </p>
      <p v-if="notice" role="status">{{ notice }}</p>
      <p v-if="deleting" role="status">This integration is being deleted.</p>
      <ApiError :error="actionError" />

      <div class="actions-row">
        <button v-if="canPause" type="button" :disabled="pending" @click="pause">Pause</button>
        <button v-if="canResume" type="button" :disabled="pending" @click="resume">Resume</button>
        <button v-if="canSync" type="button" :disabled="pending" @click="syncNow">Sync now</button>
        <button v-if="canTest" type="button" :disabled="pending" @click="testConnection">Test</button>
        <button v-if="canReconnect" type="button" :disabled="pending" @click="reconnect">
          Reconnect
        </button>
        <RouterLink
          v-if="canEdit"
          class="button-link secondary"
          :to="`/integrations/${integration.id}/edit`"
        >
          Edit
        </RouterLink>
        <button
          v-if="canDelete"
          type="button"
          class="danger"
          :disabled="pending"
          @click="confirmDelete = true"
        >
          Delete
        </button>
      </div>

      <div v-if="confirmDelete" class="confirm" role="dialog" aria-labelledby="delete-title" aria-modal="true">
        <h2 id="delete-title">Delete this integration?</h2>
        <p>This removes the saved settings and stored records. This cannot be undone.</p>
        <div class="actions-row">
          <button type="button" class="danger" :disabled="pending" @click="remove">
            Delete integration
          </button>
          <button type="button" class="secondary" :disabled="pending" @click="confirmDelete = false">
            Cancel
          </button>
        </div>
      </div>

      <div class="tabs" role="tablist" aria-label="Integration">
        <button
          v-for="item in TABS"
          :id="`tab-${item.id}`"
          :key="item.id"
          type="button"
          role="tab"
          :aria-selected="tab === item.id"
          :aria-controls="`panel-${item.id}`"
          @click="selectTab(item.id)"
        >
          {{ item.label }}
        </button>
      </div>

      <div
        v-show="tab === 'status'"
        id="panel-status"
        role="tabpanel"
        aria-labelledby="tab-status"
      >
        <dl class="detail-list">
          <div>
            <dt>Status</dt>
            <dd>{{ statusLook(integration.status).label }}</dd>
          </div>
          <div>
            <dt>Last sync</dt>
            <dd>{{ formatWhen(integration.last_sync_at) }}</dd>
          </div>
          <div v-if="backfillProgress">
            <dt>Backfill</dt>
            <dd>{{ backfillProgress }}</dd>
          </div>
          <div>
            <dt>Updated</dt>
            <dd>{{ formatWhen(integration.updated_at) }}</dd>
          </div>
        </dl>
        <div v-if="integration.last_error" class="error-block">
          <p class="error">{{ integration.last_error }}</p>
          <p v-if="integration.last_error_hint" class="hint">{{ integration.last_error_hint }}</p>
        </div>
        <div v-if="integration.last_test && integration.last_test.ok === false">
          <p v-for="problem in integration.last_test.problems ?? []" :key="problem.field + problem.message">
            <span class="error">{{ problem.message }}</span>
            <span v-if="problem.hint" class="hint"> {{ problem.hint }}</span>
          </p>
        </div>
        <div v-if="integration.last_test && integration.last_test.ok === true">
          <p v-if="integration.last_test.email || integration.last_test.address">
            Connected address: {{ integration.last_test.email || integration.last_test.address }}
          </p>
          <p v-if="integration.last_test.messages_total !== undefined">
            Messages: {{ integration.last_test.messages_total }}
          </p>
          <div v-if="integration.last_test.warnings?.length" class="error-block">
            <p v-for="warning in integration.last_test.warnings" :key="warning.field + warning.message">
              <span>{{ warning.message }}</span>
              <span v-if="warning.hint" class="hint"> {{ warning.hint }}</span>
            </p>
          </div>
        </div>
      </div>

      <div v-show="tab === 'runs'" id="panel-runs" role="tabpanel" aria-labelledby="tab-runs">
        <p v-if="runsLoading" role="status">Loading sync runs…</p>
        <p v-else-if="integrations.runs.length === 0">No sync runs yet.</p>
        <div v-else class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Started</th>
                <th>Resource</th>
                <th>Mode</th>
                <th>Status</th>
                <th>Attempt</th>
                <th>Added</th>
                <th>Updated</th>
                <th>Deleted</th>
                <th>Progress</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in integrations.runs" :key="run.id">
                <td>{{ formatWhen(run.started_at ?? run.created_at) }}</td>
                <td>{{ run.resource ?? '—' }}</td>
                <td>{{ run.mode }}</td>
                <td><StatusBadge :status="run.status" /></td>
                <td>{{ run.attempt }}</td>
                <td>{{ run.records_added }}</td>
                <td>{{ run.records_updated }}</td>
                <td>{{ run.records_deleted }}</td>
                <td>{{ formatProgress(run) }}</td>
                <td>{{ run.error ?? '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="tab === 'data'" id="panel-data" role="tabpanel" aria-labelledby="tab-data">
        <IntegrationData :integration-id="integration.id" />
      </div>

      <div v-show="tab === 'api'" id="panel-api" role="tabpanel" aria-labelledby="tab-api">
        <p>Copy-ready API examples for this integration will be shown here.</p>
      </div>
    </template>
  </section>
</template>
