<script setup lang="ts">
import type { ApiRequestError } from '../api/client'

defineProps<{ error: ApiRequestError | null }>()
</script>

<template>
  <div v-if="error" class="error-block" role="alert">
    <p class="error">{{ error.message }}</p>
    <p v-if="error.hint" class="hint">{{ error.hint }}</p>
  </div>
</template>
