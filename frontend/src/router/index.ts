import { createRouter, createWebHistory } from 'vue-router'
import TripWorkspace from '@/views/TripWorkspace.vue'
import TripResults from '@/views/TripResults.vue'
import Landing from '@/views/Landing.vue'
import Login from '@/views/Login.vue'
import Register from '@/views/Register.vue'
import Account from '@/views/Account.vue'
import { isAuthenticated } from '@/utils/auth'

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.path === from.path) return false
    return { top: 0 }
  },
  routes: [
    { path: '/', name: 'Landing', component: Landing },
    { path: '/login', name: 'Login', component: Login, meta: { publicOnly: true } },
    { path: '/register', name: 'Register', component: Register, meta: { publicOnly: true } },
    { path: '/planner', name: 'Planner', component: TripWorkspace, meta: { requiresAuth: true } },
    { path: '/trips/:tripId', name: 'TripWorkspace', component: TripWorkspace, meta: { requiresAuth: true } },
    { path: '/trips/:tripId/results', name: 'TripResults', component: TripResults, meta: { requiresAuth: true } },
    { path: '/account', name: 'Account', component: Account, meta: { requiresAuth: true } },
    { path: '/profile', redirect: '/account' },
    { path: '/:pathMatch(.*)*', redirect: '/planner' },
  ],
})
router.beforeEach((to) => {
  const authed = isAuthenticated()
  if ((to.path === '/' || to.meta.publicOnly) && authed) return '/planner'
  if (to.meta.requiresAuth && !authed) return '/login'
  return true
})
export default router
