import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link2, Plus } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import type { Milestone, Project } from './Research'
import type { Task } from './workspace'
import './planning.css'

type Impact = { predecessors: number[]; risks: string[] }
type PlannedTask = Impact & Pick<Task, 'id' | 'title' | 'due' | 'done'> & {
  sequence: number
  owner_id: number
  assignee: string
  start: string | null
}
type Checkpoint = Impact & Omit<Milestone, 'actual'>
type Plan = {
  version: number
  today: string
  tasks: PlannedTask[]
  milestones: (Impact & Milestone)[]
  checkpoints: Checkpoint[]
}
type Props = { user: Profile; project: Project; openTask: (ownerId: number, id: string) => void }
type Editor =
  | { kind: 'dependency' }
  | { kind: 'start'; task: PlannedTask }
  | { kind: 'checkpoint'; item?: Checkpoint }
const labels = { task: '后续任务', milestone: '项目里程碑', checkpoint: '赛季节点' }
type Row = Impact & { target: number; name: string; end: string } & (
  | { kind: 'task'; task: PlannedTask }
  | { kind: 'milestone'; actual: string | null }
  | { kind: 'checkpoint'; item: Checkpoint }
)

function planRows(plan: Plan) {
  const rows: Row[] = [
    ...plan.tasks.map((task): Row => ({
      ...task, kind: 'task', task, target: task.sequence, name: task.title, end: task.due,
    })),
    ...plan.milestones.map((item): Row => ({
      ...item, kind: 'milestone', target: item.id, end: item.planned,
    })),
    ...plan.checkpoints.map((item): Row => ({
      ...item, kind: 'checkpoint', item, target: item.id, end: item.planned,
    })),
  ]
  return rows.sort((a, b) => a.end.localeCompare(b.end))
}

function downstream(rows: Row[], source: number) {
  const next = new Map<number, Row[]>()
  for (const row of rows) {
    for (const id of row.predecessors) {
      const children = next.get(id) ?? []
      children.push(row)
      next.set(id, children)
    }
  }
  const selected = new Set<Row>()
  const queue = [source]
  for (const id of queue) {
    for (const row of next.get(id) ?? []) {
      if (selected.has(row)) continue
      selected.add(row)
      if (row.kind === 'task') queue.push(row.target)
    }
  }
  return selected
}

function DependencyFields({ plan }: { plan: Plan }) {
  const [source, select] = useState<number>()
  const [kind, change] = useState<Row['kind']>('task')
  const options = planRows(plan).filter(row =>
    row.kind === kind && (kind !== 'task' || row.target !== source) && (!source || !row.predecessors.includes(source)),
  )
  return <>
    <label>前置任务
      <select required name="source" defaultValue="" onChange={event => select(Number(event.target.value))}>
        <option value="">请选择前置任务</option>
        {plan.tasks.map(task => <option key={task.sequence} value={task.sequence}>
          {task.title} · {task.assignee} · {task.due}
        </option>)}
      </select>
    </label>
    <label>影响对象
      <select name="kind" value={kind} onChange={event => {
        const value = event.target.value
        if (value === 'task' || value === 'milestone' || value === 'checkpoint') change(value)
      }}>
        {Object.entries(labels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select>
    </label>
    <label>{labels[kind]}
      <select required name="target" key={kind + source} defaultValue="">
        <option value="">{options.length ? '请选择' : '暂无可关联的对象'}</option>
        {options.map(row => <option key={row.target} value={row.target}>
          {row.name} · {row.kind === 'task' && row.task.assignee + ' · '}{row.end}
        </option>)}
      </select>
    </label>
  </>
}

function request(editor: Editor, fields: FormData) {
  switch (editor.kind) {
    case 'dependency':
      return { method: 'post', path: '/dependencies', data: {
        source: Number(fields.get('source')), kind: fields.get('kind'), target: Number(fields.get('target')),
      } }
    case 'checkpoint':
      return {
        method: editor.item ? 'put' : 'post',
        path: '/checkpoints' + (editor.item ? '/' + editor.item.id : ''),
        data: { name: String(fields.get('name')).trim(), planned: fields.get('planned') },
      }
    case 'start':
      return { method: 'put', path: '/tasks/' + editor.task.sequence + '/start', data: { start: fields.get('start') || null } }
  }
}

function timeline(rows: Row[], today: string) {
  const dates = [today]
  for (const row of rows) {
    dates.push(row.end)
    if (row.kind === 'task' && row.task.start) dates.push(row.task.start)
  }
  dates.sort()
  const day = 86400000
  const min = Date.parse(dates[0]) - day
  const max = Date.parse(dates[dates.length - 1]) + day
  const position = (value: string) => 100 * (Date.parse(value) - min) / (max - min)
  const ticks = [min, (min + max) / 2, max].map(ms => new Date(ms).toISOString().slice(0, 10))
  return { ticks, position }
}

export default function Planning({ project, user, openTask }: Props) {
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const [editor, edit] = useState<Editor & { version: number }>()
  const [focus, inspect] = useState<number>()
  const url = '/research/projects/' + project.id + '/plan'
  const headers = { Authorization: 'Bearer ' + token }
  const query = useQuery({
    queryKey: ['research', user.id, 'plan', project.id, project.version],
    gcTime: 0,
    refetchInterval: 60000,
    queryFn: async ({ signal }) => (await api.get<Plan>(url, { signal, headers })).data,
  })
  const save = useMutation({
    mutationFn: ({ method, path, data }: { method: string; path: string; data?: object }) =>
      api.request({ method, url: url + path, data, headers }),
    onSuccess: () => edit(undefined),
    onSettled: () => client.invalidateQueries({ queryKey: ['research', user.id] }),
  })
  if (query.isError) return <p role="alert">{errorMessage(query.error)} <button className="text-brand"
    onClick={() => query.refetch()}>重试</button></p>
  const plan = query.data
  if (!plan) return <p role="status" className="research-empty">正在加载项目计划…</p>
  const manage = project.access === 'manage'
  const captain = user.role === 'captain'
  const busy = save.isPending
  const show = (item: Editor) => {
    save.reset()
    edit({ ...item, version: plan.version })
  }
  const close = () => {
    if (busy) return
    save.reset()
    edit(undefined)
  }
  const tasks = new Map(plan.tasks.map(task => [task.sequence, task]))
  const rows = planRows(plan)
  const source = focus && tasks.get(focus)
  const affected = source && downstream(rows, source.sequence)
  const { ticks, position } = timeline(rows, plan.today)
  const error = save.error && <p role="alert" className="text-red-600">{errorMessage(save.error)}</p>
  return <div className="planning">
    <div className="research-row research-actions">
      <strong className="mr-auto">项目甘特图</strong>
      {captain && <button disabled={busy} onClick={() => show({ kind: 'checkpoint' })}><Plus size={15} />添加赛季节点</button>}
      {manage && !!plan.tasks.length && rows.length > 1 &&
        <button disabled={busy} onClick={() => show({ kind: 'dependency' })}><Link2 size={15} />添加依赖</button>}
    </div>
    {!editor && error}
    {!rows.length && <p className="research-empty">暂无可见任务和节点</p>}
    {source && affected && <div className="plan-filter">
      <span>{source.title} 的下游任务和节点 · {affected.size}</span>
      <button className="text-brand" onClick={() => inspect(undefined)}>显示全部</button>
    </div>}
    {!!rows.length && <div className="plan-line plan-axis">
      <span>圆点为截止日，菱形为节点，虚线为今天</span>
      <div>{ticks.map(tick => <time key={tick}>{tick}</time>)}</div>
    </div>}
    {rows.map(row => {
      const { target, kind, name, risks, end } = row
      if (affected && !affected.has(row) && !(kind === 'task' && target === focus)) return null
      const task = row.kind === 'task' ? row.task : undefined
      const done = task?.done || (row.kind === 'milestone' && row.actual)
      const color = done ? 'color-1' : risks.length ? 'late' : task ? 'color-0' : 'color-3'
      const start = task?.start && task.start <= end ? task.start : end
      return <div key={kind + target} className={'plan-line ' + color}>
        <div className="plan-summary">
          {task ? <button className="text-left" onClick={() => openTask(task.owner_id, task.id)}>{name}</button>
            : <strong>{labels[kind]} · {name}</strong>}
          <p>{task ? [task.assignee, task.start ? task.start + ' 至 ' + end : '截止 ' + end, task.done && '已完成']
            .filter(Boolean).join(' · ') : '计划 ' + end + (done ? ' · 完成 ' + done : '')}</p>
          {!!risks.length && <strong className="plan-risk">{risks.join(' · ')}</strong>}
          {row.predecessors.map(id => {
            const previous = tasks.get(id)
            if (!previous) return null
            return <div className="plan-edge" key={id}>
              <button onClick={() => openTask(previous.owner_id, previous.id)}>前置 · {previous.title}</button>
              {manage && <button disabled={busy} aria-label={'移除 ' + previous.title + ' 到 ' + name + ' 的依赖'}
                onClick={() => save.mutate({ method: 'delete',
                  path: '/dependencies/' + id + '/' + kind + '/' + target + '?version=' + plan.version })}>移除</button>}
            </div>
          })}
          <div className="plan-ops">
            {task && <button onClick={() => inspect(target)}>影响范围</button>}
            {task && manage && <button disabled={busy} onClick={() => show({ kind: 'start', task })}>
              {task.start ? '调整开始' : '设置开始'}</button>}
            {row.kind === 'checkpoint' && captain && <button disabled={busy}
              onClick={() => show({ kind: 'checkpoint', item: row.item })}>编辑赛季节点</button>}
          </div>
        </div>
        <div className="plan-track" aria-hidden="true">
          <i className="plan-today" style={{ left: position(plan.today) + '%' }} />
          {start !== end && <i className="plan-bar"
            style={{ left: position(start) + '%', width: position(end) - position(start) + '%' }} />}
          <i className={task ? 'plan-dot' : 'plan-diamond'} style={{ left: position(end) + '%' }} />
        </div>
      </div>
    })}
    {editor && <Modal title={editor.kind === 'dependency' ? '添加依赖' : editor.kind === 'start' ? '计划开始日期' : '赛季节点'} close={close}>
      <form className="research-editor grid gap-4" onSubmit={event => {
        event.preventDefault()
        const change = request(editor, new FormData(event.currentTarget))
        if (!busy) save.mutate({ ...change, data: { ...change.data, version: editor.version } })
      }}>
        <fieldset className="grid min-w-0 gap-4" disabled={busy}>
          {editor.kind === 'dependency' && <DependencyFields plan={plan} />}
          {editor.kind === 'start' && <>
            <p>{editor.task.title} · 截止 {editor.task.due}</p>
            <label>开始日期（留空清除）<input type="date" name="start" max={editor.task.due} defaultValue={editor.task.start ?? ''} /></label>
          </>}
          {editor.kind === 'checkpoint' && <>
            <label>赛季节点名称<input name="name" maxLength={80} required defaultValue={editor.item?.name} /></label>
            <label>计划日期<input name="planned" type="date" required defaultValue={editor.item?.planned} /></label>
            <p className="text-sm text-slate-500">同一赛季的所有项目共用此节点。</p>
          </>}
        </fieldset>
        {error}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
          <Button disabled={busy}>{busy ? '保存中…' : '保存'}</Button>
        </div>
      </form>
    </Modal>}
  </div>
}
