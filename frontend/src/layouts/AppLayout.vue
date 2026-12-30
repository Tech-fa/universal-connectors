<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import { asApiError, type ApiRequestError } from '../api/client'
import { useSessionStore } from '../stores/session'

const router = useRouter()
const session = useSessionStore()
const signOutError = ref<ApiRequestError | null>(null)
const menuOpen = ref(false)

onMounted(() => {
  if (!session.loaded) void session.load()
})

async function signOut() {
  signOutError.value = null
  try {
    await session.signOut()
    await router.replace({ name: 'sign-in' })
  } catch (caught) {
    signOutError.value = asApiError(caught)
  }
}
</script>

<template>
  <div class="app-shell">
    <a class="skip-link" href="#content">Skip to content</a>
    <header class="app-header">
      <p class="brand">
        <RouterLink to="/">Universal Connectors</RouterLink>
      </p>
      <button
        class="menu-toggle"
        type="button"
        :aria-expanded="menuOpen"
        aria-controls="app-menu"
        @click="menuOpen = !menuOpen"
      >
        Menu
      </button>
      <nav id="app-menu" class="app-nav" :class="{ open: menuOpen }" aria-label="Main">
        <RouterLink to="/" @click="menuOpen = false">Dashboard</RouterLink>
        <RouterLink to="/connectors" @click="menuOpen = false">Connectors</RouterLink>
        <RouterLink to="/keys" @click="menuOpen = false">API keys</RouterLink>
        <RouterLink to="/people" @click="menuOpen = false">People</RouterLink>
        <RouterLink to="/activity" @click="menuOpen = false">Activity</RouterLink>
        <RouterLink to="/alerts" @click="menuOpen = false">Alerts</RouterLink>
      </nav>
      <div class="session-actions">
        <RouterLink v-if="session.email" to="/account" class="signed-in" title="Your account">
          {{ session.email }}
        </RouterLink>
        <button type="button" class="secondary" @click="signOut">Sign out</button>
      </div>
    </header>
    <ApiError :error="signOutError" />
    <main id="content" class="app-main">
      <RouterView />
    </main>
  </div>
</template>
