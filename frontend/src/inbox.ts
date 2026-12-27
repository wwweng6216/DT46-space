import { infiniteQueryOptions, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { api, useAuth } from './auth'
import type { Activity, Task } from './workspace'

type FeedPage = { items: Activity[]; unread: number; has_more: boolean; completed_count?: number }
type ReadRequest = { id: string } | { through: string }

export type ActivityAction = 'thread' | 'remove' | 'restore' | 'purge'

export const homeFeed = '/activity?limit=5'

export function activityOptions(userId: number, token: string | null, source: string) {
  const headers = { Authorization: 'Bearer ' + token }
  return infiniteQueryOptions({
    queryKey: ['feed', userId, source],
    initialPageParam: undefined as string | undefined,
    staleTime: 10000,
    refetchInterval: 15000,
    queryFn: async ({ signal, pageParam }) =>
      (await api.get<FeedPage>(source, { headers, signal, params: { before: pageParam } })).data,
    getNextPageParam: (page) => page.has_more ? page.items.at(-1)?.id : undefined,
  })
}

export function useActivityPages(userId: number, preview: boolean, source: string, enabled = true) {
  const token = useAuth((state) => state.token)
  return useInfiniteQuery({ ...activityOptions(userId, token, source), enabled: enabled && !preview && !!token })
}

type FeedView = 'inbox' | 'trash' | 'home' | 'activity' | 'summary'

export function useInbox(userId: number, preview: boolean, view: FeedView) {
  const token = useAuth((state) => state.token)
  const client = useQueryClient()
  const headers = { Authorization: 'Bearer ' + token }
  const key = ['feed', userId]
  const showFeed = view !== 'summary'
  const trash = view === 'trash'
  const source = view === 'inbox' ? '/inbox' : trash ? '/activity/trash' : view === 'home' ? homeFeed : '/activity'
  const feed = useActivityPages(userId, preview, source, showFeed)
  const summary = useQuery({
    queryKey: [...key, 'summary'],
    enabled: !showFeed && !preview && !!token,
    staleTime: 10000,
    refetchInterval: 15000,
    queryFn: async ({ signal }) =>
      (await api.get<{ latest: string | null; unread: number }>('/activity/summary', { headers, signal })).data,
  })
  // 收到其他成员的操作时，同步任务列表和首页统计。已读状态变化无需重拉任务。
  const newest = showFeed ? feed.data?.pages[0].items[0]?.id : summary.data?.latest
  const ready = showFeed ? feed.isSuccess : summary.isSuccess
  const lastSeen = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (!ready || trash) return
    if (lastSeen.current !== undefined && newest && Number(newest) > Number(lastSeen.current)) {
      void client.invalidateQueries({ queryKey: ['tasks', userId] })
    }
    lastSeen.current = newest ?? '0'
  }, [client, userId, newest, ready, trash])
  const manage = useMutation({
    mutationFn: async ({ ids, action, count }: { ids: string[]; action: ActivityAction; count?: number }) => {
      if (action === 'remove') await api.delete('/activity/' + ids[0], { headers })
      else if (action === 'thread') await api.delete('/activity/' + ids[0] + '/thread', { headers, params: { count } })
      else await api.post('/activity/trash/batch', { ids, action }, { headers })
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  const complete = useMutation({
    mutationFn: async ({ id, completed }: { id: string; completed: boolean }) => {
      await api.put('/inbox/' + id + '/complete', null, { headers, params: { completed } })
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  const clear = useMutation({
    mutationFn: async (through: string) => {
      const response = await api.put<{ cleared: number }>('/inbox/clear-completed', null, { headers, params: { through } })
      return response.data.cleared
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  const mark = useMutation({
    mutationFn: async (request: ReadRequest) => {
      if ('id' in request) {
        await api.put('/inbox/' + request.id + '/read', null, { headers })
      } else {
        await api.put('/inbox/read-all', null, { headers, params: request })
      }
    },
    onSuccess: () => client.invalidateQueries({ queryKey: key }),
  })
  const details = useMutation({
    mutationFn: async (id: string) =>
      (await api.get<Task>('/activity/' + id + '/task', { headers })).data,
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['tasks', userId] })
    },
  })
  return {
    feed, mark, details, manage, complete, clear,
    completedCount: feed.data?.pages[0].completed_count ?? 0,
    events: showFeed ? feed.data?.pages.flatMap((page) => page.items) ?? [] : [],
    unread: summary.dataUpdatedAt > feed.dataUpdatedAt
      ? summary.data?.unread ?? 0 : feed.data?.pages[0].unread ?? 0,
  }
}
