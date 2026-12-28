import { createRouter, createWebHistory, type RouterHistory } from 'vue-router'
import ActivityView from '../views/ActivityView.vue'
import ApiKeysView from '../views/ApiKeysView.vue'
import HomeView from '../views/HomeView.vue'
import SetupView from '../views/SetupView.vue'
import SignInView from '../views/SignInView.vue'
import { fetchSession } from '../auth'

export function createAppRouter(history: RouterHistory = createWebHistory()) {
  const router = createRouter({
    history,
    routes: [
      { path: '/', name: 'home', component: HomeView },
      { path: '/activity', name: 'activity', component: ActivityView },
      { path: '/keys', name: 'keys', component: ApiKeysView },
      { path: '/setup', name: 'setup', component: SetupView },
      { path: '/sign-in', name: 'sign-in', component: SignInView },
    ],
  })

  router.beforeEach(async (to) => {
    const session = await fetchSession()

    if (session.setup_required && to.name !== 'setup') {
      return { name: 'setup' }
    }
    if (!session.setup_required && to.name === 'setup') {
      return session.signed_in ? { name: 'home' } : { name: 'sign-in' }
    }
    if (!session.signed_in && to.name !== 'sign-in' && to.name !== 'setup') {
      return { name: 'sign-in' }
    }
    if (session.signed_in && (to.name === 'sign-in' || to.name === 'setup')) {
      return { name: 'home' }
    }
    return true
  })

  return router
}

const router = createAppRouter()

export default router
