<script setup lang="ts">
import { onMounted } from 'vue'
import ApiError from '../components/ApiError.vue'
import FirstRun from '../components/FirstRun.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { INTEGRATION_STATUSES, statusLook } from '../status'
import { useIntegrationsStore } from '../stores/integrations'

const integrations = useIntegrationsStore()

onMounted(() => {
  void integrations.loadList()
})

function errorHint(
  hint: string | null,
  lastTestHint: string | undefined,
  warningHint: string | undefined,
): string {
  return hint || lastTestHint || warningHint || ''
}
</script>

<template>
  <section>
    <h1>Dashboard</h1>
    <FirstRun />
    <p v-if="integrations.loading" role="status">Loading integrations…</p>
    <ApiError :error="integrations.error" />
    <template v-if="!integrations.loading && !integrations.error">
      <h2>Integrations by status</h2>
      <p v-if="integrations.items.length === 0">No integrations yet. Start one from the catalogue.</p>
      <ul v-else class="status-counts">
        <li v-for="status in INTEGRATION_STATUSES" :key="status">
          <StatusBadge :status="status" />
          <span class="count" :data-status="status">{{ integrations.counts[status] ?? 0 }}</span>
          <span class="visually-hidden">{{ statusLook(status).label }}</span>
        </li>
      </ul>

      <h2>Recent errors</h2>
      <p v-if="integrations.recentErrors.length === 0">No recent errors.</p>
      <ul v-else class="error-list">
        <li v-for="item in integrations.recentErrors" :key="item.id">
          <p>
            <RouterLink :to="`/integrations/${item.id}`">{{ item.name }}</RouterLink>
            <StatusBadge :status="item.status" />
          </p>
          <p v-if="item.last_error" class="error">{{ item.last_error }}</p>
          <p
            v-if="
              errorHint(
                item.last_error_hint,
                item.last_test?.problems?.[0]?.hint,
                item.last_test?.warnings?.[0]?.hint,
              )
            "
            class="hint"
          >
            {{
              errorHint(
                item.last_error_hint,
                item.last_test?.problems?.[0]?.hint,
                item.last_test?.warnings?.[0]?.hint,
              )
            }}
          </p>
        </li>
      </ul>

      <h2>Your integrations</h2>
      <p v-if="integrations.items.length === 0">Nothing to show.</p>
      <ul v-else class="integration-list">
        <li v-for="item in integrations.items" :key="item.id">
          <RouterLink :to="`/integrations/${item.id}`">{{ item.name }}</RouterLink>
          <StatusBadge :status="item.status" />
        </li>
      </ul>
    </template>
  </section>
</template>
