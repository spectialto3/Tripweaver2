// Account contracts shared by the auth API and the session store.
// Trip contracts live in services/tripsV2.ts.

export interface AuthUserData {
  id: string
  email: string
  nickname: string
  avatar_url?: string
  gender?: string
  is_active: boolean
  is_developer?: boolean
  created_at?: string
}

export interface AuthRegisterPayload {
  nickname: string
  email: string
  password: string
}

export interface AuthLoginPayload {
  email: string
  password: string
}

export interface UpdateProfilePayload {
  nickname: string
  email: string
  gender?: string
}

export interface AuthChangePasswordPayload {
  current_password: string
  new_password: string
}

export interface AuthUserResponse {
  success: boolean
  message: string
  data?: AuthUserData
}

export interface AuthLoginResponse extends AuthUserResponse {
  access_token: string
  token_type: string
}
