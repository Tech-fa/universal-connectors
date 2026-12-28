<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { postJson } from '../auth'

const router = useRouter()
const email = ref('')
const password = ref('')
const error = ref('')
const pending = ref(false)

async function onSubmit() {
  error.value = ''
  pending.value = true
  try {
    const response = await postJson('/api/auth/sign-in', {
      email: email.value,
      password: password.value,
    })
    if (response.status === 429) {
      error.value = 'Too many sign-in attempts. Try again later.'
      return
    }
    if (!response.ok) {
      try {
        const body = (await response.json()) as { error?: { message?: string; hint?: string } }
        error.value = body.error?.message ?? 'Email or password is incorrect.'
        if (body.error?.hint) error.value = `${error.value} ${body.error.hint}`
      } catch {
        error.value = 'Email or password is incorrect.'
      }
      return
    }
    await router.replace({ name: 'dashboard' })
  } catch {
    error.value = 'Could not sign in. Try again.'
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
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <button type="submit" :disabled="pending">{{ pending ? 'Signing in…' : 'Sign in' }}</button>
    </form>
  </main>
</template>
