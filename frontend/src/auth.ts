import axios from 'axios'
import { create } from 'zustand'
import type { Group } from './groups'

export type Profile = {
  id: number
  name: string
  avatar_url: string
  role: string
  finance?: boolean
  budget?: boolean
  cross_assign?: boolean
  manage_members?: boolean
  managed_groups?: string[]
  scope?: string[]
  access_version?: number
  departments?: string[]
  department_ids?: string[]
  group_tree?: Group[]
  groups?: string[]
}
export const appId = import.meta.env.VITE_FEISHU_APP_ID?.trim()
export const previewAvailable = import.meta.env.DEV
const tokenKey = 'dt46.session'
const stateKey = 'dt46.oauth'
const taskKey = 'dt46.oauth.task'
export const api = axios.create({ baseURL: '/api', timeout: 20000 })

export function authorizationUrl(id: string, origin: string, state: string) {
  const url = new URL('https://accounts.feishu.cn/open-apis/authen/v1/authorize')
  url.search = new URLSearchParams({
    client_id: id,
    response_type: 'code',
    redirect_uri: origin + '/login/callback',
    state,
  }).toString()
  return url
}

export function taskDestination(task: string | null) {
  const valid = /^(me|expense|[1-9]\d*)\/([\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12})$/
  const match = task?.match(valid)
  if (!match) return '/'
  return match[1] === 'expense' ? '/expenses?expense=' + match[2] : '/tasks?task=' + task
}

export function signIn(task: string | null) {
  const state = crypto.randomUUID()
  if (task) sessionStorage.setItem(taskKey, task)
  else sessionStorage.removeItem(taskKey)
  sessionStorage.setItem(stateKey, state)
  location.assign(authorizationUrl(appId, location.origin, state))
}

export function pendingTask() {
  return sessionStorage.getItem(taskKey)
}

export function callbackCode(params: URLSearchParams, state: string | null) {
  if (!state || params.get('state') !== state) throw new Error('登录请求已过期，请重新登录。')
  const code = params.get('code')
  if (!code || params.has('error')) throw new Error('未获得飞书授权，请重新登录。')
  return code
}

export async function exchangeCode() {
  const params = new URLSearchParams(location.search)
  const state = sessionStorage.getItem(stateKey)
  sessionStorage.removeItem(stateKey)
  history.replaceState(null, '', '/login/callback')
  const code = callbackCode(params, state)
  const { data } = await api.post<{ access_token: string }>('/auth/feishu', { code })
  if (!data.access_token) throw new Error('登录凭证无效，请重新登录。')
  const destination = taskDestination(pendingTask())
  sessionStorage.removeItem(taskKey)
  return { token: data.access_token, destination }
}

export async function getProfile(token: string) {
  const { data } = await api.get<Profile>('/users/me', {
    headers: { Authorization: 'Bearer ' + token },
  })
  return data
}

export function errorMessage(error: unknown) {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail
    return typeof detail === 'string' ? detail : '暂时无法连接后端，请检查服务后重试。'
  }
  return error instanceof Error ? error.message : '登录失败，请重试。'
}

type Auth = {
  token: string | null
  preview: boolean
  setSession: (token: string | null, preview?: boolean) => void
}

export const useAuth = create<Auth>((set) => {
  const storage = typeof window === 'undefined' ? undefined : window.sessionStorage
  const token = storage?.getItem(tokenKey) ?? null
  return {
    token,
    preview: previewAvailable && !token && (!appId || storage?.getItem('dt46.preview') === 'yes'),
    setSession(token, preview = false) {
      if (token) storage?.setItem(tokenKey, token)
      else storage?.removeItem(tokenKey)
      if (preview) storage?.setItem('dt46.preview', 'yes')
      else storage?.removeItem('dt46.preview')
      set({ token, preview: preview && previewAvailable })
    },
  }
})
