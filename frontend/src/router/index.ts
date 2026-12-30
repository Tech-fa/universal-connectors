import { createRouter, createWebHistory, type RouterHistory } from 'vue-router'
import AppLayout from '../layouts/AppLayout.vue'
import AccountPage from '../pages/AccountPage.vue'
import ActivityPage from '../pages/ActivityPage.vue'
import AlertsPage from '../pages/AlertsPage.vue'
import ApiKeys from '../pages/ApiKeys.vue'
import ConnectorsPage from '../pages/ConnectorsPage.vue'
import DashboardPage from '../pages/DashboardPage.vue'
import IntegrationDetailPage from '../pages/IntegrationDetailPage.vue'
import IntegrationForm from '../pages/IntegrationForm.vue'
import InvitePage from '../pages/InvitePage.vue'
import PeoplePage from '../pages/PeoplePage.vue'
import SetupPage from '../pages/SetupPage.vue'
import SignInPage from '../pages/SignInPage.vue'
import { fetchSession } from '../auth'

export function createAppRouter(history: RouterHistory = createWebHistory()) {
  const router = createRouter({
    history,
    routes: [
      { path: '/setup', name: 'setup', component: SetupPage },
      { path: '/sign-in', name: 'sign-in', component: SignInPage },
      { path: '/invite', name: 'invite', component: InvitePage },
      {
        path: '/',
        component: AppLayout,
        children: [
          { path: '', name: 'dashboard', component: DashboardPage },
          { path: 'connectors', name: 'connectors', component: ConnectorsPage },
          {
            path: 'connectors/:slug/start',
            name: 'start-integration',
            component: IntegrationForm,
          },
          {
            path: 'integrations/:id/edit',
            name: 'edit-integration',
            component: IntegrationForm,
          },
          {
            path: 'integrations/:id',
            name: 'integration',
            component: IntegrationDetailPage,
          },
          { path: 'people', name: 'people', component: PeoplePage },
          { path: 'account', name: 'account', component: AccountPage },
          { path: 'keys', name: 'keys', component: ApiKeys },
          { path: 'activity', name: 'activity', component: ActivityPage },
          { path: 'alerts', name: 'alerts', component: AlertsPage },
        ],
      },
    ],
  })

  router.beforeEach(async (to) => {
    const session = await fetchSession()

    if (session.setup_required && to.name !== 'setup') {
      return { name: 'setup' }
    }
    if (!session.setup_required && to.name === 'setup') {
      return session.signed_in ? { name: 'dashboard' } : { name: 'sign-in' }
    }
    if (to.name === 'invite') return true
    if (!session.signed_in && to.name !== 'sign-in' && to.name !== 'setup') {
      return { name: 'sign-in' }
    }
    if (session.signed_in && (to.name === 'sign-in' || to.name === 'setup')) {
      return { name: 'dashboard' }
    }
    return true
  })

  return router
}

const router = createAppRouter()

export default router
