import { useQuery } from '@tanstack/react-query'
import { CalendarDays, Flag, List, Users } from 'lucide-react'
import { useState } from 'react'
import { api, errorMessage, useAuth } from './auth'
import { taskGroupScope, type GroupRow } from './groups'
import { stages, type Stage, type Task } from './workspace'

type Card = Pick<Task, 'id' | 'title' | 'group' | 'priority' | 'due'> & {
  owner_id: number
  assigned: boolean
  participant: boolean
  shared: boolean
  responsible: string
  stage: Stage
  overdue: boolean
}
type Summary = { group: string; done: number; total: number; review: number; overdue: number }
type Board = { cards: Card[]; summary?: Summary[] }
type Props = {
  userId: number
  refresh: () => Promise<Task[] | undefined>
  groups: GroupRow[]
  group: string
  select: (group: string) => void
  showList: () => void
  open: (task: Task) => void
}

export function TaskBoard({ userId, refresh, groups, group, select, showList, open }: Props) {
  const token = useAuth((state) => state.token)
  const [overdue, setOverdue] = useState(false)
  const [missing, setMissing] = useState(false)
  const board = useQuery({
    queryKey: ['board', userId],
    staleTime: 0,
    refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<Board>('/tasks/board', {
      headers: { Authorization: 'Bearer ' + token }, signal,
    })).data,
  })
  const scope = taskGroupScope(groups, group)
  const cards = board.data?.cards.filter((card) => (!group || scope.has(card.group)) && (!overdue || card.overdue)) ?? []
  const summary = board.data?.summary
  async function openCard(card: Card) {
    const tasks = await refresh()
    const task = tasks?.find((item) => item.id === card.id && (item.sender_id ?? userId) === card.owner_id)
    setMissing(!task)
    if (task) open(task)
    else void board.refetch()
  }
  return (
    <section className="board">
      <div className="board-toolbar">
        <h2>小组看板</h2>
        <button className="view-switch" onClick={showList}><List size={16} />任务列表</button>
        <div className="flex items-center gap-3">
          <button className="overdue-filter" aria-pressed={overdue} onClick={() => setOverdue(!overdue)}>仅逾期</button>
          <select aria-label="看板小组" value={group} onChange={(event) => select(event.target.value)}>
            <option value="">全部小组</option>
            {groups.map(row => <option key={row.id} value={row.name}>{row.path}</option>)}
          </select>
        </div>
      </div>
      {board.isLoading && <p role="status">正在加载看板…</p>}
      {board.isError && <p role="alert">{errorMessage(board.error)}</p>}
      {missing && <p role="alert">任务刚刚发生变更，请刷新后查看。</p>}
      {board.data && (
        <div className="board-lanes">
          {(Object.keys(stages) as Stage[]).map((stage) => {
            const items = cards.filter((card) => card.stage === stage)
            return (
              <section className={'lane stage-' + stage} key={stage} aria-label={stages[stage]}>
                <h3><i />{stages[stage]} <span>{items.length}</span></h3>
                {items.map((card) => (
                  <button className="board-card" key={card.owner_id + '/' + card.id}
                    disabled={!card.participant} onClick={() => openCard(card)}>
                    <span className="flex items-center gap-2">
                      <span className="truncate">{card.group}</span>
                      {!card.assigned && <span>个人</span>}
                      {card.shared && <Users size={14} aria-label="小组公开" />}
                      <Flag size={14} className={'ml-auto flag priority-' + card.priority} aria-label={card.priority + '优先级'} />
                    </span>
                    <strong>{card.title}</strong>
                    <span className="flex flex-wrap items-center justify-between gap-1">
                      <span className="truncate">{card.responsible}</span>
                      <time dateTime={card.due} title={card.due} className={card.overdue ? 'urgent' : ''}>
                        <CalendarDays size={13} />{card.overdue && '逾期 '}{card.due.slice(5).replace('-', '/')}
                      </time>
                    </span>
                  </button>
                ))}
                {!items.length && <p>暂无任务</p>}
              </section>
            )
          })}
        </div>
      )}
      {summary && (
        <section className="panel listing board-summary">
          <div className="section-head"><h2>各组分配进度</h2><span>队长视图</span></div>
          {!summary.length && <p className="pb-4 text-sm text-slate-500">暂无已分配任务</p>}
          {summary.map((row) => (
            <button key={row.group} onClick={() => { select(row.group); setOverdue(false) }}>
              <strong>{row.group}</strong>
              <progress value={row.done} max={row.total} aria-label={row.group + '完成进度'} />
              <span>完成 {row.done}/{row.total}</span>
              <span>待验收 {row.review}</span>
              <span className={row.overdue ? 'urgent' : ''}>逾期 {row.overdue}</span>
            </button>
          ))}
        </section>
      )}
    </section>
  )
}
