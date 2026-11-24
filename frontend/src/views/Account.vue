<template>
  <main class="brand-page"><section class="brand-shell glass-panel account">
    <h1>账号设置</h1><p>管理账号资料和登录密码。</p>
    <form @submit.prevent="saveProfile">
      <label>昵称<input v-model="profile.nickname" required maxlength="80" /></label>
      <label>邮箱<input v-model="profile.email" type="email" required /></label>
      <a-button html-type="submit" type="primary" :loading="busy">保存资料</a-button>
    </form>
    <h2>修改密码</h2>
    <form @submit.prevent="savePassword">
      <label>当前密码<input v-model="password.current_password" type="password" autocomplete="current-password" required /></label>
      <label>新密码<input v-model="password.new_password" type="password" autocomplete="new-password" minlength="6" required /></label>
      <a-button html-type="submit" :loading="busy">更新密码</a-button>
    </form>
    <a-alert v-if="notice" :type="failed ? 'error' : 'success'" :message="notice" show-icon />
  </section></main>
</template>
<script setup lang="ts">
import { reactive, ref } from 'vue'
import { changeAccountPassword, updateAccountProfile } from '@/services/authApi'
import { updateStoredUser, useAuthState } from '@/utils/auth'
const user = useAuthState().user
const profile = reactive({ nickname: user?.nickname || '', email: user?.email || '', gender: user?.gender || '' })
const password = reactive({ current_password: '', new_password: '' })
const busy = ref(false), failed = ref(false), notice = ref('')
async function perform(action: () => Promise<void>) {
  busy.value = true; notice.value = ''; failed.value = false
  try { await action() } catch (e) { failed.value = true; notice.value = e instanceof Error ? e.message : '操作失败' } finally { busy.value = false }
}
async function saveProfile() { await perform(async () => { const r = await updateAccountProfile(profile); if (r.data) updateStoredUser(r.data); notice.value = '账号资料已更新' }) }
async function savePassword() { await perform(async () => { await changeAccountPassword(password); password.current_password = ''; password.new_password = ''; notice.value = '密码已更新' }) }
</script>
<style scoped>.account{max-width:720px;padding:30px;margin-top:30px}form{display:grid;gap:16px;margin-bottom:30px}label{display:grid;gap:8px}input{padding:10px;border:1px solid #cbdad5;border-radius:8px}</style>
