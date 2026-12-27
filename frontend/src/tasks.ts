import { queryOptions, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import axios from 'axios'
import { useEffect, useState } from 'react'
import { api, fetchVisible, useAuth, type Profile } from './auth'
import { day, type Action, type Task, type TaskAttachment } from './workspace'

type TaskChange = { task: Task; remove: boolean }
type TaskTarget = { ownerId: number | 'legacy'; id: string }

export type Entry = {
  attachments?: TaskAttachment[]
  id: string
  kind: Action
  author: string
  mine: boolean
  revision: number
  time: number
  text: string
  filename?: string
}

export function entryOptions(userId: number, token: string | null, path: string) {
  return queryOptions({
    queryKey: ['entries', userId, path],
    gcTime: 0,
    staleTime: 0,
    queryFn: context => fetchVisible<Entry[]>(path, token, context),
  })
}

export function useEntryPreload(userId: number, selected?: Task, pending?: TaskTarget) {
  const token = useAuth(state => state.token)
  const target = selected ? { ownerId: selected.sender_id ?? userId, id: selected.id } : pending
  const path = target && target.ownerId !== 'legacy' ? '/tasks/' + target.ownerId + '/' + target.id + '/entries' : ''
  // 打开弹窗时与任务、编辑器并行读取。关闭后撤销请求并释放记录，轮询由详情页负责。
  useQuery({
    ...entryOptions(userId, token, path),
    enabled: !!token && !!path,
    notifyOnChangeProps: [],
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
}

export function useMembers(user: Profile, enabled: boolean) {
  const { token, preview } = useAuth()
  const client = useQueryClient()
  const queryKey = ['members', user.id, user.role, user.access_version]
  const headers = { Authorization: 'Bearer ' + token }
  const members = useQuery({
    queryKey,
    enabled: enabled && !preview && !!token,
    gcTime: 0,
    refetchInterval: 60000,
    queryFn: async ({ signal }) => (await api.get<Profile[]>('/members', { headers, signal })).data,
  })
  const sync = useMutation({
    mutationFn: async () => (await api.post<Profile[]>('/members/sync', null, { headers, timeout: 90000 })).data,
    async onSuccess(roster) {
      await client.cancelQueries({ queryKey })
      client.setQueryData(queryKey, roster)
      await client.invalidateQueries({ predicate: query => query.queryKey[0] !== 'members' })
    },
  })
  return { members, sync }
}

export type GroupTotal = { name: string; done: number; total: number }
export type Today = {
  items: Task[]
  groups: GroupTotal[]
  stats: { todo: number; done: number; today: number; overdue: number }
  waiting: number
  review: number
  review_items: (Pick<Task, 'id' | 'title' | 'group' | 'due'> & { owner_id: number; assignee_name: string | null })[]
  returned: number
  following: number
  recommended: boolean
  more: boolean
  date: string
}
type Page = { items: Task[]; next: number | null; groups: string[] }

export function useTaskSearchTerm(query: string) {
  const term = query.trim()
  const [settled, setSettled] = useState<string>()
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(term), 220)
    return () => window.clearTimeout(timer)
  }, [term])
  return settled === term ? term : undefined
}

export function useTaskPages(userId: number, enabled: boolean, status: string, groups: string[], q = '', scope = 'related') {
  const token = useAuth(state => state.token)
  return useInfiniteQuery({
    queryKey: ['tasks', userId, 'page', scope, status, groups, q, day()],
    enabled: enabled && !!token,
    staleTime: 10000,
    refetchInterval: 60000,
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ signal, pageParam }) => {
      const params = new URLSearchParams({ status, q, scope })
      for (const name of groups) params.append('group', name)
      if (pageParam) params.set('before', String(pageParam))
      return (await api.get<Page>('/tasks/page', {
        params, signal, headers: { Authorization: 'Bearer ' + token },
      })).data
    },
    getNextPageParam: page => page.next,
  })
}

export const initialDailyLimit = 8

export function todayOptions(userId: number, token: string | null, limit: number) {
  return queryOptions({
    queryKey: ['tasks', userId, 'today', day(), limit],
    refetchInterval: 60000,
    staleTime: 10000,
    queryFn: async ({ signal }) => (await api.get<Today>('/tasks/today', {
      headers: { Authorization: 'Bearer ' + token }, signal, params: { limit },
    })).data,
  })
}

export function useTasks(userId: number, home: boolean, limit: number) {
  const token = useAuth((state) => state.token)
  const client = useQueryClient()
  const queryKey = ['tasks', userId]
  const headers = { Authorization: 'Bearer ' + token }
  const today = useQuery({ ...todayOptions(userId, token, limit), enabled: home && !!token })
  const pin = useMutation({
    mutationFn: async (task: Task) => {
      const path = '/tasks/' + (task.sender_id ?? userId) + '/' + task.id + '/pin'
      await api.put(path, { pinned: !task.pinned }, { headers })
    },
    onSettled: () => client.invalidateQueries({ queryKey }),
  })

  const detail = useMutation({
    mutationFn: async ({ ownerId, id }: TaskTarget) =>
      (await api.get<Task>('/tasks/' + ownerId + '/' + encodeURIComponent(id), { headers })).data,
  })
  const change = useMutation({
    async mutationFn({ task, remove }: TaskChange) {
      const { id, version, title, group, due, priority, done, assignee_id, description, executor_ids, subtasks } = task
      const path = '/tasks/' + (task.sender_id ? task.sender_id + '/' : '') + id
      if (remove) {
        await api.delete(path, { headers, params: { version: task.version } })
        return task
      }
      const fields = { title, group, due, priority, done, version, assignee_id, description, executor_ids,
        subtasks, attachment_ids: task.attachments?.map(file => file.id) }
      if (task.version === undefined) {
        return (await api.post<Task>('/tasks', { ...fields, id, project_id: task.project_id, project_version: task.project_version }, { headers })).data
      }
      return (await api.put<Task>(path, fields, { headers })).data
    },
    onSettled() {
      void client.invalidateQueries({ queryKey })
      void client.invalidateQueries({ queryKey: ['feed', userId] })
      void client.invalidateQueries({ queryKey: ['board', userId] })
      void client.invalidateQueries({ queryKey: ['research', userId] })
      void client.invalidateQueries({ queryKey: ['portfolio', userId] })
    },
  })
  const invalid = axios.isAxiosError(change.error) && change.error.response?.status === 422
  return { today, pin, change, invalid, detail }
}

type ArchiveOperation = {
  action: 'archive' | 'restore' | 'delete'
  id: string
  owner_id: number
  title: string
  version: number
}

export function useTaskArchive(userId: number) {
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  return useMutation({
    async mutationFn({ action, id, owner_id, version }: ArchiveOperation) {
      const headers = { Authorization: 'Bearer ' + token }
      const path = '/tasks/' + owner_id + '/' + id
      if (action === 'delete') {
        await api.delete(path, { headers, params: { version } })
      } else {
        await api.patch(path + '/archive', { version, archived: action === 'archive' }, { headers })
      }
    },
    async onSettled() {
      await Promise.all(['tasks', 'board', 'research', 'feed', 'portfolio'].map(key =>
        client.invalidateQueries({ queryKey: [key, userId] })))
    },
  })
}
