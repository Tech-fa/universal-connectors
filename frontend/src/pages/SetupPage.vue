<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import { ApiRequestError, readApiError } from '../api/client'
import { postJson } from '../auth'
import { useSessionStore } from '../stores/session'

const router = useRouter()
const session = useSessionStore()
const email = ref('')
const password = ref('')
const error = ref<ApiRequestError | null>(null)
const pending = ref(false)

async function onSubmit() {
  error.value = null
  pending.value = true
  try {
    const response = await postJson('/api/auth/setup', {
      email: email.value,
      password: password.value,
    })
    if (response.status === 409 || response.status === 403) {
      error.value = await readApiError(response)
      await router.replace({ name: 'sign-in' })
      return
    }
    if (!response.ok) {
      error.value = await readApiError(response)
      return
    }
    // The store may still hold an earlier session, whose CSRF token no longer works.
    await session.load()
    await router.replace({ name: 'dashboard' })
  } catch {
    error.value = new ApiRequestError(
      0,
      'internal_error',
      'Could not create the first admin.',
      'Try again.',
    )
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <main class="auth-page">
    <h1>Create the first admin</h1>
    <p>No users exist yet. Set the admin email and password for this install.</p>
    <form @submit.prevent="onSubmit">
      <label>
        Email
        <input v-model="email" type="email" name="email" autocomplete="username" required />
      </label>
      <label>
        Password
        <input
          v-model="password"
          type="password"
          name="password"
          autocomplete="new-password"
          required
        />
      </label>
      <ApiError :error="error" />
      <button type="submit" :disabled="pending">Create admin</button>
    </form>
  </main>
</template>
