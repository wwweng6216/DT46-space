import { useQuery } from '@tanstack/react-query'
import { fetchVisible, useAuth } from './auth'
import type { Project } from './Research'

export type TrashedProject = Pick<Project, 'id' | 'name' | 'season_id' | 'version'> & { deleted_at: number }
type Overview = { seasons: { id: number; name: string }[]; projects: Project[]; trash?: TrashedProject[] }

export function useResearch(userId: number, refresh = true) {
  const token = useAuth(state => state.token)
  return useQuery({
    queryKey: ['research', userId],
    gcTime: 60000,
    staleTime: 15000,
    refetchInterval: refresh ? 60000 : false,
    queryFn: context => fetchVisible<Overview>('/research', token, context),
  })
}
