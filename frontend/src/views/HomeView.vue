<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { fetchSession, postJson } from '../auth'

const router = useRouter()
const email = ref('')
const csrfToken = ref('')
const error = ref('')

onMounted(async () => {
  const session = await fetchSession()
  email.value = session.email ?? ''
  csrfToken.value = session.csrf_token ?? ''
})

async function signOut() {
  error.value = ''
  const response = await postJson('/api/auth/sign-out', {}, csrfToken.value)
  if (!response.ok) {
    error.value = 'Could not sign out.'
    return
  }
  await router.replace({ name: 'sign-in' })
}
</script>

<template>
  <main>
    <h1>Universal Connectors</h1>
    <p v-if="email">Signed in as {{ email }}.</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p><RouterLink to="/keys">API keys</RouterLink></p>
    <p><RouterLink to="/activity">Activity log</RouterLink></p>
    <button type="button" @click="signOut">Sign out</button>
  </main>
</template>
