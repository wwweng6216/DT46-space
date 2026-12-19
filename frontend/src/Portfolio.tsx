import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ClipboardCheck, ExternalLink, NotebookTabs, Users, Wrench } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import './portfolio.css'

type Props = { user: Profile; roster: Profile[]; openTask: (ownerId: number, id: string) => void }
type TaskDetail = { task_id: string; owner_id: number; collaborators: string[]; rework: number; links: string[] }
type Item = { source_id: number; at: number; title: string; scope: string } & (
  | { kind: 'task' }
  | ({ kind: 'task' } & TaskDetail)
  | { kind: 'session'; result: string; links: string[]; participant_ids?: number[] }
  | { kind: 'retest'; result: string; fault_id: number; passed: boolean }
)
type View = 'details' | 'shared'
type Page = {
  view: View
  can_detail: boolean
  stats: Record<Item['kind'], number> | null
  items: Item[]
  next: number | null
  previous: number | null
}
const date = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short' })
const categories = [
  { kind: 'task', title: '验收任务', Icon: ClipboardCheck },
  { kind: 'session', title: '联调参与', Icon: Users },
  { kind: 'retest', title: '故障复测', Icon: Wrench },
] satisfies { kind: Item['kind']; title: string; Icon: typeof Users }[]

export default function Portfolio({ user, roster, openTask }: Props) {
  const token = useAuth(state => state.token)
  const [member, selectMember] = useState(user.id)
  const [period, setPeriod] = useState('all')
  const [view, setView] = useState<View>('details')
  const [offset, setOffset] = useState(0)
  const { data, error, refetch } = useQuery({
    queryKey: ['portfolio', user.id, member, period, view, offset],
    gcTime: 0,
    staleTime: 0,
    refetchInterval: 60000,
    queryFn: async ({ signal }) => (await api.get<Page>('/portfolio', {
      params: { member_id: member, period, view, offset }, signal, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
  const names = new Map(roster.map(person => [person.id, person.name]))
  const switchView = (next: View) => {
    setView(next)
    setOffset(0)
  }
  return (
    <div className="portfolio">
      <div className="board-toolbar">
        <select aria-label="档案成员" value={member} onChange={event => {
          selectMember(Number(event.target.value))
          switchView('details')
        }}>
          <option value={user.id}>我的档案</option>
          {roster.filter(person => person.id !== user.id).map(person =>
            <option key={person.id} value={person.id}>{person.name} · #{person.id}</option>)}
        </select>
        <select aria-label="贡献时间" value={period} onChange={event => {
          setPeriod(event.target.value)
          setOffset(0)
        }}>
          <option value="all">全部时间</option>
          <option value="this_week">本周</option>
          <option value="last_week">上周</option>
        </select>
      </div>
      {error ? <p role="alert">{errorMessage(error)} <button className="text-brand" onClick={() => refetch()}>重试</button></p>
        : !data ? <p role="status" className="first-task">正在加载贡献档案…</p>
        : <section className="panel listing">
          {data.can_detail ? <div className="tabs">
            <button aria-pressed={data.view === 'details'} onClick={() => switchView('details')}>贡献明细</button>
            <button aria-pressed={data.view === 'shared'} onClick={() => switchView('shared')}>分享成果</button>
          </div> : <h2 className="font-semibold">分享成果</h2>}
          {data.stats && <div className="stats">
            {categories.map(({ kind, title, Icon }, index) => <div className={'stat color-' + index} key={kind}>
              <span className="stat-icon"><Icon size={21} /></span>
              <div><span>{title}</span><strong>{data.stats?.[kind]}</strong></div>
            </div>)}
          </div>}
          {!data.items.length && <div className="first-task"><NotebookTabs />
            {data.view === 'shared' ? '这段时间暂无可见的分享成果' : '这段时间暂无贡献记录'}
          </div>}
          {data.items.map(item => <RecordRow key={item.kind + item.source_id} item={item} names={names}
            openTask={openTask} />)}
          {(data.previous !== null || data.next !== null) && <div className="portfolio-pages">
            <button disabled={data.previous === null} onClick={() => setOffset(data.previous ?? 0)}>上一页</button>
            <button disabled={data.next === null} onClick={() => setOffset(data.next ?? 0)}>下一页</button>
          </div>}
        </section>}
    </div>
  )
}

function RecordRow({ item, names, openTask }: {
  item: Item; names: Map<number, string>; openTask: Props['openTask']
}) {
  const label = item.kind === 'task' ? '验收通过' : item.kind === 'session' ? '联调 #' + item.source_id
    : '故障 #' + item.fault_id + (item.passed ? ' · 复测通过' : ' · 复测失败')
  return (
    <article className="portfolio-record">
      <div className="portfolio-meta"><span>{label}</span>{item.scope}<time>{date.format(item.at)}</time></div>
      {'task_id' in item ? <>
        <button className="text-brand text-left font-semibold" onClick={() => openTask(item.owner_id, item.task_id)}>
          {item.title}
        </button>
        <p>返工 {item.rework} 次{item.collaborators.length > 0 && ' · 协作 ' + item.collaborators.join('、')}</p>
      </> : <h3 className="font-semibold">{item.title}</h3>}
      {'result' in item && <p>{item.result}</p>}
      {item.kind === 'session' && item.participant_ids && <p>参与 {item.participant_ids.map(id =>
        names.get(id) ?? '#' + id).join('、')}</p>}
      {'links' in item && item.links.map(url => <a key={url} href={url} target="_blank" rel="noreferrer">
        <ExternalLink size={14} />{url}
      </a>)}
    </article>
  )
}
