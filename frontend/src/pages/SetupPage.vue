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
    const response = await postJson('/api/auth/setup', {
      email: email.value,
      password: password.value,
    })
    if (response.status === 409 || response.status === 403) {
      error.value = 'Setup is already complete. Sign in instead.'
      await router.replace({ name: 'sign-in' })
      return
    }
    if (!response.ok) {
      error.value = 'Could not create the first admin.'
      return
    }
    await router.replace({ name: 'dashboard' })
  } catch {
    error.value = 'Could not create the first admin.'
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
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <button type="submit" :disabled="pending">Create admin</button>
    </form>
  </main>
</template>
