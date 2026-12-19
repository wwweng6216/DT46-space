import { useInfiniteQuery } from '@tanstack/react-query'
import { api, useAuth } from './auth'
import type { Project, Vehicle } from './Research'
import type { Fault, RecordInfo, Session } from './FieldPanel'

type FieldData = {
  version: number
  next: number | null
  faults: Fault[]
  sessions: Session[]
  logs: (RecordInfo & { vehicle_id: number; status: Vehicle['status']; owner_id: number | null })[]
}

const views = { '故障': 'faults', '联调': 'sessions', '车况': 'logs' }

// The API orders by start time descending. Upcoming sessions should be nearest first.
export function sessionSchedule(pages: FieldData[], now: number) {
  const upcoming: Session[] = []
  const history: Session[] = []
  for (const page of pages) {
    for (const session of page.sessions) {
      if (session.starts_at >= now && !session.result) upcoming.push(session)
      else history.push(session)
    }
  }
  return { upcoming: upcoming.reverse(), history }
}

export function useField(project: Project, userId: number, tab: keyof typeof views) {
  const token = useAuth(state => state.token)
  return useInfiniteQuery({
    staleTime: Infinity, // A change to field records increments project.version.
    queryKey: ['research', userId, 'field', project.id, project.version, tab],
    gcTime: 0,
    initialPageParam: { offset: 0, version: project.version },
    getNextPageParam: (last: FieldData) => last.next === null ? undefined : { offset: last.next, version: last.version },
    queryFn: async ({ signal, pageParam }) => (await api.get<FieldData>('/research/projects/' + project.id + '/field', {
      signal, params: { view: views[tab], ...pageParam }, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
}
