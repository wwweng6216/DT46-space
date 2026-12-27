import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useResearch } from './useResearch'
import { sessionSchedule, useField } from './useField'
import { CalendarClock, ChevronDown, ChevronRight, CircleAlert, CircleCheck, Ellipsis, Flag, Layers, Plus, RotateCcw, Trash2, Wrench } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { errorMessage, type Profile } from './auth'
import { Modal } from './components/ui/dialog'
import { useTaskArchive, useTasks } from './tasks'
import { Button } from './components/ui/button'
import { day, dueLabel, priorities, stages, taskGroups, taskStage, type Task } from './workspace'
import { permissions, ResearchEditor, statuses, type Editor } from './ResearchEditor'
import type { FieldEdit } from './FieldEditor'
import './research.css'

const TaskEditor = lazy(() => import('./TaskEditor').then(module => ({ default: module.TaskEditor })))
const Planning = lazy(() => import('./Planning'))
const FieldPanel = lazy(() => import('./FieldPanel'))
const FieldEditor = lazy(() => import('./FieldEditor'))
export const colors = { pending: 'color-0', blocked: 'late', retest: 'color-2', ready: 'color-1' }
export type Member = { user_id: number; name: string; access: keyof typeof permissions; lead: boolean }
export type ProjectCondition = {
  status: keyof typeof statuses
  locked: boolean
  note: string
  owner_id: number | null
  updated_by: string | null
  updated_at: number | null
}
export type Milestone = { id: number; name: string; planned: string; actual: string | null }
export type LinkedTask = { owner_id: number; task: Task }
export type Project = {
  id: number
  name: string
  season_id: number
  version: number
  access: Member['access'] | null
  members: Member[]
  roles: { discipline: string; user_id: number; name: string }[]
  condition: ProjectCondition
  milestones: Milestone[]
  tasks: LinkedTask[]
  task_count: number
  done_count: number
}
type Props = { user: Profile; roster: Profile[]; openTask: (ownerId: number, id: string) => void }

export default function Research({ user, roster, openTask }: Props) {
  const [params, setParams] = useSearchParams()
  const [editor, edit] = useState<Editor>()
  const overview = useResearch(user.id)
  if (overview.isError && !overview.data) return <p role="alert">{errorMessage(overview.error)} <button className="text-brand"
    onClick={() => overview.refetch()}>重试</button></p>
  if (!overview.data) return <p role="status" className="first-task">正在加载研发项目…</p>
  const { seasons, projects } = overview.data
  const focus = projects.find(item => item.id === Number(params.get('project')))
  const season = seasons.find(item => item.id === (focus?.season_id ?? Number(params.get('season')))) ?? seasons[0]
  const current = focus ? [focus] : projects.filter(item => item.season_id === season?.id)
  const admin = user.role === 'captain'
  const trash = overview.data.trash?.filter(item => item.season_id === season?.id) ?? []
  const recycling = admin && params.has('trash')
  function showSeason(id: number, trash = false) {
    const next = new URLSearchParams({ season: String(id) })
    if (trash) next.set('trash', '1')
    setParams(next, { replace: true })
  }
  return (
    <div className="research">
      {overview.isError && <p role="alert">刷新失败，当前显示上次加载的研发项目。
        <button className="text-brand" disabled={overview.isFetching} onClick={() => overview.refetch()}>重试</button>
      </p>}
      {season && <div className="board-toolbar">
        <select aria-label="赛季" value={season.id} onChange={event => showSeason(Number(event.target.value), recycling)}>
          {seasons.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        {(focus || recycling) && <button className="text-brand" onClick={() => showSeason(season.id)}>显示全部项目</button>}
        {!focus && !recycling && admin && <button className="text-brand" onClick={() => edit({ kind: 'season' })}>新建赛季</button>}
        {admin && !recycling && <button className="project-trash-link ml-auto" onClick={() => showSeason(season.id, true)}>
          <Trash2 size={15} />回收站{trash.length > 0 && ' (' + trash.length + ')'}
        </button>}
        {!focus && !recycling && admin && <Button onClick={() => edit({ kind: 'project', season })}>
          <Plus size={16} />新建兵种项目
        </Button>}
      </div>}
      {recycling && <section className="research-project panel listing">
        <h2 className="pt-5 font-semibold">兵种项目回收站</h2>
        {!trash.length && <p className="research-empty">本赛季暂无已删除项目</p>}
        {trash.map(item => <div className="research-row research-item trash-item" key={item.id}>
          <div className="min-w-0 flex-1">
            <strong>{item.name}</strong>
            <p>{new Date(item.deleted_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })} 移入</p>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => edit({ kind: 'restore', item })}><RotateCcw size={15} />恢复</Button>
            <Button variant="ghost" className="purge-project" onClick={() => edit({ kind: 'purge', item, season: season.name })}>
              <Trash2 size={15} />彻底删除
            </Button>
          </div>
        </div>)}
      </section>}
      {!recycling && !current.length && <section className="panel first-task">
        <Layers />
        <h2 className="font-semibold">{season ? '本赛季暂无兵种项目' : '暂无研发赛季'}</h2>
        {admin && !season && <button onClick={() => edit({ kind: 'season' })}>新建赛季</button>}
      </section>}
      {!recycling && current.map(project => <ProjectCard key={project.id + '/' + params.get('tab')} project={project} user={user} edit={edit}
        focused={!!focus} initialTab={focus ? params.get('tab') : null}
        roster={roster} openTask={openTask} />)}
      {editor && <ResearchEditor editor={editor} user={user} roster={roster} close={() => edit(undefined)}
        onSeason={showSeason} />}
    </div>
  )
}

type TaskDialog = { kind: 'create'; project: Project }
  | { kind: 'edit' | 'delete' | 'archive'; project: Project; task: Task }

function ProjectTaskDialog({ dialog, user, roster, projectOnly, close }: {
  dialog: TaskDialog; user: Profile; roster: Profile[]; projectOnly: boolean; close: () => void
}) {
  const { change } = useTasks(user.id, false, 8)
  const archive = useTaskArchive(user.id)
  const { project } = dialog
  const busy = change.isPending || archive.isPending
  const error = change.error ?? archive.error
  if (dialog.kind === 'delete' || dialog.kind === 'archive') {
    const { task } = dialog
    const deleting = dialog.kind === 'delete'
    return <Modal title={deleting ? '删除任务？' : '归档任务？'} close={() => !busy && close()}>
      <strong className="block break-all">{task.title}</strong>
      <p className="my-4 text-sm">{deleting
        ? '将从全队永久删除原任务、评论和全部附件（含回收站中的文件），无法恢复。若只想移出当前兵种项目，请使用「解除关联」。'
        : '归档后仍可从项目查看成果和附件。可以在任务看板的「已归档」中恢复或永久删除。'}</p>
      {error && <p role="alert">{errorMessage(error)}</p>}
      <div className="flex justify-end gap-2">
        <Button variant="outline" disabled={busy} onClick={close}>取消</Button>
        <Button disabled={busy} className={deleting ? 'bg-red-600 hover:bg-red-700' : ''} onClick={() => {
          if (deleting) change.mutate({ task, remove: true }, { onSuccess: close })
          else if (task.version) archive.mutate({ action: 'archive', id: task.id, title: task.title,
            version: task.version, owner_id: task.sender_id ?? user.id }, { onSuccess: close })
        }}>{deleting ? '确认删除' : '确认归档'}</Button>
      </div>
    </Modal>
  }

  const restricted = dialog.kind === 'create' && projectOnly
  const groups = taskGroups(user.groups, []).available
  const members = restricted ? roster.filter(person => project.members.some(member => member.user_id === person.id)) : roster
  return <TaskEditor directEdit user={user} task={dialog.kind === 'edit' ? dialog.task : undefined}
    projectName={project.name} projectOnly={restricted} members={members} groups={groups}
    group={user.departments?.[0] ?? groups[0]} busy={busy} error={error ? errorMessage(error) : undefined}
    save={(fields, remove = false) => {
      const task = dialog.kind === 'create' ? { ...fields, project_id: project.id, project_version: project.version } : fields
      change.mutate({ task, remove }, { onSuccess: close })
    }} close={close} />
}

type CardProps = Props & { project: Project; edit: (editor: Editor) => void; initialTab: string | null; focused: boolean }
type Tab = '任务' | '联调' | '故障' | '车况' | '计划' | '里程碑' | '成员'

function ProjectCard({ project, user, roster, edit, openTask, initialTab, focused }: CardProps) {
  const [tab, setTab] = useState<Tab>(() => {
    if (initialTab === 'plan') return '计划'
    if (initialTab === 'sessions') return '联调'
    if (initialTab === 'faults') return '故障'
    return '任务'
  })
  const [expanded, expand] = useState(true)
  const tabBar = useRef<HTMLDivElement>(null)
  const [fieldEdit, editField] = useState<FieldEdit>()
  const [expandedTask, setExpandedTask] = useState<string>()
  const [taskDialog, setTaskDialog] = useState<TaskDialog>()
  const { members, condition, access, task_count, done_count } = project
  const admin = user.role === 'captain'
  const lead = members.find(member => member.lead)
  const canRequest = admin || lead?.user_id === user.id || project.roles.some(role => role.user_id === user.id)
  const disciplines = new Map<string, string[]>()
  for (const role of project.roles) {
    const names = disciplines.get(role.discipline) ?? []
    names.push(role.name)
    disciplines.set(role.discipline, names)
  }
  const milestones = project.milestones
  const next = milestones.find(item => !item.actual)
  const owner = members.find(member => member.user_id === condition.owner_id)
  const tasks = [...project.tasks]
  tasks.sort(({ task: a }, { task: b }) => Number(a.done) - Number(b.done) ||
    a.due.localeCompare(b.due) || priorities.indexOf(a.priority) - priorities.indexOf(b.priority))
  const today = day()
  function openTab(target: Tab) {
    expand(true)
    setTab(target)
    requestAnimationFrame(() => tabBar.current?.scrollIntoView({ block: 'nearest' }))
  }
  const tabs: [Tab, number?][] = [
    ['任务', project.tasks.length], ['联调'], ['故障'], ['车况'], ['计划'], ['里程碑', milestones.length], ['成员', members.length],
  ]

  return (
    <section className="research-project panel listing" aria-label={project.name}>
      <div className="research-row research-heading">
        <div className="min-w-0">
          <h2>{focused ? project.name : <Link to={'/research?project=' + project.id}>
            {project.name}<ChevronRight size={17} />
          </Link>}</h2>
          <div className="project-owner">
            <p>总负责人 · {lead?.name || '暂缺'}</p>
            {admin && <div className="project-controls">
              <button className="text-brand" onClick={() => edit({ kind: 'edit', project })}>修改</button>
              <button onClick={() => edit({ kind: 'remove', project })}>删除</button>
            </div>}
          </div>
        </div>
        <button className="research-next" onClick={() => openTab('里程碑')}>
          <Flag size={15} />
          {next ? next.name + ' · ' + next.planned : milestones.length ? '里程碑已全部完成' : '暂未安排里程碑'}
        </button>
        <div className="research-progress color-0">
          <p>任务完成 {done_count} / {task_count}{task_count > 0 && <strong>{Math.round(done_count / task_count * 100)}%</strong>}</p>
          <progress aria-label="项目任务完成进度" value={done_count} max={task_count || 1} />
        </div>
      </div>
      {disciplines.size > 0 && <dl className="project-roles" aria-label="分工负责人">
        {Array.from(disciplines, ([discipline, names]) => <div key={discipline}>
          <dt>{discipline}</dt><dd>{names.join('、')}</dd>
        </div>)}
      </dl>}
      {focused && <div className="project-brief">
        <TaskReminder tasks={tasks} user={user} openTab={openTab} openTask={openTask} />
        <NextSession project={project} user={user} openTab={openTab} />
      </div>}
      <div className="research-row research-condition">
        <strong>车况</strong>
        <span className={'tag ' + colors[condition.status]}>{statuses[condition.status]}</span>
        <div className="research-note">
          {condition.note && <p>{condition.note}</p>}
          {condition.updated_at && <small>{condition.updated_by} · {new Date(condition.updated_at).toLocaleString('zh-CN')}</small>}
        </div>
        {owner && <span className="research-owner">跟进人 · {owner.name}</span>}
        {condition.locked ? <button className="text-brand" onClick={() => openTab('故障')}>
          查看故障
        </button> : access === 'manage' && <button className="text-brand" onClick={() => edit({ kind: 'status', project })}>
          更新车况
        </button>}
      </div>
      <div className="research-row research-actions">
        <button onClick={() => editField({ kind: 'quick', version: project.version })}><Wrench size={15} />故障快记</button>
        <button className="ml-auto" aria-expanded={expanded} onClick={() => expand(!expanded)}>
          {expanded ? '收起详情' : '展开详情'}{expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
      </div>
      {expanded && <>
        <div className="tabs" ref={tabBar}>
          {tabs.map(([name, count]) => <button key={name} aria-pressed={tab === name}
            onClick={() => setTab(name)}>{name}{count !== undefined && <span> {count}</span>}</button>)}
        </div>
        <Suspense fallback={<p role="status" className="research-empty">正在加载…</p>}>
          {tab === '计划' && <Planning user={user} project={project} openTask={openTask} />}
          {(tab === '联调' || tab === '故障' || tab === '车况') &&
            <FieldPanel tab={tab} user={user} project={project} roster={roster} openTask={openTask} edit={editField} />}
        </Suspense>
        {tab === '任务' && <>
          {(canRequest || access === 'dispatch' || access === 'manage') && <div className="research-row research-actions">
            <button onClick={() => setTaskDialog({ kind: 'create', project })}><Plus size={15} />新建任务</button>
            {access === 'manage' && <button onClick={() => edit({ kind: 'link', project })}>关联已有任务</button>}
          </div>}
          {task_count > project.tasks.length && !!project.tasks.length &&
            <p className="mt-2">你可以查看其中 {project.tasks.length} 项任务。</p>}
          {!tasks.length && <p className="research-empty">暂无可见任务</p>}
          {taskDialog && <Suspense fallback={<p role="status">正在打开任务…</p>}>
            <ProjectTaskDialog dialog={taskDialog} user={user} roster={roster} projectOnly={!canRequest}
              close={() => setTaskDialog(undefined)} />
          </Suspense>}
          {tasks.map(link => {
            const { task, owner_id } = link
            const key = owner_id + '/' + task.id
            const showActions = expandedTask === key
            const editable = task.can_manage && !task.archived_at
            const stage = taskStage(task)
            const overdue = !task.done && task.due < today
            return <div className="research-row research-item project-task" key={key}>
              <button className="min-w-0 flex-1 text-left" onClick={() => openTask(owner_id, task.id)}>
                <strong>{task.title}</strong>
                <p>{task.group} · {task.assignee_name || '我'} · <span className={overdue ? 'urgent' : undefined}>
                  {overdue && '逾期 '}{!task.done && task.due === today ? '今天截止' : task.due}
                </span></p>
              </button>
              <button className={'stage-label stage-' + stage} onClick={() => openTask(owner_id, task.id)}
                aria-label={'查看任务状态 ' + task.title}>{task.archived_at ? '已归档' : stages[stage]}<ChevronRight size={13} /></button>
              {(editable || access === 'manage' || task.archived_at) && <>
                <button className="icon-action" aria-label={'任务操作 ' + task.title} aria-expanded={showActions}
                  onClick={() => setExpandedTask(showActions ? undefined : key)}><Ellipsis size={19} /></button>
                {showActions && <div className="project-task-actions" onClick={() => setExpandedTask(undefined)}>
                  {editable && <button onClick={() => setTaskDialog({ kind: 'edit', project, task })}>
                    {task.schedule_only ? '调整排期' : '修改'}
                  </button>}
                  {access === 'manage' && <button onClick={() => edit({ kind: 'unlink', project, link })}>解除关联</button>}
                  {editable && !task.schedule_only && <button className={task.done ? '' : 'task-remove'}
                    onClick={() => setTaskDialog({ kind: task.done ? 'archive' : 'delete', project, task })}>
                    {task.done ? '归档' : '删除任务'}
                  </button>}
                  {task.archived_at && <Link to="/board?archive=1">查看归档</Link>}
                </div>}
              </>}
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
            {member.lead && <span className="tag color-0">总负责人</span>}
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

type BriefProps = { project: Project; user: Profile; openTab: (tab: Tab) => void }

type ReminderProps = Pick<BriefProps, 'user' | 'openTab'> & Pick<Props, 'openTask'> & { tasks: LinkedTask[] }

function TaskReminder({ tasks, user, openTab, openTask }: ReminderProps) {
  const today = day()
  const first = tasks.find(({ task }) => !task.done)
  const late = tasks.filter(({ task }) => !task.done && task.due < today).length
  return <button className={'brief-link' + (late ? ' attention' : '')}
    onClick={() => first ? openTask(first.owner_id, first.task.id) : openTab('任务')}>
    {late ? <CircleAlert size={18} /> : <CircleCheck size={18} />}
    <span>
      <small>任务提醒</small>
      <strong>{late ? late + ' 项逾期' : first ? dueLabel(first.task.due) + '截止' : '暂无待办'}</strong>
      <span className="brief-note">{first
        ? (first.task.assignee_name || user.name) + ' · ' + first.task.title
        : '查看项目任务'}</span>
    </span>
    <ChevronRight size={16} />
  </button>
}

const sessionTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' })

function NextSession({ project, user, openTab }: BriefProps) {
  const query = useField(project, user.id, '联调')
  const now = Date.now()
  const pages = query.data?.pages ?? []
  const oldest = pages.at(-1)?.sessions.at(-1)
  const needsMore = query.hasNextPage && (oldest?.starts_at ?? 0) >= now
  const { fetchNextPage, isFetching, isError } = query
  useEffect(() => {
    if (needsMore && !isFetching && !isError) void fetchNextPage()
  }, [needsMore, pages.length, isFetching, isError, fetchNextPage])
  const next = sessionSchedule(pages, now).upcoming[0]
  let title = '暂未预约'
  let note = project.access === 'manage' ? '去预约联调' : '查看联调记录'
  if (isError) {
    title = '联调加载失败'
    note = '点击重试'
  } else if (!query.data || needsMore) {
    title = '正在读取…'
    note = ''
  } else if (next) {
    const date = new Date(next.starts_at + 8 * 3600000).toISOString().slice(0, 10)
    title = dueLabel(date) + ' ' + sessionTime.format(next.starts_at)
    note = next.items
  }
  return <button className="brief-link" onClick={() => isError ? query.refetch() : openTab('联调')}>
    <CalendarClock size={18} />
    <span><small>下次联调</small><strong>{title}</strong><span className="brief-note">{note}</span></span>
    <ChevronRight size={16} />
  </button>
}
