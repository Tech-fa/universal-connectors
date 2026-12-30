<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue'
import ApiError from '../components/ApiError.vue'
import { apiGet, apiSend, ApiRequestError, asApiError, fetchAll } from '../api/client'
import type { CreatedWebhook, Page, Webhook, WebhookDelivery } from '../api/types'
import { useSessionStore } from '../stores/session'

const props = defineProps<{ integrationId: string; resources: string[] }>()

const EVENTS = [
  { id: 'record.added', label: 'Added' },
  { id: 'record.updated', label: 'Updated' },
  { id: 'record.deleted', label: 'Deleted' },
]
const STATUS_LABELS: Record<WebhookDelivery['status'], string> = {
  queued: 'Waiting',
  failed: 'Failed',
  delivered: 'Delivered',
}

const session = useSessionStore()
const webhooks = ref<Webhook[] | null>(null)
const loadError = ref<ApiRequestError | null>(null)
const actionError = ref<ApiRequestError | null>(null)
const pending = ref(false)
const done = ref('')
const created = ref<CreatedWebhook | null>(null)
const confirmDelete = ref('')
const heading = useTemplateRef<HTMLElement>('heading')

const url = ref('')
const resourceTypes = ref<string[]>([])
const events = ref<string[]>(EVENTS.map((item) => item.id))

const opened = ref('')
const deliveries = ref<WebhookDelivery[] | null>(null)
const nextCursor = ref<string | null>(null)
let request = 0

const base = computed(() => `/api/integrations/${props.integrationId}/webhooks`)
const canCreate = computed(() => Boolean(url.value.trim() && resourceTypes.value.length && events.value.length))

function formatWhen(value: string): string {
  return new Date(value).toLocaleString()
}

function eventLabel(id: string): string {
  return EVENTS.find((item) => item.id === id)?.label ?? id
}

async function load() {
  const wanted = base.value
  loadError.value = null
  try {
    const loaded = await fetchAll<Webhook>(wanted)
    if (wanted === base.value) webhooks.value = loaded
  } catch (caught) {
    if (wanted === base.value) loadError.value = asApiError(caught)
  }
}

async function loadDeliveries(id: string, cursor: string | null = null) {
  const current = ++request
  actionError.value = null
  const query = new URLSearchParams({ limit: '50' })
  if (cursor) query.set('cursor', cursor)
  try {
    const page = await apiGet<Page<WebhookDelivery>>(`${base.value}/${id}/deliveries?${query}`)
    if (current !== request) return
    deliveries.value = cursor ? [...(deliveries.value ?? []), ...page.items] : page.items
    nextCursor.value = page.next_cursor
  } catch (caught) {
    if (current === request) actionError.value = asApiError(caught)
  }
}

function closeDeliveries() {
  request += 1
  opened.value = ''
  deliveries.value = null
  nextCursor.value = null
}

function toggleDeliveries(id: string) {
  const open = opened.value !== id
  closeDeliveries()
  if (!open) return
  opened.value = id
  void loadDeliveries(id)
}

async function refresh() {
  await load()
  if (opened.value) await loadDeliveries(opened.value)
}

async function run(action: () => Promise<void>) {
  actionError.value = null
  done.value = ''
  pending.value = true
  try {
    await session.ensure()
    await action()
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

function create() {
  return run(async () => {
    created.value = await apiSend<CreatedWebhook>(base.value, 'POST', session.csrfToken, {
      url: url.value.trim(),
      resource_types: resourceTypes.value,
      events: events.value,
    })
    url.value = ''
    await load()
  })
}

function setEnabled(webhook: Webhook, enabled: boolean) {
  return run(async () => {
    await apiSend<Webhook>(`${base.value}/${webhook.id}`, 'PATCH', session.csrfToken, { enabled })
    done.value = enabled ? 'The webhook is on.' : 'The webhook is off.'
    await refresh()
  })
}

function remove(webhook: Webhook) {
  return run(async () => {
    await apiSend(`${base.value}/${webhook.id}`, 'DELETE', session.csrfToken)
    confirmDelete.value = ''
    if (opened.value === webhook.id) closeDeliveries()
    if (created.value?.id === webhook.id) created.value = null
    done.value = 'The webhook is deleted.'
    await load()
    heading.value?.focus() // the button that had the focus is gone
  })
}

async function copySecret() {
  if (!created.value) return
  actionError.value = null
  try {
    await navigator.clipboard.writeText(created.value.secret)
    done.value = 'The secret is copied.'
  } catch {
    actionError.value = new ApiRequestError(
      0,
      'internal_error',
      'The secret could not be copied.',
      'Select the text of the secret and copy it.',
    )
  }
}

watch(
  base,
  () => {
    webhooks.value = null
    created.value = null
    confirmDelete.value = ''
    closeDeliveries()
    void load()
  },
  { immediate: true },
)
watch(
  () => props.resources,
  (names) => {
    resourceTypes.value = names.slice(0, 1)
  },
  { immediate: true },
)
</script>

<template>
  <div>
    <h2 ref="heading" tabindex="-1">Webhooks</h2>
    <p>
      Tell another system when a stored record is added, updated or deleted. It gets the id of the record, not its
      content. The first load and a full resync send nothing.
      <a href="/docs" target="_blank" rel="noopener">How to check a signature</a>
    </p>
    <template v-if="loadError">
      <ApiError :error="loadError" />
      <button type="button" @click="load">Try again</button>
    </template>
    <p v-else-if="!webhooks" role="status">Loading webhooks…</p>
    <div role="status">
      <p v-if="done">{{ done }}</p>
    </div>
    <ApiError :error="actionError" />

    <div v-if="created" class="revealed" role="group" aria-labelledby="webhook-secret-title">
      <h2 id="webhook-secret-title">Signing secret</h2>
      <p>Store it at the receiver now. It is not shown again.</p>
      <code class="full-key" data-secret>{{ created.secret }}</code>
      <div class="actions-row">
        <button type="button" @click="copySecret">Copy</button>
        <button type="button" class="secondary" @click="created = null">I have saved it</button>
      </div>
    </div>

    <template v-if="webhooks">
      <p v-if="webhooks.length === 0">No webhooks yet.</p>
      <section v-for="webhook in webhooks" :key="webhook.id" class="record-view" data-webhook>
        <h3>{{ webhook.host }}</h3>
        <p>
          {{ webhook.enabled ? 'On' : 'Off' }}. Reports {{ webhook.resource_types.join(', ') }}:
          {{ webhook.events.map(eventLabel).join(', ').toLowerCase() }}.
          <template v-if="webhook.waiting">Events waiting: {{ webhook.waiting }}.</template>
        </p>
        <p v-if="webhook.disabled_reason" class="error">Turned off by the app. {{ webhook.disabled_reason }}</p>
        <p v-else-if="webhook.retry_at" class="error">
          The latest try failed. Next try: {{ formatWhen(webhook.retry_at) }}
        </p>
        <div class="actions-row">
          <button type="button" :aria-expanded="opened === webhook.id" @click="toggleDeliveries(webhook.id)">
            {{ opened === webhook.id ? 'Hide deliveries' : 'Show deliveries' }}
          </button>
          <button type="button" class="secondary" :disabled="pending" @click="setEnabled(webhook, !webhook.enabled)">
            {{ webhook.enabled ? 'Turn off' : 'Turn on' }}
          </button>
          <button type="button" class="danger" :disabled="pending" @click="confirmDelete = webhook.id">
            Delete webhook
          </button>
        </div>
        <div v-if="confirmDelete === webhook.id" class="confirm" role="group" aria-label="Delete this webhook?">
          <p>Delete this webhook? Events that wait are dropped. This cannot be undone.</p>
          <div class="actions-row">
            <button type="button" class="danger" :disabled="pending" @click="remove(webhook)">Yes, delete it</button>
            <button type="button" class="secondary" :disabled="pending" @click="confirmDelete = ''">Cancel</button>
          </div>
        </div>

        <template v-if="opened === webhook.id">
          <p v-if="!deliveries && !actionError" role="status">Loading deliveries…</p>
          <p v-if="deliveries?.length === 0">Nothing was sent in the last 7 days.</p>
          <div v-if="deliveries?.length" class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Event</th>
                  <th scope="col">Record</th>
                  <th scope="col">Result</th>
                  <th scope="col">Tries</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="delivery in deliveries" :key="delivery.id" data-delivery>
                  <td>{{ formatWhen(delivery.time) }}</td>
                  <td>{{ eventLabel(delivery.type) }}</td>
                  <td>{{ delivery.resource_type }} {{ delivery.external_id }}</td>
                  <td>
                    {{ STATUS_LABELS[delivery.status] }}
                    <p v-if="delivery.last_error" class="error">{{ delivery.last_error }}</p>
                  </td>
                  <td>{{ delivery.attempts }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-if="deliveries" class="actions-row">
            <button v-if="nextCursor" type="button" @click="loadDeliveries(webhook.id, nextCursor)">Load more</button>
            <button type="button" class="secondary" @click="refresh">Refresh</button>
          </div>
        </template>
      </section>

      <form @submit.prevent="create">
        <h2>Add a webhook</h2>
        <label>
          Address
          <input
            v-model="url"
            type="url"
            name="webhook-url"
            maxlength="2048"
            autocomplete="off"
            spellcheck="false"
            aria-describedby="record-webhook-hint"
            required
          />
        </label>
        <p id="record-webhook-hint" class="hint">An https address of the other system. Only its host is shown later.</p>
        <fieldset>
          <legend>Resource types</legend>
          <label v-for="name in resources" :key="name" class="inline">
            <input v-model="resourceTypes" type="checkbox" name="resource-type" :value="name" />
            {{ name }}
          </label>
        </fieldset>
        <fieldset>
          <legend>Events</legend>
          <label v-for="event in EVENTS" :key="event.id" class="inline">
            <input v-model="events" type="checkbox" name="event" :value="event.id" />
            {{ event.label }}
          </label>
        </fieldset>
        <button type="submit" :disabled="pending || !canCreate">Add webhook</button>
      </form>
    </template>
  </div>
</template>
