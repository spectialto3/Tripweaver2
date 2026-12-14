<template>
  <div id="app-shell">
    <a-layout class="app-layout">
      <a-layout-header v-if="showAppHeader" class="app-header">
        <div class="app-header__inner brand-shell">
          <button class="brand-button" type="button" @click="goBrandHome">
            <span class="brand-mark" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
                <path d="M12 2.75L14.95 9.05L21.25 12L14.95 14.95L12 21.25L9.05 14.95L2.75 12L9.05 9.05L12 2.75Z" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" />
                <circle cx="12" cy="12" r="2.2" fill="currentColor" />
              </svg>
            </span>
            <span class="brand-name">织途</span>
            <span class="brand-sub">TripWeaver</span>
          </button>

          <nav class="app-nav" aria-label="主导航">
            <template v-if="authenticated">
              <button type="button" :class="navButtonClass('/planner')" @click="goPlanner">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M12 5V19M5 12H19" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
                <span>新建规划</span>
              </button>
              <button type="button" class="nav-btn" @click="router.push('/planner#my-trips')">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M4 7H20M4 12H20M4 17H14" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>
                <span>我的旅行</span>
              </button>
              <button type="button" :class="navButtonClass('/account')" @click="goProfile">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="8.5" r="3.5" stroke="currentColor" stroke-width="1.8"/><path d="M5.5 19C6.8 15.8 9.2 14.5 12 14.5C14.8 14.5 17.2 15.8 18.5 19" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
                <span>账号</span>
              </button>

              <span class="nav-divider" aria-hidden="true" />

              <div class="account-pill">
                <span class="account-avatar" aria-hidden="true">{{ accountInitial }}</span>
                <span class="account-text">{{ authState.user?.nickname || authState.user?.email || '旅行者' }}</span>
                <span v-if="isDeveloperUser" class="developer-badge">DEV</span>
              </div>
              <button type="button" class="logout-btn" @click="logout">退出登录</button>
            </template>
            <template v-else>
              <button type="button" :class="navButtonClass('/login')" @click="goLogin">登录</button>
              <button type="button" class="nav-btn nav-btn--primary" @click="goRegister">免费注册</button>
            </template>
          </nav>
        </div>
      </a-layout-header>
      <a-layout-content class="app-content">
        <router-view />
      </a-layout-content>
    </a-layout>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { getCurrentUser } from '@/services/authApi'
import { clearAuthSession, updateStoredUser, useAuthState } from '@/utils/auth'

const router = useRouter()
const route = useRoute()
const authState = useAuthState()

const authenticated = computed(() => Boolean(authState.token && authState.user))
const isDeveloperUser = computed(() => authState.user?.is_developer === true)
const showAppHeader = computed(() => authenticated.value || !['/', '/login', '/register'].includes(route.path))
const accountInitial = computed(() => {
  const label = (authState.user?.nickname || authState.user?.email || '旅').trim()
  return label.slice(0, 1).toUpperCase()
})
const navButtonClass = (path: string) => ({
  'nav-btn': true,
  'nav-btn--active': path === '/' ? route.path === '/' : route.path === path || route.path.startsWith(`${path}/`),
})

const goBrandHome = () => router.push(authenticated.value ? '/planner' : '/')
const goPlanner = () => router.push('/planner')
const goProfile = () => router.push('/account')
const goLogin = () => router.push('/login')
const goRegister = () => router.push('/register')

const logout = () => {
  clearAuthSession()
  router.push('/')
}

onMounted(async () => {
  if (!authenticated.value) return
  if (typeof authState.user?.is_developer === 'boolean') return
  tryRefreshCurrentUser()
})

const tryRefreshCurrentUser = async () => {
  try {
    const response = await getCurrentUser()
    if (response.success && response.data) {
      updateStoredUser(response.data)
    }
  } catch {
    // Let the auth interceptor handle invalid sessions silently.
  }
}

watch(
  () => [authenticated.value, authState.user?.id, authState.user?.is_developer] as const,
  ([isAuthed, userId, isDeveloper]) => {
    if (!isAuthed || !userId || typeof isDeveloper === 'boolean') {
      return
    }
    void tryRefreshCurrentUser()
  },
  { immediate: true },
)
</script>

<style scoped>
.app-layout {
  min-height: 100vh;
  background: transparent;
}

.app-header {
  position: sticky;
  top: 0;
  z-index: 50;
  height: auto;
  padding: 14px 24px 6px;
  line-height: normal;
  background: transparent;
}

/* Signature floating frosted glass pill header */
.app-header__inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 16px 10px 18px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.68);
  border: 1px solid rgba(255, 255, 255, 0.82);
  box-shadow: 0 16px 40px rgba(58, 108, 170, 0.13), inset 0 1px 0 rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(22px) saturate(150%);
  -webkit-backdrop-filter: blur(22px) saturate(150%);
}

.brand-button {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 2px 6px 2px 2px;
  border: none;
  background: transparent;
  cursor: pointer;
}

.brand-mark {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #4da3f7 0%, #1f70d1 100%);
  color: #ffffff;
  box-shadow: 0 6px 16px rgba(34, 114, 211, 0.3), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}

.brand-name {
  color: var(--brand-text);
  font-size: 18px;
  font-weight: 800;
  letter-spacing: 0.03em;
}

.brand-sub {
  color: var(--brand-muted);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.app-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}

.nav-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 14px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: #284c73;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;
}

.nav-btn:hover {
  background: rgba(255, 255, 255, 0.78);
  color: var(--brand-text);
}

.nav-btn--active {
  background: rgba(220, 238, 255, 0.85);
  color: var(--brand-primary-deep);
  border-color: rgba(132, 186, 245, 0.48);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7);
}

.nav-btn--primary {
  background: linear-gradient(135deg, #3a95f2, #1e6fd0);
  color: #ffffff;
  box-shadow: 0 8px 18px rgba(34, 114, 211, 0.25);
}

.nav-btn--primary:hover {
  background: linear-gradient(135deg, #479ef6, #2478dd);
  color: #ffffff;
}

.nav-divider {
  width: 1px;
  height: 18px;
  background: rgba(164, 198, 234, 0.6);
  margin: 0 6px;
}

.account-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 3px 11px 3px 4px;
  border-radius: 999px;
  background: rgba(240, 247, 255, 0.85);
  border: 1px solid rgba(255, 255, 255, 0.85);
  max-width: 210px;
}

.account-avatar {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #6cb6fa, #2d86e7);
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  flex-shrink: 0;
}

.account-text {
  color: var(--brand-text-secondary);
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.developer-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(45, 134, 231, 0.14);
  color: var(--brand-primary-deep);
  font-size: 10px;
  font-weight: 800;
}

.logout-btn {
  height: 34px;
  padding: 0 13px;
  border: 1px solid rgba(186, 213, 241, 0.72);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.76);
  color: var(--brand-text-secondary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.16s, color 0.16s, border-color 0.16s;
}

.logout-btn:hover {
  border-color: rgba(239, 154, 154, 0.85);
  color: var(--status-danger);
  background: rgba(255, 242, 242, 0.9);
}

.app-content {
  padding: 0;
}

@media (max-width: 900px) {
  .app-header {
    padding: 10px 14px 4px;
  }

  .app-header__inner {
    border-radius: 24px;
    flex-wrap: wrap;
    padding: 10px 14px;
  }

  .brand-sub,
  .nav-divider,
  .account-pill {
    display: none;
  }
}
</style>
