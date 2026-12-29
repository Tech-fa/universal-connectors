<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import ApiError from './ApiError.vue'
import { apiGet, ApiRequestError, apiSend, asApiError } from '../api/client'
import type { FirstRun, FirstRunStep, IntegrationDocument } from '../api/types'
import { useSessionStore } from '../stores/session'

const SETTINGS_PAGE =
  'https://github.com/Tech-fa/universal-connectors/blob/main/docs/knowledge/settings.md#required-to-start'

const session = useSessionStore()
const state = ref<FirstRun | null>(null)
const command = ref('')
const error = ref<ApiRequestError | null>(null)
const copied = ref(false)
const pending = ref(false)
let commandFor = ''
let request = 0

const visible = computed(() => state.value !== null && !state.value.done && !state.value.dismissed)
const keyMade = computed(() => isDone('api_key'))

function isDone(name: FirstRunStep['name']): boolean {
  return state.value?.steps.some((step) => step.name === name && step.done) ?? false
}

async function load() {
  const current = ++request
  error.value = null
  try {
    const loaded = await apiGet<FirstRun>('/api/first-run')
    if (current !== request) return
    state.value = loaded
    if (visible.value && !isDone('first_call')) await loadCommand(current)
  } catch (caught) {
    if (current === request) error.value = asApiError(caught)
  }
}

/** Take the command from the docs of the integration, as the API tab does. */
async function loadCommand(current: number) {
  const integration = state.value?.integration
  const base = integration ? `/${integration.connector_slug}-integration/${integration.id}` : ''
  if (base === commandFor) return
  command.value = ''
  copied.value = false
  commandFor = ''
  if (!base) return
  const description = await apiGet<IntegrationDocument>(`${base}/openapi.json`)
  if (current !== request) return
  command.value = readCommand(description, `${base}/records/{resource}`)
  commandFor = base
}

/** Prefer stored records: that call does not depend on the provider. */
function readCommand(description: IntegrationDocument, preferred: string): string {
  const paths = [preferred, ...Object.keys(description.paths)]
  for (const path of paths) {
    const sample = description.paths[path]?.get?.['x-codeSamples']?.[0]
    if (sample) return sample.source
  }
  return ''
}

async function copy() {
  error.value = null
  copied.value = false
  try {
    await navigator.clipboard.writeText(command.value)
    copied.value = true
  } catch {
    error.value = new ApiRequestError(
      0,
      'internal_error',
      'The command could not be copied.',
      'Select the text of the command and copy it.',
    )
  }
}

async function dismiss() {
  error.value = null
  pending.value = true
  try {
    await session.ensure()
    const saved = await apiSend<FirstRun>('/api/first-run/dismiss', 'POST', session.csrfToken)
    request += 1 // an answer that is still on its way is older than this one
    state.value = saved
  } catch (caught) {
    error.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}

// The first call is made in a terminal, so look again when the person comes back to this window.
function refresh() {
  if (visible.value) void load()
}

onMounted(() => {
  void load()
  window.addEventListener('focus', refresh)
})
onBeforeUnmount(() => window.removeEventListener('focus', refresh))
</script>

<template>
  <ApiError v-if="!visible" :error="error" />
  <section v-else-if="state" class="first-run" aria-labelledby="first-run-title">
    <h2 id="first-run-title">Get started</h2>
    <ol>
      <li v-for="step in state.steps" :key="step.name" :data-step="step.name" :data-done="step.done">
        <template v-if="step.name === 'public_url'">
          <h3>Set the public address <span class="state">{{ step.done ? '✓ Done' : 'To do' }}</span></h3>
          <template v-if="!step.done">
            <p>
              The address is <code>{{ state.public_url }}</code>, which works only on the computer that runs the app.
              Set <code>PUBLIC_URL</code> to the address other computers use, then restart the app.
            </p>
            <a class="button-link" :href="SETTINGS_PAGE" target="_blank" rel="noopener">Read about the setting</a>
          </template>
        </template>

        <template v-else-if="step.name === 'integration'">
          <h3>Connect the first integration <span class="state">{{ step.done ? '✓ Done' : 'To do' }}</span></h3>
          <template v-if="!step.done">
            <p>Choose a connector, fill in its form and connect the account.</p>
            <RouterLink class="button-link" to="/connectors">Choose a connector</RouterLink>
          </template>
        </template>

        <template v-else-if="step.name === 'api_key'">
          <h3>Make the first API key <span class="state">{{ step.done ? '✓ Done' : 'To do' }}</span></h3>
          <template v-if="!step.done">
            <p>A program sends an API key with every call. Give the key the read permission.</p>
            <RouterLink class="button-link" to="/keys">Make an API key</RouterLink>
          </template>
        </template>

        <template v-else>
          <h3>Make the first call <span class="state">{{ step.done ? '✓ Done' : 'To do' }}</span></h3>
          <template v-if="!step.done">
            <template v-if="command && keyMade">
              <p>Put your API key in place of <code>YOUR_API_KEY</code> and run this command in a terminal.</p>
              <pre>{{ command }}</pre>
              <button type="button" @click="copy">Copy</button>
              <span v-if="copied" role="status" class="muted">Copied.</span>
            </template>
            <p v-else>The command appears here when an integration is active and an API key is made.</p>
            <RouterLink
              v-if="state.integration"
              class="button-link secondary"
              :to="`/integrations/${state.integration.id}?tab=api`"
            >
              See all calls
            </RouterLink>
            <RouterLink v-else class="button-link secondary" to="/connectors">Connect an integration</RouterLink>
          </template>
        </template>
      </li>
    </ol>
    <ApiError :error="error" />
    <button type="button" class="secondary" :disabled="pending" @click="dismiss">Dismiss for everyone</button>
  </section>
</template>

<style scoped>
.first-run {
  padding: 1rem;
  border: 1px solid var(--line);
  background: var(--surface);
}

.first-run h2 {
  margin-top: 0;
}

h3 {
  margin: 0;
  font-size: 1rem;
}

ol {
  display: grid;
  gap: 1rem;
  padding-left: 1.2rem;
}

.state {
  margin-left: 0.5rem;
  color: var(--muted);
  font-weight: 400;
}

[data-done='true'] .state {
  color: var(--status-active);
}

code {
  word-break: break-all;
}

pre {
  overflow: auto;
  padding: 0.75rem;
  border: 1px solid var(--line-soft);
  white-space: pre-wrap;
  word-break: break-word;
}

.button-link.secondary {
  margin-left: 0.5rem;
}

p + .button-link.secondary {
  margin-left: 0;
}
</style>
