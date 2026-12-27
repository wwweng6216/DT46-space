import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Archive, CalendarDays, Flag, GripVertical } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTaskArchive } from './tasks'
import { api, errorMessage, fetchVisible, useAuth } from './auth'
import { Modal } from './components/ui/dialog'
import { Button } from './components/ui/button'
import type { BoardIntent } from './TaskDetail'
import { useBoardDrag } from './useBoardDrag'
import { taskGroupScope, type GroupRow } from './groups'
import { stages, taskStage, workflowActions, type Stage, type Task } from './workspace'

type Card = Pick<Task, 'id' | 'title' | 'group' | 'priority' | 'due'> & {
  version: number
  can_manage: boolean
  can_review: boolean
  can_start: boolean
  owner_id: number
  assignee_id: number
  completed: number
  total: number
  responsible: string
  stage: Stage
  overdue: boolean
}
type Summary = { group: string; done: number; total: number; review: number; overdue: number }
type Board = { cards: Card[]; summary?: Summary[] }
type Props = {
  scopePicker: ReactNode
  taskScope: string
  userId: number
  groups: GroupRow[]
  group: string
  select: (group: string) => void
  open: (ownerId: number, id: string) => void
  submit: (task: Task, intent: BoardIntent) => void
}

const lanes = Object.keys(stages) as Stage[]
const cues = {
  start: '开始任务', submit: '填写成果', approve: '查看成果并验收', return: '填写退回原因', reopen: '重新打开',
}

function cardKey(card: Card) {
  return card.owner_id + '/' + card.id
}

function LaneCards({ items, children }: { items: Card[]; children: (card: Card) => ReactNode }) {
  const [limit, setLimit] = useState(12)
  const more = useRef<HTMLButtonElement>(null)
  const remaining = items.length - limit
  useEffect(() => {
    if (!more.current || !window.IntersectionObserver) return
    // 跳转到下一列时，上一列的按钮可能还在固定导航下方，不能继续展开它。
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setLimit(value => value + 20)
    }, { rootMargin: '-120px 0px 480px' })
    observer.observe(more.current)
    return () => observer.disconnect()
  }, [remaining])
  return <>
    {items.slice(0, limit).map(children)}
    {remaining > 0 && <button className="mt-2 min-h-11 w-full text-sm text-brand" ref={more}
      onClick={() => setLimit(value => value + 20)}>显示更多（剩余 {remaining}）</button>}
  </>
}

function dropAction(card: Card, stage: Stage, userId: number) {
  if (card.stage === 'todo' && stage === 'doing' && card.can_start) return 'start'
  if ((card.stage === 'todo' || card.stage === 'doing') && stage === 'review' &&
      card.assignee_id === userId && card.total === card.completed) return 'submit'
  if (card.stage === 'review' && card.can_review) {
    if (stage === 'done') return 'approve'
    if (stage === 'doing') return 'return'
  }
  if (card.stage === 'done' && card.can_manage && stage === 'doing') return 'reopen'
}

type Operation = { card: Card } & (
  | { action: 'start' | BoardIntent }
  | { action: 'sort'; anchor: Card; side: 'before' | 'after' }
)

export function TaskBoard({ scopePicker, userId, taskScope, groups, group, select, open, submit }: Props) {
  const token = useAuth((state) => state.token)
  const [overdue, setOverdue] = useState(false)
  const board = useQuery({
    queryKey: ['board', userId, taskScope],
    staleTime: 10000,
    refetchInterval: 15000,
    queryFn: context => fetchVisible<Board>('/tasks/board', token, context, { scope: taskScope }),
  })
  const client = useQueryClient()
  const [params] = useSearchParams()
  const archiveParams = new URLSearchParams(params)
  archiveParams.set('archive', '1')
  archiveParams.delete('view')
  const archive = useTaskArchive(userId)
  const [selection, setSelection] = useState<{ key: string; stage: Stage; version: number }>()
  const move = useMutation({
    async mutationFn(operation: Operation) {
      const { card, action } = operation
      const path = '/tasks/' + cardKey(card)
      const headers = { Authorization: 'Bearer ' + token }
      if (action === 'sort') {
        await api.put('/tasks/board/order', {
          owner_id: card.owner_id, id: card.id, stage: card.stage, side: operation.side,
          anchor_owner_id: operation.anchor.owner_id, anchor_id: operation.anchor.id,
        }, { headers })
        return '已保存个人排序'
      }
      if (action !== 'start') {
        const { data: task } = await api.get<Task>(path, { headers })
        if (task.version !== card.version || taskStage(task) !== card.stage || !workflowActions(task, userId).includes(action)) {
          return '任务已变更，请重新确认。'
        }
        return { task, action }
      }
      const data = new FormData()
      data.set('kind', action)
      data.set('version', String(card.version))
      data.set('request_id', crypto.randomUUID())
      await api.post(path + '/entries', data, { headers })
      return '已开始任务'
    },
    onSuccess(result) {
      if (typeof result === 'object') submit(result.task, result.action)
    },
    async onSettled(result, _, operation) {
      if (typeof result === 'object') return
      const keys = operation.action === 'sort' ? ['board'] : ['board', 'tasks', 'research', 'feed', 'portfolio']
      await Promise.all(keys.map(key => client.invalidateQueries({ queryKey: [key, userId] })))
    },
  })
  function advance(card: Card, action: keyof typeof cues) {
    setSelection(undefined)
    move.mutate({ card, action })
  }
  function sort(card: Card, anchor: Card, side: 'before' | 'after') {
    setSelection(undefined)
    move.mutate({ card, action: 'sort', anchor, side })
  }
  const scope = taskGroupScope(groups, group)
  const cards = board.data?.cards.filter((card) => (!group || scope.has(card.group)) && (!overdue || card.overdue)) ?? []
  const summary = board.data?.summary?.filter(row => !group || scope.has(row.group))
  const { drag, ghost, begin, suppressClick } = useBoardDrag<Card>((card, { stage, position }) => {
    if (stage !== card.stage) {
      const action = dropAction(card, stage, userId)
      if (action) advance(card, action)
      return
    }
    if (!position) return
    const items = cards.filter(item => item.stage === stage)
    const index = items.findIndex(item => cardKey(item) === cardKey(card))
    const anchor = items.findIndex(item => cardKey(item) === position.anchor)
    if (index < 0 || anchor < 0 || anchor === index) return
    const destination = anchor + Number(position.side === 'after') - Number(index < anchor)
    if (index !== destination) sort(card, items[anchor], position.side)
  })
  const siblings = selection ? cards.filter(item => item.stage === selection.stage) : []
  const current = selection ? siblings.findIndex(item =>
    cardKey(item) === selection.key && item.version === selection.version) : -1
  const menu = siblings[current]
  return (
    <section className="board">
      <div className="board-toolbar board-filters">
        {scopePicker}
        <Link className="archive-link" aria-label="已归档" to={'/board?' + archiveParams}><Archive size={18} /><span>已归档</span></Link>
        <div className="flex items-center gap-3">
          <button className="overdue-filter" aria-pressed={overdue} onClick={() => setOverdue(!overdue)}>仅逾期</button>
          <select aria-label="看板小组" value={group} onChange={(event) => select(event.target.value)}>
            <option value="">全部小组</option>
            {groups.map(row => <option key={row.id} value={row.name}>{row.path}</option>)}
          </select>
        </div>
      </div>
      {archive.isError && <p role="alert">{errorMessage(archive.error)}</p>}
      {archive.isSuccess && archive.variables.action === 'archive' && (
        <div className="archive-feedback" role="status">
          <span className="truncate">已归档「{archive.variables.title}」</span>
          <button onClick={() => archive.mutate({ ...archive.variables, action: 'restore', version: archive.variables.version + 1 })}>撤销</button>
        </div>
      )}
      <div ref={ghost} className="board-ghost" aria-hidden hidden={!drag}>{drag?.card.title}</div>
      {selection && !menu && <Modal title="移动任务" close={() => setSelection(undefined)}>
        <p role="alert">任务已变更或已移出当前看板，请重新选择。</p>
      </Modal>}
      {menu && <Modal title="移动任务" close={() => setSelection(undefined)}>
        <strong className="block break-all">{menu.title}</strong>
        <div className="mt-4 grid gap-3">
          <p className="text-sm">列内顺序仅对自己生效</p>
          <div className="grid grid-cols-2 gap-2">
            <Button variant="outline" disabled={current <= 0}
              onClick={() => sort(menu, siblings[current - 1], 'before')}>上移</Button>
            <Button variant="outline" disabled={current < 0 || current >= siblings.length - 1}
              onClick={() => sort(menu, siblings[current + 1], 'after')}>下移</Button>
          </div>
          {lanes.map(stage => {
            const action = dropAction(menu, stage, userId)
            return action && <Button key={stage} onClick={() => advance(menu, action)}>{cues[action]}</Button>
          })}
        </div>
      </Modal>}
      <span className="sr-only" role="status">{typeof move.data === 'string' && move.data}</span>
      {move.isError && <p role="alert">{errorMessage(move.error)}</p>}
      {move.data === '任务已变更，请重新确认。' && <p role="status">{move.data}</p>}
      {board.isLoading && <p role="status">正在加载看板…</p>}
      {board.isError && <p role="alert">{errorMessage(board.error)}
        <Button variant="ghost" onClick={() => board.refetch()}>重试</Button></p>}
      {board.data && (
        <>
          <div className="lane-jump" role="group" aria-label="跳转到任务状态">
            {lanes.map(stage => (
              <button key={stage} className={'stage-' + stage} data-lane={drag ? stage : undefined}
                data-drop={drag && dropAction(drag.card, stage, userId) && (drag.target?.stage === stage ? 'over' : 'ready')}
                onClick={() => document.getElementById('lane-' + stage)?.scrollIntoView()}>
                {stages[stage]}<b>{cards.filter(card => card.stage === stage).length}</b>
              </button>
            ))}
          </div>
          <div className="board-lanes">
            {lanes.map(stage => {
              const action = drag && dropAction(drag.card, stage, userId)
              const items = cards.filter(card => card.stage === stage)
              const hovering = drag?.target?.stage === stage
              const position = hovering && drag.card.stage === stage ? drag.target?.position : undefined
              return (
                <section className={'lane stage-' + stage} key={stage} id={'lane-' + stage} aria-label={stages[stage]} data-lane={stage}
                  data-drop={action && (hovering ? 'over' : 'ready')}>
                  <h3><i />{stages[stage]} <span>{items.length}</span></h3>
                  {action && <p className="drop-cue">松开{cues[action]}</p>}
                  <LaneCards key={JSON.stringify([taskScope, group, overdue])} items={items}>{card => {
                    const key = cardKey(card)
                    const busy = move.isPending && cardKey(move.variables.card) === key
                    const start = dropAction(card, 'doing', userId) === 'start'
                    const supplement = card.stage === 'review' && card.total > 0 && card.assignee_id === userId
                    const deliver = supplement || dropAction(card, 'review', userId) === 'submit'
                    const canArchive = card.stage === 'done' && card.can_manage
                    const review = card.stage === 'review' && card.can_review
                    return (
                      <article className="board-card" key={key} data-card={key} aria-busy={busy}
                        data-insert={position?.anchor === key ? position.side : undefined}
                        data-dragging={drag && cardKey(drag.card) === key || undefined}
                        onPointerDown={event => {
                          if (!move.isPending) begin(event, card)
                        }}
                        onClickCapture={event => {
                          if (event.detail && suppressClick.current) {
                            event.stopPropagation()
                            suppressClick.current = false
                          }
                        }}>
                        <button className="board-grip" title="拖动排序，或点击移动任务" aria-label={'移动任务 ' + card.title}
                          disabled={move.isPending} onClick={() => setSelection({ key, stage: card.stage, version: card.version })}>
                          <GripVertical size={17} />
                        </button>
                        <button className="board-open" disabled={busy} onClick={() => open(card.owner_id, card.id)}>
                          <span className="flex items-center gap-2">
                            <span className="truncate">{card.group}</span>
                            {card.total > 0 && <small>子任务 {card.completed}/{card.total}</small>}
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
                        {(start || deliver || canArchive || review) && <div className="board-actions">
                          {start && <button disabled={move.isPending} onClick={() => advance(card, 'start')}>开始</button>}
                          {deliver && <button disabled={move.isPending} onClick={() => advance(card, 'submit')}>{supplement ? '补交成果' : '提交成果'}</button>}
                          {review && <button disabled={move.isPending} onClick={() => open(card.owner_id, card.id)}>验收成果</button>}
                          {canArchive && <button className="board-archive" disabled={move.isPending || archive.isPending}
                            onClick={() => archive.mutate({ ...card, action: 'archive' })}>
                            <Archive size={14} />归档
                          </button>}
                        </div>}
                      </article>
                    )
                  }}</LaneCards>
                  {!action && !items.length && <p>暂无任务</p>}
                </section>
              )
            })}
          </div>
        </>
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
