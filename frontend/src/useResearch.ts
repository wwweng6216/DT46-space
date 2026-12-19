import { useQuery } from '@tanstack/react-query'
import { api, useAuth } from './auth'
import type { Project } from './Research'

type Overview = { seasons: { id: number; name: string }[]; projects: Project[] }

export function useResearch(userId: number, refresh = true) {
  const token = useAuth(state => state.token)
  return useQuery({
    queryKey: ['research', userId],
    gcTime: 0,
    staleTime: 15000,
    refetchInterval: refresh ? 60000 : false,
    queryFn: async ({ signal }) => (await api.get<Overview>('/research', {
      signal, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
}
