<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import { asApiError, readApiError, type ApiRequestError } from '../api/client'
import { postJson } from '../auth'
import { useSessionStore } from '../stores/session'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()

// The token is behind #, which a browser does not send to a server.
const token = computed(() => route.hash.slice(1))
const email = ref('')
const password = ref('')
const again = ref('')
const loading = ref(true)
const linkError = ref<ApiRequestError | null>(null)
const error = ref<ApiRequestError | null>(null)
const pending = ref(false)

const mismatch = computed(() => again.value !== '' && again.value !== password.value)

async function openLink() {
  loading.value = true
  linkError.value = null
  error.value = null
  email.value = ''
  try {
    await session.load()
    // An empty token would be a form error. A link without one is an incomplete link.
    const response = await postJson('/api/auth/invite', { token: token.value || '-' })
    if (!response.ok) throw await readApiError(response)
    email.value = ((await response.json()) as { email: string }).email
  } catch (caught) {
    linkError.value = asApiError(caught)
  } finally {
    loading.value = false
  }
}

watch(token, openLink, { immediate: true })

async function signOut() {
  error.value = null
  try {
    await session.signOut()
  } catch (caught) {
    error.value = asApiError(caught)
  }
}

async function join() {
  if (password.value !== again.value) return
  error.value = null
  pending.value = true
  try {
    const response = await postJson('/api/auth/accept-invite', { token: token.value, password: password.value })
    if (!response.ok) throw await readApiError(response)
    await session.load()
    await router.replace({ name: 'dashboard' })
  } catch (caught) {
    error.value = asApiError(caught)
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <main class="auth-page">
    <h1>Join Universal Connectors</h1>
    <p v-if="loading" role="status">Checking the invite…</p>
    <template v-else-if="linkError">
      <ApiError :error="linkError" />
      <p><RouterLink to="/sign-in">Go to sign in</RouterLink></p>
    </template>
    <template v-else-if="session.signedIn">
      <p>
        This invite is for {{ email }}, and you are signed in as {{ session.email }}. Sign out to use it here,
        or send the link to {{ email }}.
      </p>
      <ApiError :error="error" />
      <button type="button" @click="signOut">Sign out</button>
    </template>
    <template v-else>
      <p>Choose a password for {{ email }}. You sign in with this email from now on.</p>
      <form @submit.prevent="join">
        <input type="hidden" name="username" autocomplete="username" :value="email" />
        <label>
          Password
          <input v-model="password" type="password" name="password" autocomplete="new-password" required />
        </label>
        <label>
          Password again
          <input v-model="again" type="password" name="password-again" autocomplete="new-password" required />
        </label>
        <p v-if="mismatch" class="error" role="alert">The two passwords are not the same.</p>
        <ApiError :error="error" />
        <button type="submit" :disabled="pending || mismatch">Create my account</button>
      </form>
    </template>
  </main>
</template>
