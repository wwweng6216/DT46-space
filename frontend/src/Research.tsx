import { lazy, Suspense, useState } from 'react'
import { useResearch } from './useResearch'
import { ChevronDown, ChevronRight, Flag, Layers, Plus, Wrench } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { errorMessage, type Profile } from './auth'
import { Button } from './components/ui/button'
import { day, priorities, stages, taskStage, type Task } from './workspace'
import { permissions, ResearchEditor, statuses, type Editor } from './ResearchEditor'
import type { FieldEdit } from './FieldEditor'
import './research.css'

const Planning = lazy(() => import('./Planning'))
const FieldPanel = lazy(() => import('./FieldPanel'))
const FieldEditor = lazy(() => import('./FieldEditor'))
export const colors = { pending: 'color-0', blocked: 'late', retest: 'color-2', ready: 'color-1' }
export type Member = { user_id: number; name: string; access: keyof typeof permissions; lead: boolean }
export type Vehicle = {
  id: number
  code: string
  status: keyof typeof statuses
  locked: boolean
  note: string
  owner_id: number | null
  updated_by: string | null
  updated_at: number | null
}
export type Milestone = { id: number; name: string; planned: string; actual: string | null }
export type LinkedTask = { owner_id: number; task: Task; vehicle_ids: number[] }
export type Project = {
  id: number
  name: string
  season_id: number
  version: number
  access: Member['access'] | null
  members: Member[]
  vehicles: Vehicle[]
  milestones: Milestone[]
  tasks: LinkedTask[]
  task_count: number
  done_count: number
}
type Props = { user: Profile; roster: Profile[]; openTask: (ownerId: number, id: string) => void }

export default function Research({ user, roster, openTask }: Props) {
  const [params, setParams] = useSearchParams()
  const [selected, select] = useState<number>()
  const [editor, edit] = useState<Editor>()
  const overview = useResearch(user.id)
  if (overview.isError) return <p role="alert">{errorMessage(overview.error)} <button className="text-brand"
    onClick={() => overview.refetch()}>重试</button></p>
  if (!overview.data) return <p role="status" className="first-task">正在加载研发项目…</p>
  const { seasons, projects } = overview.data
  const focus = projects.find(item => item.id === Number(params.get('project')))
  const season = seasons.find(item => item.id === (focus?.season_id ?? selected)) ?? seasons[0]
  const current = focus ? [focus] : projects.filter(item => item.season_id === season?.id)
  const admin = user.role === 'captain'
  return (
    <div className="research">
      {season && <div className="board-toolbar">
        <select aria-label="赛季" value={season.id} onChange={event => {
          select(Number(event.target.value))
          if (focus) setParams({})
        }}>
          {seasons.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        {focus && <button className="text-brand" onClick={() => { select(season.id); setParams({}) }}>显示全部项目</button>}
        {!focus && admin && <button className="text-brand" onClick={() => edit({ kind: 'season' })}>新建赛季</button>}
        {!focus && admin && <Button className="ml-auto" onClick={() => edit({ kind: 'project', season })}>
          <Plus size={16} />新建兵种项目
        </Button>}
      </div>}
      {!current.length && <section className="panel first-task">
        <Layers />
        <h2 className="font-semibold">{season ? '本赛季暂无兵种项目' : '暂无研发赛季'}</h2>
        {admin && !season && <button onClick={() => edit({ kind: 'season' })}>新建赛季</button>}
      </section>}
      {current.map(project => <ProjectCard key={project.id + '/' + params.get('tab')} project={project} user={user} edit={edit}
        initialTab={focus ? params.get('tab') : null}
        roster={roster} openTask={openTask} />)}
      {editor && <ResearchEditor editor={editor} user={user} roster={roster} close={() => edit(undefined)}
        onCreated={select} />}
    </div>
  )
}

type CardProps = Props & { project: Project; edit: (editor: Editor) => void; initialTab: string | null }
type Tab = '任务' | '联调' | '故障' | '车况' | '计划' | '里程碑' | '成员'

function ProjectCard({ project, user, roster, edit, openTask, initialTab }: CardProps) {
  const [tab, setTab] = useState<Tab>(() => {
    if (initialTab === 'plan') return '计划'
    if (initialTab === 'sessions') return '联调'
    if (initialTab === 'faults') return '故障'
    return '任务'
  })
  const [expanded, expand] = useState(true)
  const [vehicleId, filter] = useState<number>()
  const [fieldEdit, editField] = useState<FieldEdit>()
  const { members, vehicles, access, task_count, done_count } = project
  const admin = user.role === 'captain'
  const lead = members.find(member => member.lead)
  const canRequest = admin || (access && lead?.user_id === user.id)
  const milestones = project.milestones
  const next = milestones.find(item => !item.actual)
  const selected = vehicles.find(vehicle => vehicle.id === vehicleId)
  const tasks = project.tasks.filter(link => !selected || link.vehicle_ids.includes(selected.id))
  tasks.sort(({ task: a }, { task: b }) => Number(a.done) - Number(b.done) ||
    a.due.localeCompare(b.due) || priorities.indexOf(a.priority) - priorities.indexOf(b.priority))
  const today = day()
  const tabs: [Tab, number?][] = [
    ['任务', project.tasks.length], ['联调'], ['故障'], ['车况'], ['计划'], ['里程碑', milestones.length], ['成员', members.length],
  ]

  return (
    <section className="research-project panel listing" aria-label={project.name}>
      <div className="research-row research-heading">
        <div className="min-w-0">
          <h2>{project.name}</h2>
          <p>负责人 · {lead?.name || '暂缺'}</p>
        </div>
        <button className="research-next" onClick={() => { expand(true); setTab('里程碑') }}>
          <Flag size={15} />
          {next ? next.name + ' · ' + next.planned : milestones.length ? '里程碑已全部完成' : '暂未安排里程碑'}
        </button>
        <div className="research-progress color-0">
          <p>项目任务完成 {done_count} / {task_count}</p>
          <progress aria-label="项目任务完成进度" value={done_count} max={task_count || 1} />
        </div>
      </div>
      {vehicles.map(vehicle => {
        const owner = members.find(member => member.user_id === vehicle.owner_id)
        return <div key={vehicle.id} className="research-row research-car">
          <button aria-pressed={expanded && tab === '任务' && selected?.id === vehicle.id}
            onClick={() => {
              filter(tab === '任务' && expanded && vehicle.id === selected?.id ? undefined : vehicle.id)
              expand(true)
              setTab('任务')
            }}>
            {vehicle.code}<ChevronRight size={14} />
          </button>
          <span className={'tag ' + colors[vehicle.status]}>{statuses[vehicle.status]}</span>
          <div className="research-note">
            {vehicle.note && <p>{vehicle.note}</p>}
            {vehicle.updated_at && <small>{vehicle.updated_by} · {new Date(vehicle.updated_at).toLocaleString('zh-CN')}</small>}
          </div>
          <span className="research-owner">{owner ? '负责人 · ' + owner.name : '暂未指定'}</span>
          {vehicle.locked ? <button className="text-brand" onClick={() => { expand(true); setTab('故障') }}>
            查看故障
          </button> : access === 'manage' && <button className="text-brand" aria-label={vehicle.code + ' 更新车况'}
            onClick={() => edit({ kind: 'status', project, vehicle })}>更新车况</button>}
        </div>
      })}
      <div className="research-row research-actions">
        {!vehicles.length && <p>暂无实体车</p>}
        {!!vehicles.length && <button onClick={() => editField({
          kind: 'quick', version: project.version, vehicle: tab === '任务' ? selected : undefined,
        })}><Wrench size={15} />故障快记</button>}
        {admin && <button onClick={() => edit({ kind: 'vehicle', project })}><Plus size={15} />添加实体车</button>}
        <button className="ml-auto" aria-expanded={expanded} onClick={() => expand(!expanded)}>
          {expanded ? '收起详情' : '展开详情'}{expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
      </div>
      {expanded && <>
        <div className="tabs">
          {tabs.map(([name, count]) => <button key={name} aria-pressed={tab === name}
            onClick={() => { setTab(name); filter(undefined) }}>{name}{count !== undefined && <span> {count}</span>}</button>)}
        </div>
        <Suspense fallback={<p role="status" className="research-empty">正在加载…</p>}>
          {tab === '计划' && <Planning user={user} project={project} openTask={openTask} />}
          {(tab === '联调' || tab === '故障' || tab === '车况') &&
            <FieldPanel tab={tab} user={user} project={project} roster={roster} openTask={openTask} edit={editField} />}
        </Suspense>
        {tab === '任务' && <>
          {(canRequest || access === 'dispatch' || access === 'manage' || selected) && <div className="research-row research-actions">
            {selected && <button className="mr-auto" onClick={() => filter(undefined)}>{selected.code} ×</button>}
            {canRequest && <Link to={'/tasks?view=requests&create=1&project=' + project.id}>发起需求</Link>}
            {access === 'manage' && <button onClick={() => edit({ kind: 'link', project, selected })}>关联已有任务</button>}
            {(access === 'dispatch' || access === 'manage') &&
              <button onClick={() => edit({ kind: 'assign', project, selected })}><Plus size={15} />派发任务</button>}
          </div>}
          {!selected && task_count > project.tasks.length && !!project.tasks.length &&
            <p className="mt-2">你可以查看其中 {project.tasks.length} 项任务。</p>}
          {!tasks.length && <p className="research-empty">{selected ? '该车暂无可见任务' : '暂无可见任务'}</p>}
          {tasks.map(link => {
            const { task, owner_id, vehicle_ids } = link
            const stage = taskStage(task)
            const overdue = !task.done && task.due < today
            const codes = vehicles.filter(item => vehicle_ids.includes(item.id)).map(item => item.code)
            return <div className="research-row research-item" key={owner_id + '/' + task.id}>
              <button className="min-w-0 flex-1 text-left" onClick={() => openTask(owner_id, task.id)}>
                <strong>{task.title}</strong>
                <p>{task.group} · {task.assignee_name || '我'} · <span className={overdue ? 'urgent' : undefined}>
                  {overdue && '逾期 '}{!task.done && task.due === today ? '今天截止' : task.due}
                </span> · {codes.join('、') || '整个项目'}</p>
              </button>
              <span className={'stage-label stage-' + stage}>{stages[stage]}</span>
              {access === 'manage' && task.can_manage && <button className="text-brand"
                onClick={() => edit({ kind: 'link', project, link })}>调整关联</button>}
            </div>
          })}
        </>}
        {tab === '里程碑' && <>
          {access === 'manage' && <div className="research-actions research-row">
            <button onClick={() => edit({ kind: 'milestone', project })}><Plus size={15} />添加里程碑</button>
          </div>}
          {!milestones.length && <p className="research-empty">暂无里程碑</p>}
          {milestones.map(item => <div className="research-row research-item" key={item.id}>
            <div className="min-w-0 flex-1">
              <strong>{item.name}</strong>
              <p>计划 {item.planned} · {item.actual ? '完成 ' + item.actual : '未完成'}</p>
            </div>
            {access === 'manage' && <button className="text-brand"
              onClick={() => edit({ kind: 'milestone', project, milestone: item })}>编辑里程碑</button>}
          </div>)}
        </>}
        {tab === '成员' && <>
          {admin && <div className="research-actions research-row">
            <button onClick={() => edit({ kind: 'member', project })}><Plus size={15} />添加成员</button>
          </div>}
          {!members.length && <p className="research-empty">暂无项目成员</p>}
          {members.map(member => <div className="research-row research-item" key={member.user_id}>
            <strong className="min-w-0 flex-1">{member.name} <small>#{member.user_id}</small></strong>
            {member.lead && <span className="tag color-0">负责人</span>}
            <span>{permissions[member.access]}</span>
            {admin && <button className="text-brand" onClick={() => edit({ kind: 'member', project, member })}>
              编辑授权
            </button>}
          </div>)}
        </>}
      </>}
      {fieldEdit && <Suspense fallback={<p role="status">正在打开…</p>}>
        <FieldEditor editor={fieldEdit} project={project} user={user} roster={roster}
          close={() => editField(undefined)} saved={() => {
            if (fieldEdit.kind === 'quick') { expand(true); setTab('故障') }
            editField(undefined)
          }} />
      </Suspense>}
    </section>
  )
}
