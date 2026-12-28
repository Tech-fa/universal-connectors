<script setup lang="ts">
import { onMounted } from 'vue'
import ApiError from '../components/ApiError.vue'
import { useConnectorsStore } from '../stores/connectors'

const connectors = useConnectorsStore()

onMounted(() => {
  void connectors.loadList()
})
</script>

<template>
  <section>
    <h1>Connectors</h1>
    <p v-if="connectors.loading" role="status">Loading connectors…</p>
    <ApiError :error="connectors.error" />
    <p v-if="!connectors.loading && !connectors.error && connectors.items.length === 0">
      No connectors are enabled on this install.
    </p>
    <ul v-else-if="!connectors.loading && connectors.items.length > 0" class="catalogue">
      <li v-for="connector in connectors.items" :key="connector.slug">
        <h2>{{ connector.name }}</h2>
        <p>{{ connector.description }}</p>
        <RouterLink class="button-link" :to="`/connectors/${connector.slug}/start`">Start</RouterLink>
      </li>
    </ul>
  </section>
</template>
