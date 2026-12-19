import { useInfiniteQuery } from '@tanstack/react-query'
import { CalendarPlus, ExternalLink, Wrench } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { colors, type Project, type Vehicle } from './Research'
import { statuses } from './ResearchEditor'
import type { FieldEdit } from './FieldEditor'

const actions = { quick: '现场快记', open: '转为工单', edit: '编辑工单', fix: '提交修复', pass: '复测通过', fail: '复测失败，重新打开' }
const states = { quick: '待转工单', open: '待修复', retest: '待复测', closed: '已关闭' }
const accents = { quick: 'color-0', open: 'late', retest: 'color-2', closed: 'color-1' }
type RecordInfo = { actor: string; created_at: number; note: string }
export type Fault = {
  id: number
  vehicle_id: number
  session_id: number | null
  description: string
  status: keyof typeof states
  module: string
  severity: 'critical' | 'normal' | null
  owner_id: number | null
  reproduction: string
  task: { owner_id: number; task_id: string } | null
  history: (RecordInfo & { kind: keyof typeof actions })[]
}
export type Session = {
  id: number
  starts_at: number
  participant_ids: number[]
  vehicle_ids: number[]
  items: string
  document_url: string
  result: string
  actor: string
  issues: Pick<Fault, 'id' | 'vehicle_id' | 'description' | 'status'>[]
}
type FieldData = {
  version: number
  next: number | null
  faults: Fault[]
  sessions: Session[]
  logs: (RecordInfo & { vehicle_id: number; status: Vehicle['status']; owner_id: number | null })[]
}
type Props = {
  tab: '联调' | '故障' | '车况'
  project: Project
  user: Profile
  roster: Profile[]
  openTask: (ownerId: number, id: string) => void
  edit: (editor: FieldEdit) => void
}

const time = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short' })
const views = { '故障': 'faults', '联调': 'sessions', '车况': 'logs' }

export default function FieldPanel({ tab, project, user, roster, openTask, edit }: Props) {
  const token = useAuth(state => state.token)
  const query = useInfiniteQuery({
    queryKey: ['research', user.id, 'field', project.id, project.version, tab],
    gcTime: 0,
    initialPageParam: { offset: 0, version: project.version },
    getNextPageParam: (last: FieldData) => last.next === null ? undefined : { offset: last.next, version: last.version },
    queryFn: async ({ signal, pageParam }) => (await api.get<FieldData>('/research/projects/' + project.id + '/field', {
      signal, params: { view: views[tab], ...pageParam }, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
  if (query.isError) return <p role="alert">{errorMessage(query.error)} <button className="text-brand"
    onClick={() => query.refetch()}>重试</button></p>
  if (!query.data) return <p role="status" className="research-empty">正在读取现场记录…</p>

  const { pages } = query.data
  const { version } = pages[0]
  const more = query.hasNextPage && <button className="text-brand w-full py-3 text-sm"
    disabled={query.isFetchingNextPage} onClick={() => query.fetchNextPage()}>
    {query.isFetchingNextPage ? '加载中…' : '加载更多' + tab + '记录'}
  </button>
  const manage = project.access === 'manage'
  const codes = new Map(project.vehicles.map(vehicle => [vehicle.id, vehicle.code]))
  const names = new Map(roster.map(member => [member.id, member.name]))
  const person = (id: number) => names.get(id) ?? '成员 #' + id

  if (tab === '车况') return <>
    {!pages[0].logs.length && <p className="research-empty">暂无车况记录</p>}
    {pages.flatMap(page => page.logs).map((log, index) => <article key={index} className="research-row research-item items-start">
      <span className={'tag ' + colors[log.status]}>{statuses[log.status]}</span>
      <div>
        <strong>{codes.get(log.vehicle_id)}</strong>{log.owner_id && ' · 负责人 ' + person(log.owner_id)}
        {log.note && <p className="whitespace-pre-wrap">{log.note}</p>}
        <small>{log.actor} · {time.format(log.created_at)}</small>
      </div>
    </article>)}
    {more}
  </>

  if (tab === '联调') {
    const sessions = pages.flatMap(page => page.sessions)
    return <>
      {manage && !!codes.size && <div className="research-actions research-row">
        <button onClick={() => edit({ kind: 'schedule', version })}><CalendarPlus size={16} />预约联调</button>
      </div>}
      {!sessions.length && <p className="research-empty">{codes.size ? '暂无联调安排' : '请先登记实体车'}</p>}
      {sessions.map(session => <article className="research-item field-record" key={session.id}>
        <div className="field-line">
          <strong>{time.format(session.starts_at)}</strong>
          <span>{session.vehicle_ids.map(id => codes.get(id)).join('、')}</span>
          <small>联调 #{session.id} · {session.actor} 预约</small>
        </div>
        <p>参与人 · {session.participant_ids.map(person).join('、')}</p>
        <div className="field-content">{session.items}</div>
        {session.result && <p className="whitespace-pre-wrap">现场结果 · {session.result}</p>}
        {session.issues.map(fault => <p key={fault.id}>
          #{fault.id} · {codes.get(fault.vehicle_id)} · {fault.description}（{states[fault.status]}）
        </p>)}
        <div className="field-line field-links">
          {session.document_url && <a href={session.document_url} target="_blank" rel="noopener noreferrer">
            技术文档 <ExternalLink size={13} />
          </a>}
          <button onClick={() => edit({ kind: 'quick', session, version })}><Wrench size={14} />记录故障</button>
          {manage && !session.result && <button onClick={() => edit({ kind: 'result', session, version })}>记录结果</button>}
        </div>
      </article>)}
      {more}
    </>
  }

  function ticket(fault: Fault) {
    const link = project.tasks.find(item => item.owner_id === fault.task?.owner_id && item.task.id === fault.task.task_id)
    const last = fault.history.at(-1)
    const canFix = manage || (project.access && fault.owner_id === user.id)
    return <article key={fault.id} className="research-item field-record">
      <div className="field-line">
        <span className={'tag ' + accents[fault.status]}>{states[fault.status]}</span>
        <strong>{codes.get(fault.vehicle_id)}</strong>
        {fault.severity && <span>{fault.severity === 'critical' ? '关键' : '一般'} · {fault.module}</span>}
        {fault.owner_id && <span>{person(fault.owner_id)}</span>}
        <small>故障 #{fault.id}{fault.session_id && ' · 联调 #' + fault.session_id}</small>
      </div>
      <div className="field-content">{fault.description}</div>
      {fault.reproduction && <p className="whitespace-pre-wrap">复现 · {fault.reproduction}</p>}
      {last && ['fix', 'pass', 'fail'].includes(last.kind) &&
        <p className="whitespace-pre-wrap">{actions[last.kind]} · {last.note}</p>}
      {link && <button className="text-brand mt-2 text-left" onClick={() => openTask(link.owner_id, link.task.id)}>
        修复任务 · {link.task.title}
      </button>}
      <div className="field-line field-links">
        <details>
          <summary>处理记录（{fault.history.length}）</summary>
          {fault.history.map((entry, index) => <div key={index}>
            <small>{time.format(entry.created_at)} · {entry.actor} · {actions[entry.kind]}</small>
            <p className="whitespace-pre-wrap">{entry.note}</p>
          </div>)}
        </details>
        {manage && (fault.status === 'quick' || fault.status === 'open') &&
          <button onClick={() => edit({ kind: 'ticket', fault, version })}>{fault.status === 'quick' ? '转为工单' : '编辑工单'}</button>}
        {fault.status === 'open' && canFix && <button onClick={() => edit({ kind: 'fix', fault, version })}>提交修复</button>}
        {fault.status === 'retest' && manage && <button onClick={() => edit({ kind: 'retest', fault, version })}>记录复测</button>}
      </div>
    </article>
  }
  const faults = pages.flatMap(page => page.faults)
  const active = faults.filter(fault => fault.status !== 'closed')
  const closed = faults.filter(fault => fault.status === 'closed')
  return <>
    {!active.length && <p className="research-empty">暂无待处理故障</p>}
    {active.map(ticket)}
    {!!closed.length && <details className="field-archive">
      <summary>已关闭故障（{closed.length}{query.hasNextPage && '+'}）</summary>
      {closed.map(ticket)}
      {more}
    </details>}
    {!closed.length && more}
  </>
}
