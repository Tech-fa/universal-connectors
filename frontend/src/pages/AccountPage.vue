<script setup lang="ts">
import { computed, ref } from 'vue'
import ApiError from '../components/ApiError.vue'
import { apiSend, asApiError, type ApiRequestError } from '../api/client'
import { useSessionStore } from '../stores/session'

const session = useSessionStore()
const current = ref('')
const next = ref('')
const again = ref('')
const error = ref<ApiRequestError | null>(null)
const pending = ref(false)
const done = ref('')

const mismatch = computed(() => again.value !== '' && again.value !== next.value)

async function changePassword() {
  if (next.value !== again.value) return
  error.value = null
  done.value = ''
  pending.value = true
  try {
    await session.ensure()
    const { ended_sessions: ended } = await apiSend<{ ended_sessions: number }>(
      '/api/auth/password',
      'POST',
      session.csrfToken,
      { current_password: current.value, new_password: next.value },
    )
    const others = ended === 1 ? '1 other session was' : `${ended} other sessions were`
    done.value = `Password changed.${ended > 0 ? ` ${others} signed out.` : ''}`
    current.value = next.value = again.value = ''
  } catch (caught) {
    error.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <section class="account-page">
    <h1>Your account</h1>
    <p>You are signed in as {{ session.email }}.</p>
    <form @submit.prevent="changePassword">
      <h2>Change your password</h2>
      <input type="hidden" name="username" autocomplete="username" :value="session.email" />
      <label>
        Current password
        <input
          v-model="current"
          type="password"
          name="current-password"
          autocomplete="current-password"
          required
        />
      </label>
      <label>
        New password
        <input v-model="next" type="password" name="new-password" autocomplete="new-password" required />
      </label>
      <label>
        New password again
        <input v-model="again" type="password" name="new-password-again" autocomplete="new-password" required />
      </label>
      <p v-if="mismatch" class="error" role="alert">The two new passwords are not the same.</p>
      <p class="hint">You stay signed in here and are signed out everywhere else. Your API keys keep working.</p>
      <ApiError :error="error" />
      <button type="submit" :disabled="pending || mismatch">Change password</button>
      <p v-if="done" role="status">{{ done }}</p>
    </form>
  </section>
</template>
