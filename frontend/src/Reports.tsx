import { useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { day } from './workspace'
import './research.css'

type Props = { user: Profile; view: 'weekly' | 'risks'; openTask: (ownerId: number, id: string) => void }
type Risk = {
  kind: 'fault' | 'tasks' | 'milestones' | 'checkpoints'
  project_id: number
  project: string
  id: number
  title: string
  reason: string
  due?: string
}
type ReportItem = { title: string; at: number } & (
  | { kind: 'task'; task_id: string; owner_id: number }
  | { kind: 'session'; id: number; url: string; note: string }
  | { kind: 'pass' | 'fail'; id: number; note: string }
)
type Weekly = {
  start: string
  end: string
  projects: {
    id: number; name: string; accepted: number; sessions: number; passed: number; failed: number; records: ReportItem[]
  }[]
}
const labels = { task: '验收通过', session: '联调', pass: '复测通过', fail: '复测失败' }
const date = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', timeZone: 'Asia/Shanghai' })

function projectUrl(id: number, tab: string) {
  return '/research?project=' + id + '&tab=' + tab
}

function shiftWeek(start: string, days: number) {
  const value = new Date(start)
  value.setUTCDate(value.getUTCDate() + days)
  return value.toISOString().slice(0, 10)
}

export default function Reports({ user, view, openTask }: Props) {
  const token = useAuth(state => state.token)
  const [params, setParams] = useSearchParams()
  const week = view === 'weekly' ? params.get('week') || undefined : undefined
  const query = useQuery({
    queryKey: ['research', user.id, view, week],
    gcTime: 0,
    refetchInterval: 60000,
    queryFn: async ({ signal }) => (await api.get<Weekly | Risk[]>('/research/' + view, {
      params: { week }, signal, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
  if (query.isError) return <p role="alert">{errorMessage(query.error)} <button className="text-brand"
    onClick={() => query.refetch()}>重试</button></p>
  const data = query.data
  if (!data) return <p className="research-empty" role="status">正在加载研发记录…</p>
  if (Array.isArray(data)) return <section className="panel listing research-project">
    <div className="research-row research-heading">
      <h2>待处理风险 · {data.length}</h2>
    </div>
    {!data.length && <p className="research-empty">暂无需要你处理的关键故障或排期风险</p>}
    {data.map(risk => <Link className="research-row research-item" key={risk.kind + '/' + risk.project_id + '/' + risk.id}
      to={projectUrl(risk.project_id, risk.kind === 'fault' ? 'faults' : 'plan')}>
      <div className="min-w-0 flex-1">
        <strong>{risk.title}</strong>
        <p>{risk.project} · {risk.kind === 'fault' ? '故障 #' + risk.id : '计划 ' + risk.due}</p>
        <div className="mt-1 text-red-600">{risk.reason}</div>
      </div>
      <ChevronRight size={16} />
    </Link>)}
  </section>

  const change = (days: number) => setParams({ view: 'weekly', week: shiftWeek(data.start, days) })
  return <div className="research">
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <button aria-label="上一周" className="icon-action" disabled={data.start <= '1970-01-05'} onClick={() => change(-7)}>
        <ChevronLeft size={18} />
      </button>
      <strong>{data.start} 至 {data.end.slice(5)}</strong>
      <button aria-label="下一周" className="icon-action disabled:opacity-30" disabled={data.end >= day()} onClick={() => change(7)}>
        <ChevronRight size={18} />
      </button>
      {week && <button className="text-brand" onClick={() => setParams({ view: 'weekly' })}>本周</button>}
    </div>
    {!data.projects.length && <p className="panel research-empty">本周暂无可见的项目验收、联调或复测记录</p>}
    {data.projects.map(project => <section key={project.id} className="panel listing research-project">
      <div className="research-row research-heading">
        <div>
          <h2>{project.name}</h2>
          <p>验收 {project.accepted} · 联调 {project.sessions} · 复测通过 {project.passed} · 失败 {project.failed}</p>
        </div>
      </div>
      {project.records.map((item, index) => <div key={index} className="research-row research-item">
        <small className="shrink-0">{date.format(item.at)}</small>
        <div className="min-w-0 flex-1">
          {item.kind === 'task' ?
            <button className="text-brand text-left" onClick={() => openTask(item.owner_id, item.task_id)}>{item.title}</button> :
            <>
              <Link className="text-brand" to={projectUrl(project.id, item.kind === 'session' ? 'sessions' : 'faults')}>
                #{item.id} · {item.title}
              </Link>
              <p className="whitespace-pre-wrap">{item.note}</p>
              {item.kind === 'session' && item.url &&
                <a className="text-brand" href={item.url} target="_blank" rel="noopener noreferrer">技术文档 ↗</a>}
            </>}
        </div>
        <span className={'tag ' + (item.kind === 'fail' ? 'late' : item.kind === 'session' ? 'color-0' : 'color-1')}>
          {labels[item.kind]}
        </span>
      </div>)}
    </section>)}
  </div>
}
