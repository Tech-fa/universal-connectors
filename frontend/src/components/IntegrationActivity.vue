<script setup lang="ts">
import { ref, watch } from 'vue'
import ApiError from './ApiError.vue'
import StatusBadge from './StatusBadge.vue'
import { asApiError, fetchAll, type ApiRequestError } from '../api/client'
import type { ApiCall, StatusChange, SyncRun } from '../api/types'

const props = defineProps<{
  integrationId: string
  kind: 'status' | 'runs' | 'calls'
  refresh?: number
}>()

const items = ref<(StatusChange | SyncRun | ApiCall)[]>([])
const errorsOnly = ref(false)
const loading = ref(false)
const error = ref<ApiRequestError | null>(null)

function formatWhen(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  const query = new URLSearchParams({ kind: props.kind })
  if (errorsOnly.value) query.set('errors', 'true')
  try {
    items.value = await fetchAll(`/api/integrations/${props.integrationId}/activity?${query}`)
  } catch (caught) {
    error.value = asApiError(caught)
    items.value = []
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.integrationId, props.kind, props.refresh, errorsOnly.value] as const,
  () => {
    void load()
  },
  { immediate: true },
)

function asStatus(item: StatusChange | SyncRun | ApiCall): StatusChange {
  return item as StatusChange
}

function asRun(item: StatusChange | SyncRun | ApiCall): SyncRun {
  return item as SyncRun
}

function asCall(item: StatusChange | SyncRun | ApiCall): ApiCall {
  return item as ApiCall
}

function formatProgress(run: SyncRun): string {
  if (run.progress_done == null || run.progress_total == null) return '—'
  return `${run.progress_done} / ${run.progress_total}`
}
</script>

<template>
  <div class="activity-block">
    <label class="inline">
      <input v-model="errorsOnly" type="checkbox" name="errors-only" />
      Errors only
    </label>
    <p v-if="loading" role="status">Loading activity…</p>
    <ApiError :error="error" />
    <p v-if="!loading && !error && items.length === 0">
      {{ errorsOnly ? 'No matching errors.' : 'No activity yet.' }}
    </p>

    <div v-if="!loading && kind === 'status' && items.length > 0" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>When</th>
            <th>From</th>
            <th>To</th>
            <th>Reason</th>
            <th>Hint</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id">
            <td>{{ formatWhen(asStatus(item).changed_at) }}</td>
            <td>{{ asStatus(item).old_status ?? '—' }}</td>
            <td><StatusBadge :status="asStatus(item).new_status" /></td>
            <td>{{ asStatus(item).reason }}</td>
            <td>{{ asStatus(item).fix_hint ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="!loading && kind === 'runs' && items.length > 0" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Started</th>
            <th>Ended</th>
            <th>Resource</th>
            <th>Mode</th>
            <th>Status</th>
            <th>Attempt</th>
            <th>Added</th>
            <th>Updated</th>
            <th>Deleted</th>
            <th>Progress</th>
            <th>Error</th>
            <th>Hint</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id">
            <td>{{ formatWhen(asRun(item).started_at ?? asRun(item).created_at) }}</td>
            <td>{{ formatWhen(asRun(item).ended_at) }}</td>
            <td>{{ asRun(item).resource ?? '—' }}</td>
            <td>{{ asRun(item).mode }}</td>
            <td><StatusBadge :status="asRun(item).status" /></td>
            <td>{{ asRun(item).attempt }}</td>
            <td>{{ asRun(item).records_added }}</td>
            <td>{{ asRun(item).records_updated }}</td>
            <td>{{ asRun(item).records_deleted }}</td>
            <td>{{ formatProgress(asRun(item)) }}</td>
            <td>{{ asRun(item).error ?? '—' }}</td>
            <td>{{ asRun(item).hint ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="!loading && kind === 'calls' && items.length > 0" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Method</th>
            <th>Path</th>
            <th>Status</th>
            <th>Duration</th>
            <th>Request id</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id">
            <td>{{ formatWhen(asCall(item).time) }}</td>
            <td>{{ asCall(item).method }}</td>
            <td><code>{{ asCall(item).path }}</code></td>
            <td>{{ asCall(item).status }}</td>
            <td>{{ asCall(item).duration_ms }} ms</td>
            <td><code>{{ asCall(item).request_id }}</code></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
