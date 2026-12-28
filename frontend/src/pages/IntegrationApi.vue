<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ApiError from '../components/ApiError.vue'
import { apiGet, ApiRequestError, asApiError } from '../api/client'
import type { IntegrationDocument } from '../api/types'

const props = defineProps<{ integrationId: string; connectorSlug: string }>()

const description = ref<IntegrationDocument | null>(null)
const loading = ref(false)
const error = ref<ApiRequestError | null>(null)
const copied = ref('')
let request = 0

const base = computed(() => `/${props.connectorSlug}-integration/${props.integrationId}`)

const examples = computed(() =>
  Object.entries(description.value?.paths ?? {}).flatMap(([path, item]) =>
    Object.entries(item).flatMap(([method, operation]) =>
      (operation['x-codeSamples'] ?? []).map((sample) => ({
        id: `${method} ${path} ${sample.label}`,
        title: operation.summary,
        call: `${method.toUpperCase()} ${path}`,
        label: sample.label,
        command: sample.source,
      })),
    ),
  ),
)

// The server gives no command when none would work.
const withoutCommand = computed(() =>
  Object.entries(description.value?.paths ?? {}).flatMap(([path, item]) =>
    Object.entries(item)
      .filter(([, operation]) => !operation['x-codeSamples']?.length)
      .map(([method, operation]) => ({
        call: `${method.toUpperCase()} ${path}`,
        title: operation.summary,
        reason: path.includes('{external_id}')
          ? 'The command appears here when a record is stored. Sync the integration, then open this tab again.'
          : 'There is no command for this endpoint. See the API docs of this integration.',
      })),
  ),
)

async function load() {
  const current = ++request
  loading.value = true
  error.value = null
  copied.value = ''
  description.value = null
  try {
    const loaded = await apiGet<IntegrationDocument>(`${base.value}/openapi.json`)
    if (current === request) description.value = loaded
  } catch (caught) {
    if (current === request) error.value = asApiError(caught)
  } finally {
    if (current === request) loading.value = false
  }
}

async function copy(example: { id: string; command: string }) {
  error.value = null
  copied.value = ''
  try {
    await navigator.clipboard.writeText(example.command)
    copied.value = example.id
  } catch {
    error.value = new ApiRequestError(
      0,
      'internal_error',
      'The command could not be copied.',
      'Select the text of the command and copy it.',
    )
  }
}

watch(base, () => void load(), { immediate: true })
</script>

<template>
  <div>
    <p>
      Copy a command, put an <RouterLink to="/keys">API key</RouterLink> that reaches this integration in place of
      <code>YOUR_API_KEY</code>, and run it.
      <a :href="`${base}/docs`" target="_blank" rel="noopener">Open the API docs of this integration</a>
    </p>
    <p v-if="loading" role="status">Loading examples…</p>
    <ApiError :error="error" />
    <p v-if="description && examples.length === 0 && withoutCommand.length === 0">This integration has no endpoints.</p>
    <section v-for="example in examples" :key="example.id" class="record-view" data-example>
      <h2>{{ example.title }}</h2>
      <p>
        <code class="call">{{ example.call }}</code>
      </p>
      <pre>{{ example.command }}</pre>
      <button
        type="button"
        :aria-label="`Copy: ${example.title} (${example.label})`"
        @click="copy(example)"
      >
        Copy
      </button>
      <span v-if="copied === example.id" role="status" class="muted">Copied.</span>
    </section>
    <section v-for="item in withoutCommand" :key="item.call" class="record-view" data-without-command>
      <h2>{{ item.title }}</h2>
      <p>
        <code class="call">{{ item.call }}</code>
      </p>
      <p class="muted">{{ item.reason }}</p>
    </section>
  </div>
</template>

<style scoped>
.call {
  word-break: break-all;
}
</style>
