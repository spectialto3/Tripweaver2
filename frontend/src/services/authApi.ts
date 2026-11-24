import { clearAuthSession, getAccessToken } from '@/utils/auth'
import type { AuthChangePasswordPayload, AuthLoginPayload, AuthLoginResponse, AuthRegisterPayload, AuthUserResponse, UpdateProfilePayload } from '@/types'

const base = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
async function authRequest<T>(path: string, body?: unknown, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await fetch(`${base}/api/auth${path}`, {
    method, headers: { Authorization: `Bearer ${getAccessToken()}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 401 && path !== '/login') clearAuthSession()
  const result = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : `请求失败 (${response.status})`)
  return result
}
export const loginUser = (body: AuthLoginPayload) => authRequest<AuthLoginResponse>('/login', body)
export const registerUser = (body: AuthRegisterPayload) => authRequest<AuthUserResponse>('/register', body)
export const getCurrentUser = () => authRequest<AuthUserResponse>('/me')
export const updateAccountProfile = (body: UpdateProfilePayload) => authRequest<AuthUserResponse>('/profile', body, 'PUT')
export const changeAccountPassword = (body: AuthChangePasswordPayload) => authRequest<AuthUserResponse>('/password', body, 'PUT')
