<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import { useConnectorsStore } from '../stores/connectors'
import { useIntegrationsStore } from '../stores/integrations'

const route = useRoute()
const connectors = useConnectorsStore()
const integrations = useIntegrationsStore()
const loading = ref(true)

const editing = computed(() => Boolean(route.params.id))
const title = computed(() => (editing.value ? 'Edit integration' : 'Start integration'))

async function load() {
  loading.value = true
  if (editing.value) {
    await integrations.loadOne(String(route.params.id))
    if (integrations.current) {
      await connectors.loadOne(integrations.current.connector_slug)
    }
  } else {
    await connectors.loadOne(String(route.params.slug))
  }
  loading.value = false
}

onMounted(() => {
  void load()
})

watch(
  () => [route.params.id, route.params.slug],
  () => {
    void load()
  },
)
</script>

<template>
  <section>
    <h1>{{ title }}</h1>
    <p v-if="loading" role="status">Loading…</p>
    <ApiError :error="integrations.error || connectors.error" />
    <template v-if="!loading && connectors.current">
      <p>
        {{ connectors.current.name }}. The form for this connector is drawn on this page in a later
        change.
      </p>
      <p v-if="integrations.current">
        Editing {{ integrations.current.name }}.
        <RouterLink :to="`/integrations/${integrations.current.id}`">Back to the integration</RouterLink>
      </p>
    </template>
    <p v-if="!loading && !connectors.current && !connectors.error && !integrations.error">
      This connector could not be opened.
    </p>
  </section>
</template>
