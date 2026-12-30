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
    const response = await postJson('/api/auth/sign-in', {
      email: email.value,
      password: password.value,
    })
    if (!response.ok) {
      error.value = await readApiError(response)
      return
    }
    // The store may still hold an earlier session, whose CSRF token no longer works.
    await session.load()
    await router.replace({ name: 'dashboard' })
  } catch {
    error.value = new ApiRequestError(0, 'internal_error', 'Could not sign in.', 'Try again.')
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <main class="auth-page">
    <h1>Sign in</h1>
    <p>Universal Connectors requires an account to open management screens.</p>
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
          autocomplete="current-password"
          required
        />
      </label>
      <ApiError :error="error" />
      <button type="submit" :disabled="pending">{{ pending ? 'Signing in…' : 'Sign in' }}</button>
    </form>
  </main>
</template>
