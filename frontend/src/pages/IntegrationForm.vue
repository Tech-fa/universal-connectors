<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import SchemaForm from '../components/SchemaForm.vue'
import { ApiRequestError, asApiError } from '../api/client'
import { fieldErrorsFromDetails } from '../form/schema'
import { useConnectorsStore } from '../stores/connectors'
import { useIntegrationsStore } from '../stores/integrations'

const route = useRoute()
const router = useRouter()
const connectors = useConnectorsStore()
const integrations = useIntegrationsStore()

const loading = ref(true)
const pending = ref(false)
const formDirty = ref(false)
const savedName = ref('')
const notice = ref('')
const actionError = ref<ApiRequestError | null>(null)
const fieldErrors = ref<Record<string, string>>({})
const testWarnings = ref<{ field: string; message: string; hint: string }[]>([])
const values = ref<Record<string, unknown>>({})
const name = ref('')
const savedId = ref<string | null>(null)
const formRef = ref<{ markClean: () => void } | null>(null)
const dirty = computed(() => formDirty.value || name.value !== savedName.value)

const editing = computed(() => Boolean(route.params.id) || Boolean(savedId.value))
const title = computed(() => (editing.value ? 'Edit integration' : 'Start integration'))
const schema = computed(() => connectors.current?.form_schema ?? { properties: {} })
const oauth = computed(() => Boolean(connectors.current?.oauth))
const redirectUrl = computed(() => {
  const hints = schema.value['x-ui']
  if (hints && typeof hints === 'object' && 'redirect_url' in hints) {
    const value = (hints as { redirect_url?: unknown }).redirect_url
    return typeof value === 'string' ? value : null
  }
  return null
})
const reconnect = computed(() => {
  const status = integrations.current?.status
  return status === 'disconnected' || status === 'error'
})
const allowDraft = computed(() => !integrations.current || integrations.current.status === 'draft')
const integrationId = computed(() => savedId.value || (route.params.id ? String(route.params.id) : null))

async function load() {
  loading.value = true
  actionError.value = null
  fieldErrors.value = {}
  notice.value = ''
  formDirty.value = false
  savedId.value = route.params.id ? String(route.params.id) : null
  if (route.params.id) {
    await integrations.loadOne(String(route.params.id))
    if (integrations.current) {
      await connectors.loadOne(integrations.current.connector_slug)
      values.value = { ...(integrations.current.settings ?? {}) }
      name.value = integrations.current.name
    }
  } else {
    integrations.current = null
    await connectors.loadOne(String(route.params.slug))
    values.value = {}
    name.value = connectors.current?.name ?? ''
  }
  savedName.value = name.value
  loading.value = false
}

onMounted(() => {
  void load()
  window.addEventListener('beforeunload', onBeforeUnload)
})

onUnmounted(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
})

watch(
  () => [route.params.id, route.params.slug],
  () => {
    void load()
  },
)

function onBeforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

onBeforeRouteLeave(() => {
  if (!dirty.value) return true
  return window.confirm('You have unsaved changes. Leave this page?')
})

function applyCaught(caught: unknown): void {
  const error = asApiError(caught)
  const mapped = fieldErrorsFromDetails(error.details)
  if (Object.keys(mapped).length > 0) {
    fieldErrors.value = mapped
    actionError.value = null
    return
  }
  actionError.value = error
}

function applyTestProblems(result: { ok?: boolean; problems?: { field: string; message: string }[] } | null) {
  if (!result || result.ok !== false) return
  const mapped: Record<string, string> = {}
  for (const problem of result.problems ?? []) {
    if (problem.field && problem.message) mapped[problem.field] = problem.message
  }
  fieldErrors.value = mapped
}

async function persist(draft: boolean, settings: Record<string, unknown>) {
  pending.value = true
  actionError.value = null
  fieldErrors.value = {}
  testWarnings.value = []
  notice.value = ''
  try {
    const body = {
      settings,
      name: name.value.trim() || connectors.current?.name,
      draft,
    }
    const saved = integrationId.value
      ? await integrations.update(integrationId.value, body)
      : await integrations.create({
          connector_slug: String(route.params.slug || connectors.current?.slug),
          ...body,
        })
    savedId.value = saved.id
    values.value = { ...(saved.settings ?? {}) }
    name.value = saved.name
    savedName.value = saved.name
    formDirty.value = false
    formRef.value?.markClean()
    applyTestProblems(saved.last_test)
    if (saved.test && saved.test.ok === false) applyTestProblems(saved.test)
    const warnings = saved.test?.warnings ?? saved.last_test?.warnings ?? []
    testWarnings.value = warnings
    notice.value = draft ? 'Draft saved.' : 'Saved.'
    return saved
  } catch (caught) {
    applyCaught(caught)
    return null
  } finally {
    pending.value = false
  }
}

async function onSave(payload: { draft: boolean; settings: Record<string, unknown> }) {
  const saved = await persist(payload.draft, payload.settings)
  if (saved && !route.params.id) {
    formDirty.value = false
    await router.replace(`/integrations/${saved.id}/edit`)
  }
}

async function onConnect(payload: { settings: Record<string, unknown> }) {
  const saved = await persist(false, payload.settings)
  if (!saved) return
  pending.value = true
  try {
    const url = await integrations.connect(saved.id)
    if (url) window.location.assign(url)
  } catch (caught) {
    applyCaught(caught)
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <section>
    <h1>{{ title }}</h1>
    <p v-if="loading" role="status">Loading…</p>
    <ApiError :error="integrations.error || connectors.error || actionError" />
    <p v-if="notice" role="status">{{ notice }}</p>
    <div v-if="testWarnings.length" class="error-block">
      <p v-for="warning in testWarnings" :key="warning.field + warning.message">
        <span>{{ warning.message }}</span>
        <span v-if="warning.hint" class="hint"> {{ warning.hint }}</span>
      </p>
    </div>
    <template v-if="!loading && connectors.current">
      <p>{{ connectors.current.name }}</p>
      <p v-if="integrations.current">
        Editing {{ integrations.current.name }}.
        <RouterLink :to="`/integrations/${integrations.current.id}`">Back to the integration</RouterLink>
      </p>
      <label>
        Name
        <input v-model="name" name="integration-name" maxlength="255" />
      </label>
      <SchemaForm
        ref="formRef"
        :model-value="values"
        :schema="schema"
        :errors="fieldErrors"
        :oauth="oauth"
        :redirect-url="redirectUrl"
        :reconnect="reconnect"
        :pending="pending"
        :allow-draft="allowDraft"
        @save="onSave"
        @connect="onConnect"
        @dirty="formDirty = $event"
      />
    </template>
    <p v-if="!loading && !connectors.current && !connectors.error && !integrations.error">
      This connector could not be opened.
    </p>
  </section>
</template>
