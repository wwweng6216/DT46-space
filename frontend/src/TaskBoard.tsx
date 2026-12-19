import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarDays, Flag, GripVertical, List, Users } from 'lucide-react'
import { useState } from 'react'
import { api, errorMessage, useAuth } from './auth'
import { taskGroupScope, type GroupRow } from './groups'
import { stages, taskStage, workflowActions, type Stage, type Task } from './workspace'

type Card = Pick<Task, 'id' | 'title' | 'group' | 'priority' | 'due'> & {
  owner_id: number
  assigned: boolean
  participant: boolean
  managed: boolean
  shared: boolean
  responsible: string
  stage: Stage
  overdue: boolean
}
type Summary = { group: string; done: number; total: number; review: number; overdue: number }
type Board = { cards: Card[]; summary?: Summary[] }
type Props = {
  userId: number
  groups: GroupRow[]
  group: string
  select: (group: string) => void
  showList: () => void
  open: (ownerId: number, id: string) => void
  submit: (task: Task) => void
}

function canMove(card: Card, userId: number) {
  const worker = card.assigned ? card.participant && card.owner_id !== userId : card.owner_id === userId
  return worker && (card.stage === 'todo' || card.stage === 'doing')
}

function dropAction(card: Card, stage: Stage) {
  if (card.stage === 'todo' && stage === 'doing') return 'start'
  if (stage === (card.assigned ? 'review' : 'done')) return 'submit'
}

export function TaskBoard({ userId, groups, group, select, showList, open, submit }: Props) {
  const token = useAuth((state) => state.token)
  const [overdue, setOverdue] = useState(false)
  const board = useQuery({
    queryKey: ['board', userId],
    staleTime: 0,
    refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<Board>('/tasks/board', {
      headers: { Authorization: 'Bearer ' + token }, signal,
    })).data,
  })
  const client = useQueryClient()
  const [dragging, setDragging] = useState<Card>()
  const [target, setTarget] = useState<Stage>()
  const move = useMutation({
    async mutationFn({ card, action }: { card: Card; action: 'start' | 'submit' }) {
      const path = '/tasks/' + card.owner_id + '/' + card.id
      const headers = { Authorization: 'Bearer ' + token }
      const { data: task } = await api.get<Task>(path, { headers })
      if (taskStage(task) !== card.stage || card.assigned !== Boolean(task.sender_id) ||
          !workflowActions(task).includes(action)) return 'stale'
      if (action === 'submit') return task
      const data = new FormData()
      data.set('kind', action)
      data.set('version', String(task.version))
      data.set('request_id', crypto.randomUUID())
      await api.post(path + '/entries', data, { headers })
      return 'started'
    },
    async onSettled(result) {
      if (typeof result === 'object') return
      await Promise.all(['board', 'tasks', 'research', 'feed', 'requests'].map(key =>
        client.invalidateQueries({ queryKey: [key, userId] })))
    },
  })
  function moveCard(card: Card, action: 'start' | 'submit') {
    if (move.isPending) return
    move.mutate({ card, action }, {
      onSuccess(result) {
        if (typeof result === 'object') submit(result)
      },
    })
  }
  function endDrag() {
    setDragging(undefined)
    setTarget(undefined)
  }
  const scope = taskGroupScope(groups, group)
  const cards = board.data?.cards.filter((card) => (!group || scope.has(card.group)) && (!overdue || card.overdue)) ?? []
  const summary = board.data?.summary?.filter(row => !group || scope.has(row.group))
  return (
    <section className="board">
      <div className="board-toolbar">
        <h2>{group ? '小组看板' : '全部任务'}<span className="board-count">{cards.length}</span></h2>
        <button className="view-switch" onClick={showList}><List size={16} />任务列表</button>
        <div className="flex items-center gap-3">
          <button className="overdue-filter" aria-pressed={overdue} onClick={() => setOverdue(!overdue)}>仅逾期</button>
          <select aria-label="看板小组" value={group} onChange={(event) => select(event.target.value)}>
            <option value="">全部小组</option>
            {groups.map(row => <option key={row.id} value={row.name}>{row.path}</option>)}
          </select>
        </div>
      </div>
      <span className="sr-only" role="status">
        {move.data === 'started' && move.variables.card.title + ' 已开始'}
      </span>
      {move.isError && <p role="alert">{errorMessage(move.error)}</p>}
      {move.data === 'stale' && <p role="status">任务已变更，已刷新看板，请重新确认。</p>}
      {board.isLoading && <p role="status">正在加载看板…</p>}
      {board.isError && <p role="alert">{errorMessage(board.error)}</p>}
      {board.data && (
        <div className="board-lanes">
          {(Object.keys(stages) as Stage[]).map((stage) => {
            const action = dragging && dropAction(dragging, stage)
            const items = cards.filter((card) => card.stage === stage)
            return (
              <section className={'lane stage-' + stage} key={stage} aria-label={stages[stage]}
                data-drop={action && (target === stage ? 'over' : 'ready')}
                onDragOver={event => {
                  if (!action) return
                  event.preventDefault()
                  event.dataTransfer.dropEffect = 'move'
                  setTarget(stage)
                }}
                onDragLeave={event => {
                  if (event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) return
                  if (target === stage) setTarget(undefined)
                }}
                onDrop={event => {
                  if (!dragging || !action) return
                  event.preventDefault()
                  moveCard(dragging, action)
                  endDrag()
                }}>
                <h3><i />{stages[stage]} <span>{items.length}</span></h3>
                {action && <p className="drop-cue">{action === 'start' ? '松开开始任务' : '松开填写成果'}</p>}
                {items.map(card => {
                  const movable = canMove(card, userId)
                  const busy = move.isPending && move.variables.card.id === card.id && move.variables.card.owner_id === card.owner_id
                  return (
                    <article className="board-card" key={card.owner_id + '/' + card.id}
                      aria-busy={busy} draggable={movable && !move.isPending}
                      data-dragging={card === dragging || undefined}
                      onDragStart={event => {
                        if (!movable || move.isPending) return event.preventDefault()
                        event.dataTransfer.effectAllowed = 'move'
                        event.dataTransfer.setData('application/x-dt46-task', card.id)
                        setDragging(card)
                      }}
                      onDragEnd={endDrag}>
                      <button className="board-open" disabled={busy || (!card.participant && !card.managed)}
                        onClick={() => open(card.owner_id, card.id)}>
                        <span className="flex items-center gap-2">
                          {movable && <GripVertical className="grip" size={15} />}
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
                      {movable && <div className="board-actions">
                        {card.stage === 'todo' && <button disabled={move.isPending}
                          onClick={() => moveCard(card, 'start')}>开始</button>}
                        <button disabled={move.isPending} onClick={() => moveCard(card, 'submit')}>
                          提交成果
                        </button>
                      </div>}
                    </article>
                  )
                })}
                {!action && !items.length && <p>暂无任务</p>}
              </section>
            )
          })}
        </div>
      )}
      {summary && (
        <section className="panel listing board-summary">
          <div className="section-head"><h2>{group ? '小组分配进度' : '各组分配进度'}</h2><span>管理范围内</span></div>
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
