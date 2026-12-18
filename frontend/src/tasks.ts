import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import axios from 'axios'
import { api, useAuth, type Profile } from './auth'
import { updateTaskList, type Task } from './workspace'

type TaskChange = { task: Task; remove: boolean }

export function useMembers(user: Profile) {
  const { token, preview } = useAuth()
  const client = useQueryClient()
  const queryKey = ['members', user.id, user.role, user.access_version]
  const headers = { Authorization: 'Bearer ' + token }
  const members = useQuery({
    queryKey,
    enabled: !preview && !!token,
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

export function useTasks(userId: number, preview: boolean) {
  const token = useAuth((state) => state.token)
  const client = useQueryClient()
  const queryKey = ['tasks', userId]
  const headers = { Authorization: 'Bearer ' + token }
  const list = useQuery({
    queryKey,
    enabled: !preview && !!token,
    refetchInterval: 60000,
    staleTime: 0,
    queryFn: async ({ signal }) => (await api.get<Task[]>('/tasks', { headers, signal })).data,
  })

  const detail = useMutation({
    mutationFn: async ({ ownerId, id }: { ownerId: number; id: string }) =>
      (await api.get<Task>('/tasks/' + ownerId + '/' + id, { headers })).data,
  })
  const change = useMutation({
    async mutationFn({ task, remove }: TaskChange) {
      const { id, version, title, group, due, priority, done, assignee_id, shared } = task
      const path = '/tasks/' + (task.sender_id ? task.sender_id + '/' : '') + id
      if (remove) {
        await api.delete(path, { headers, params: { version: task.version } })
        return task
      }
      if (task.version === undefined) {
        return (await api.post<Task>('/tasks', task, { headers })).data
      }
      const fields = { title, group, due, priority, done, version, assignee_id, shared }
      return (await api.put<Task>(path, fields, { headers })).data
    },
    async onSuccess(task, { remove }) {
      if (task.sender_id) return
      await client.cancelQueries({ queryKey })
      client.setQueryData<Task[]>(queryKey, (tasks) => tasks && updateTaskList(tasks, task, remove))
    },
    onSettled() {
      void client.invalidateQueries({ queryKey })
      void client.invalidateQueries({ queryKey: ['feed', userId] })
      void client.invalidateQueries({ queryKey: ['board', userId] })
    },
  })
  const invalid = axios.isAxiosError(change.error) && change.error.response?.status === 422
  return { list, change, invalid, detail }
}
