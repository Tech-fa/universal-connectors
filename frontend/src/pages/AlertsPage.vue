<script setup lang="ts">
import { computed, onMounted, ref, useTemplateRef } from 'vue'
import ApiError from '../components/ApiError.vue'
import { apiGet, apiSend, asApiError, type ApiRequestError } from '../api/client'
import type { AlertSettings, AlertTest } from '../api/types'
import { useSessionStore } from '../stores/session'

const session = useSessionStore()
const settings = ref<AlertSettings | null>(null)
const url = ref('')
const loadError = ref<ApiRequestError | null>(null)
const actionError = ref<ApiRequestError | null>(null)
const pending = ref(false)
const confirmOff = ref(false)
const done = ref('')
const heading = useTemplateRef<HTMLElement>('heading')
const test = ref<AlertTest | null>(null)

const host = computed(() => settings.value?.webhook_host)

function formatWhen(value: string): string {
  return new Date(value).toLocaleString()
}

async function load() {
  settings.value = await apiGet<AlertSettings>('/api/alerts')
}

async function open() {
  loadError.value = null
  try {
    await load()
  } catch (caught) {
    loadError.value = asApiError(caught)
  }
}

onMounted(open)

async function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  await session.ensure()
  return apiSend<T>(path, method, session.csrfToken, body)
}

async function run(action: () => Promise<void>) {
  actionError.value = null
  done.value = ''
  test.value = null
  pending.value = true
  try {
    await action()
  } catch (caught) {
    actionError.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

function save() {
  return run(async () => {
    settings.value = await send<AlertSettings>('/api/alerts', 'PUT', { webhook_url: url.value.trim() })
    url.value = ''
    done.value = 'The address is saved. Send a test alert to check it.'
  })
}

function sendTest() {
  return run(async () => {
    test.value = await send<AlertTest>('/api/alerts/test', 'POST')
    await load()
  })
}

function turnOff() {
  return run(async () => {
    settings.value = await send<AlertSettings>('/api/alerts', 'DELETE')
    confirmOff.value = false
    done.value = 'Alerts are turned off.'
    heading.value?.focus() // the button that had the focus is gone
  })
}
</script>

<template>
  <section>
    <h1 ref="heading" tabindex="-1">Alerts</h1>
    <p>
      Get a message in your chat tool when an integration stops working, and one when it works again. A failure that is
      over within 5 minutes is not sent.
    </p>
    <p v-if="!settings && !loadError" role="status">Loading alerts…</p>
    <template v-if="loadError">
      <ApiError :error="loadError" />
      <button type="button" @click="open">Try again</button>
    </template>

    <template v-if="settings">
      <template v-if="settings.enabled">
        <h2>Alerts are on</h2>
        <p v-if="host">Messages go to <strong>{{ host }}</strong>. The rest of the address is not shown again.</p>
        <p v-else class="error">The saved address cannot be read. Save it again.</p>
        <p v-if="settings.last_sent_at">Last message accepted: {{ formatWhen(settings.last_sent_at) }}</p>
        <p v-if="settings.last_error && settings.last_error_at" class="error" data-last-error>
          The latest message was not accepted ({{ formatWhen(settings.last_error_at) }}): {{ settings.last_error }}
        </p>
        <div class="actions-row">
          <button type="button" :disabled="pending" @click="sendTest">Send a test alert</button>
          <button type="button" class="secondary" :disabled="pending" @click="confirmOff = true">Turn off</button>
        </div>
        <div v-if="confirmOff" class="confirm" role="group" aria-labelledby="alerts-off-title">
          <h2 id="alerts-off-title">Turn off alerts?</h2>
          <p>The address is deleted, and nobody is told when an integration stops working.</p>
          <div class="actions-row">
            <button type="button" class="danger" :disabled="pending" @click="turnOff">Turn off alerts</button>
            <button type="button" class="secondary" :disabled="pending" @click="confirmOff = false">Cancel</button>
          </div>
        </div>
      </template>
      <p v-else>Alerts are off.</p>

      <div role="status">
        <p v-if="done">{{ done }}</p>
        <p v-if="test?.ok">{{ test.message }}</p>
      </div>
      <div v-if="test && !test.ok" class="error-block" role="alert">
        <p class="error">{{ test.message }}</p>
        <p v-if="test.hint" class="hint">{{ test.hint }}</p>
      </div>
      <ApiError :error="actionError" />

      <form @submit.prevent="save">
        <h2>{{ settings.enabled ? 'Change the address' : 'Turn on alerts' }}</h2>
        <label>
          Webhook address
          <input
            v-model="url"
            type="url"
            name="webhook-url"
            maxlength="2048"
            autocomplete="off"
            spellcheck="false"
            aria-describedby="webhook-url-hint"
            required
          />
        </label>
        <p id="webhook-url-hint" class="hint">
          Create an incoming webhook in Slack, Discord, Mattermost or Google Chat, and paste its https address here.
        </p>
        <button type="submit" :disabled="pending || !url.trim()">Save</button>
      </form>
    </template>
  </section>
</template>
