import { lazy, Suspense, useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Activity,
  Bell,
  CalendarClock,
  CalendarDays,
  Check,
  ChevronRight,
  ChevronsUpDown,
  ChevronDown,
  CircleAlert,
  CircleCheckBig,
  CircleDashed,
  ClipboardList,
  Flag,
  History,
  Inbox,
  Kanban,
  LayoutDashboard,
  LogOut,
  PanelLeft,
  Paperclip,
  Plus,
  ReceiptText,
  RefreshCw,
  Search,
  SquareCheckBig,
  Trash2,
  Undo2,
  Users,
  type LucideIcon,
} from 'lucide-react'
import { errorMessage, type Profile } from './auth'
import { useMembers, useTasks } from './tasks'
import { statuses, useExpenses } from './expenses'
import { useActivityPages, useInbox, type ActivityAction } from './inbox'
import { filterRoster, flattenGroups, taskGroupScope, type GroupRow } from './groups'
import { TaskEditor } from './TaskEditor'
import { TaskBoard } from './TaskBoard'
import { ThemePicker } from './ThemePicker'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import {
  changeTask,
  day,
  dueLabel,
  elapsed,
  filterTasks,
  taskGroups,
  stages,
  taskStage,
  overview,
  previewData,
  previewFeed,
  taskKey,
  type Activity as Event,
  type Task,
  type Workspace as Data,
} from './workspace'

const Expenses = lazy(() => import('./Expenses'))

const links: [string, string, LucideIcon][] = [
  ['/', '工作台', LayoutDashboard],
  ['/tasks', '我的任务', SquareCheckBig],
  ['/expenses', '报销管理', ReceiptText],
  ['/activity', '团队动态', Activity],
  ['/inbox', '收件箱', Inbox],
  ['/members', '战队成员', Users],
]
const storeKey = 'dt46.preview.v1'
const empty: Data = { tasks: [], events: [], expenses: [] }
const taskFilters = [
  { value: '', label: '待完成', Icon: ClipboardList, color: 'color-0' },
  { value: 'today', label: '今日到期', Icon: CalendarClock, color: 'color-2' },
  { value: 'overdue', label: '已逾期', Icon: CircleAlert, color: 'late' },
  { value: 'done', label: '已完成', Icon: CircleCheckBig, color: 'color-1' },
] as const

function loadPreview() {
  try {
    const saved = localStorage.getItem(storeKey)
    if (saved) return JSON.parse(saved) as Data
  } catch {
    /* Use a fresh workspace if storage is unavailable. */
  }
  return previewData()
}

function greeting() {
  const hour = new Date().getHours()
  if (hour < 6 || hour >= 18) return '晚上好'
  if (hour < 12) return '早上好'
  return '下午好'
}

function Avatar({ user }: { user: Pick<Profile, 'name' | 'avatar_url'> }) {
  const [failed, setFailed] = useState(false)
  return user.avatar_url && !failed ? (
    <img className="avatar" alt="" src={user.avatar_url} onError={() => setFailed(true)} />
  ) : (
    <span className="avatar">{user.name.slice(0, 1)}</span>
  )
}

function EventAvatar({ event }: { event: Event }) {
  const url = event.avatar === undefined ? event.avatar_url : '/member-' + event.avatar + '.webp'
  return <Avatar key={url} user={{ name: event.name, avatar_url: url ?? '' }} />
}

function EventTime({ time, compact }: { time: number; compact: boolean }) {
  const date = new Date(time)
  const stamp = date.toLocaleString('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
  return (
    <time dateTime={date.toISOString()} title={date.toLocaleString('zh-CN')}>
      {compact ? elapsed(time) : stamp}
    </time>
  )
}

type Props = { user: Profile; preview: boolean; logout: () => void }
type Dialog = 'profile' | 'search' | 'create' | Task | Event | null

export function Workspace({ user, preview, logout }: Props) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [collapsed, setCollapsed] = useState(false)
  const [confirmEvent, setConfirmEvent] = useState<{ items: Event[]; action: 'remove' | 'purge' } | null>(null)
  const [checkedIds, setCheckedIds] = useState<string[]>([])
  const [clearRequest, setClearRequest] = useState<{ through: string; count: number } | null>(null)
  const [clearedCount, setClearedCount] = useState<number | null>(null)
  const [dialog, setDialog] = useState<Dialog>(null)
  const [missingTask, setMissingTask] = useState(false)
  const [query, setQuery] = useState('')
  const [localData, setData] = useState(() => (preview ? loadPreview() : empty))
  const { list, change, invalid } = useTasks(user.id, preview)
  const captain = !preview && user.role === 'captain'
  const { members, sync, finance } = useMembers(user)
  const [roleTarget, setRoleTarget] = useState<Profile>()
  const expensePage = !preview && pathname === '/expenses'
  const expenses = useExpenses(user, expensePage || dialog === 'search')
  const roster = members.data ?? []
  const inbox = pathname === '/inbox'
  const trash = pathname === '/activity' && params.get('view') === 'trash'
  const onRoster = pathname === '/members' && captain
  const board = !preview && pathname === '/tasks' && params.get('view') === 'board'
  const { feed, events: remoteEvents, unread, mark, details, manage, complete, clear, completedCount } =
    useInbox(user.id, preview, inbox, trash)
  const data = preview ? localData : {
    tasks: list.data ?? [], events: remoteEvents,
    expenses: expenses.isError ? [] : (expenses.data ?? []).map(item => ({
      id: item.id, title: item.title, amount: item.cents / 100, status: statuses[item.status],
    })),
  }
  const taskError = invalid
    ? '请检查任务名称、小组、优先级和截止日期。'
    : change.error && errorMessage(change.error)
  const [storageError, setStorageError] = useState(false)
  const [now, setNow] = useState(() => new Date())
  const active = links.find(([path]) => path === pathname) ?? links[0]
  const home = active[0] === '/'
  const { available, filters: groups } = taskGroups(user.groups, data.tasks)
  const tree = user.group_tree ?? []
  const directory = flattenGroups(tree)
  const extra = groups.filter(name => !tree.some(g => g.name === name))
  const taskRows = flattenGroups([...tree, ...extra.map(name => ({
    id: name, name, parent: preview && name === '视觉组' ? '算法组' : null,
  }))])
  const department = params.get('department') || ''
  const selected = department === 'none' || directory.some(g => g.id === department) ? department : ''
  const filteredRoster = filterRoster(roster, directory, selected)
  const requestedGroup = params.get('group') || ''
  const group = groups.includes(requestedGroup) ? requestedGroup : ''
  const filter = taskFilters.find((item) => item.value === params.get('status')) ?? taskFilters[0]
  const counts = overview(data)
  const unreadCount = preview ? counts.unread : unread
  const scope = taskGroupScope(taskRows, group)
  const tasks = filterTasks(data.tasks, filter.value, scope)
  let events = data.events
  if (preview) {
    if (inbox) events = data.events.filter(e => e.avatar !== 0 && !e.cleared)
    else if (trash) events = data.events.filter(e => e.trashed && !e.inboxOnly)
    else events = previewFeed(data.events)
  }
  const checked = trash ? events.filter(item => checkedIds.includes(item.id)) : []
  const allChecked = checked.length > 0 && checked.length === events.length
  const readyToClear = preview ? events.filter(item => item.completed).length : completedCount
  const role = preview ? '本地预览' : captain ? '队长' : user.role === 'finance' ? '财务' : '战队成员'
  const showProgress = home && !preview && data.tasks.length > 0
  const stats = {
    '': counts.todo,
    today: filterTasks(data.tasks, 'today', '').length,
    overdue: filterTasks(data.tasks, 'overdue', '').length,
    done: counts.done,
  }

  useEffect(() => {
    if (!preview) return
    try {
      localStorage.setItem(storeKey, JSON.stringify(localData))
    } catch {
      setStorageError(true)
    }
  }, [preview, localData])

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 60000)
    function keydown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setDialog((current) => current ?? 'search')
      }
    }
    window.addEventListener('keydown', keydown)
    return () => {
      clearInterval(timer)
      window.removeEventListener('keydown', keydown)
    }
  }, [])

  useEffect(() => {
    window.scrollTo(0, 0)
    setMissingTask(false)
    setCheckedIds([])
    setClearedCount(null)
    setClearRequest(null)
    setConfirmEvent(null)
  }, [pathname, trash])

  const linkedTask = pathname === '/tasks' && params.get('task')
  useEffect(() => {
    if (linkedTask || !requestedGroup || group || (!preview && !list.isSuccess)) return
    const next = new URLSearchParams(params)
    next.delete('group')
    setParams(next, { replace: true })
  }, [group, requestedGroup, linkedTask, list.isSuccess, preview, params, setParams])

  useEffect(() => {
    if (!linkedTask || !list.isSuccess || list.isFetching) return
    const task = list.data.find((item) => taskKey(item) === linkedTask)
    if (task) setDialog(task)
    setMissingTask(!task)
    navigate('/tasks', { replace: true })
  }, [linkedTask, list.data, list.isSuccess, list.isFetching, navigate])

  function close() {
    change.reset()
    details.reset()
    setDialog(null)
    setQuery('')
  }
  function save(task: Task, remove = false) {
    function onSuccess() {
      if (dialog === 'create' && board && group && !scope.has(task.group)) setFilter('group', '')
      if (dialog === 'create' && !board && (!home || filter.value || group)) navigate('/tasks')
      if (dialog) close()
    }
    if (preview) {
      setData((current) => changeTask(current, task, user.name, remove))
      onSuccess()
    } else {
      change.mutate({ task, remove }, { onSuccess })
    }
  }
  function read(id?: string) {
    if (!preview) {
      if (id) mark.mutate({ id })
      else if (events.length) mark.mutate({ through: events[0].id })
      return
    }
    setData((current) => ({
      ...current,
      events: current.events.map((item) => (!id || item.id === id ? { ...item, unread: false } : item)),
    }))
  }
  function openEvent(event: Event) {
    if (event.unread) read(event.id)
    if (event.expense_id) {
      close()
      navigate('/expenses?expense=' + event.expense_id)
      return
    }
    details.reset()
    setDialog(event)
    if (inbox && event.linked) details.mutate(event.id, { onSuccess: (task) => setDialog(task) })
  }
  function confirmRemoval(event: Event) {
    manage.reset()
    setConfirmEvent({ items: [event], action: trash ? 'purge' : 'remove' })
  }
  function changeEvents(items: Event[], action: ActivityAction) {
    const ids = items.map(item => item.id)
    function onSuccess() {
      setConfirmEvent(null)
      setCheckedIds([])
      if (action === 'remove') close()
    }
    if (preview) {
      setData(current => ({
        ...current,
        events: current.events.flatMap(item => {
          if (!ids.includes(item.id)) return [item]
          if (action === 'purge') return item.avatar === 0 ? [] : [{ ...item, inboxOnly: true }]
          return [{ ...item, trashed: action === 'remove' }]
        }),
      }))
      onSuccess()
      return
    }
    manage.mutate({ ids, action }, { onSuccess })
  }
  function toggleCompleted(event: Event) {
    setClearedCount(null)
    const completed = !event.completed
    if (!preview) {
      complete.mutate({ id: event.id, completed })
      return
    }
    setData(current => ({
      ...current,
      events: current.events.map(item => item.id === event.id ? { ...item, completed, unread: false } : item),
    }))
  }
  function clearCompleted() {
    if (!clearRequest) return
    function onSuccess(count: number) {
      setClearedCount(count)
      setClearRequest(null)
    }
    if (!preview) {
      clear.mutate(clearRequest.through, { onSuccess })
      return
    }
    setData(current => ({
      ...current,
      events: current.events.map(item => item.completed ? { ...item, cleared: true, unread: false } : item),
    }))
    onSuccess(clearRequest.count)
  }
  function setFilter(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next)
  }
  const term = query.trim().toLowerCase()
  const results = [
    ...data.tasks.map((task) => ({ label: '任务', title: task.title, action: () => setDialog(task) })),
    ...(trash ? [] : events).map((event) => ({
      label: '动态',
      title: event.name + ' · ' + event.title,
      action: () => openEvent(event),
    })),
    ...data.expenses.map((item) => ({
      label: '报销',
      title: item.title,
      action: () => {
        close()
        navigate(item.id ? '/expenses?expense=' + item.id : '/expenses')
      },
    })),
  ].filter((item) => item.title.toLowerCase().includes(term))

  return (
    <div className={'shell' + (collapsed ? ' compact' : '')}>
      <aside>
        <Link to="/" className="brand" aria-label="DT46 Space">
          <img className="team-logo" width="40" height="40" src="/DT46-vision.svg" alt="" />
          <span>DT46 Space</span>
        </Link>
        <nav aria-label="主要导航">
          {links.filter(([path]) => captain || path !== '/members').map(([path, name, Icon]) => (
            <Link
              key={path}
              to={path}
              title={name}
              aria-current={active[0] === path && !group ? 'page' : undefined}
            >
              <Icon size={19} />
              <span>{name}</span>
              {path === '/inbox' && unreadCount > 0 && <b>{unreadCount}</b>}
            </Link>
          ))}
        </nav>
        <GroupMenu rows={onRoster ? directory : taskRows} groups={groups} roster={onRoster} board={board}
          selected={onRoster ? selected : group} />
        <button className="profile" onClick={() => setDialog('profile')} aria-label="个人信息">
          <Avatar user={user} />
          <span>
            <strong>{user.name}</strong>
            <small>{role}</small>
          </span>
          <ChevronsUpDown size={16} />
        </button>
      </aside>
      <div className="content">
        <header>
          <button className="sidebar-toggle" aria-label="切换侧边栏" onClick={() => setCollapsed(!collapsed)}>
            <PanelLeft size={19} />
          </button>
          <button className="mobile-user" onClick={() => setDialog('profile')} aria-label="个人信息">
            <Avatar user={user} />
          </button>
          <h1>{group || active[1]}</h1>
          <button className="search" aria-label="搜索" onClick={() => setDialog('search')}>
            <Search size={17} />
            <span>搜索任务、动态…</span>
            <kbd>{navigator.platform.includes('Mac') ? '⌘ K' : 'Ctrl K'}</kbd>
          </button>
          <ThemePicker />
          <button className="bell icon-action" aria-label="查看收件箱" title={unreadCount + ' 条未读'} onClick={() => navigate('/inbox')}>
            <Bell size={20} />
            {unreadCount > 0 && <i />}
          </button>
          <Button className="new-task" aria-label={expensePage ? '申请报销' : '新建任务'} disabled={change.isPending}
            onClick={() => expensePage ? setFilter('expense', 'new') : setDialog('create')}>
            <Plus size={18} />
            <span>{expensePage ? '申请报销' : '新建任务'}</span>
          </Button>
        </header>
        <main className="workspace">
          {storageError && <p role="alert">浏览器无法保存预览数据，刷新后更改可能丢失。</p>}
          {mark.isError && <p role="alert">标记已读失败，{errorMessage(mark.error)}</p>}
          {pathname === '/members' && (
            <section className="panel listing">
              {!captain ? (
                <Empty text="仅队长可管理战队成员" />
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-3 py-5">
                    <h2 className="text-lg font-semibold">成员名单
                      <span className="ml-2 text-sm font-normal text-slate-500" role="status">
                        {selected ? filteredRoster.length + ' / ' : ''}{roster.length} 人
                      </span>
                    </h2>
                    <Button disabled={sync.isPending || members.isLoading} onClick={() => sync.mutate()}>
                      <RefreshCw size={16} className={sync.isPending ? 'animate-spin' : ''} />
                      {sync.isPending ? '正在同步…' : '同步飞书成员'}
                    </Button>
                  </div>
                  <div className="roster-filter">
                    <select aria-label="按小组筛选成员" value={selected} onChange={e => setFilter('department', e.target.value)}>
                      <option value="">全部小组</option>
                      {directory.map(row => <option key={row.id} value={row.id}>{row.path}</option>)}
                      <option value="none">未分配部门</option>
                    </select>
                    {directory.some(g => g.id === selected && g.hasChildren) && <span>包含下级小组</span>}
                  </div>
                  {(sync.error || members.error) && (
                    <p role="alert" className="mb-3 text-sm text-red-700">{errorMessage(sync.error || members.error)}</p>
                  )}
                  {sync.isSuccess && <p role="status" className="mb-3 text-sm text-emerald-700">已同步 {roster.length} 名成员</p>}
                  {members.isLoading && <Empty text="正在加载成员…" />}
                  {members.isSuccess && !roster.length && <Empty text="点击「同步飞书成员」导入应用可见的战队成员。" />}
                  {roster.length > 0 && !filteredRoster.length && <Empty text="该分组暂无成员" />}
                  {filteredRoster.map((member) => (
                    <div key={member.id} className="flex items-center gap-3 border-t border-slate-100 py-4">
                      <Avatar user={member} />
                      <div className="min-w-0 break-words">
                        <span className="font-medium">{member.name}{member.id === user.id && '（我）'}</span>
                        <span className="ml-2 text-xs text-slate-500">#{member.id}</span>
                        <p className="mt-1 text-sm text-slate-500">{member.departments?.join(' · ') || '未分配部门'}</p>
                      </div>
                      <span className={'ml-auto shrink-0 tag ' + (member.role === 'captain' ? 'color-0' : 'color-1')}>
                        {member.role === 'captain' ? '队长' : member.role === 'finance' ? '财务' : '队员'}
                      </span>
                      {['member', 'finance'].includes(member.role) && (
                        <Button variant="outline" className="h-8 px-2" disabled={finance.isPending || sync.isPending}
                          onClick={() => { finance.reset(); setRoleTarget(member) }}>
                          {member.role === 'finance' ? '撤销财务' : '设为财务'}
                        </Button>
                      )}
                    </div>
                  ))}
                </>
              )}
            </section>
          )}
          {home && (
            <section className="panel overview" aria-label="工作概览">
              <div className="banner scenery">
                <div className="ridgeline" aria-hidden="true" />
                <p>
                  <CalendarDays size={15} />
                  {now.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' })}
                  <span>{now.toLocaleDateString('zh-CN', { weekday: 'long' })}</span>
                </p>
                <h2>{greeting()}，{user.name}</h2>
              </div>
              <div className="stats">
                {taskFilters.map(({ value, label, Icon, color }) => (
                  <Link className={'stat ' + color} key={value} to={value ? '/tasks?status=' + value : '/tasks'}>
                    <span className="stat-icon">
                      <Icon size={21} />
                    </span>
                    <div>
                      <span>{label}</span>
                      <strong>{preview || list.data ? stats[value] : '—'}</strong>
                    </div>
                    <ChevronRight size={16} className="stat-arrow" />
                  </Link>
                ))}
              </div>
            </section>
          )}
          <div className={home ? 'columns' : ''}>
            {board && (
              <TaskBoard userId={user.id} refresh={async () => (await list.refetch()).data} groups={taskRows} group={group}
                select={(value) => setFilter('group', value)} showList={() => setFilter('view', '')} open={setDialog} />
            )}
            {(home || (pathname === '/tasks' && !board)) && (
              <section className="panel listing task-list">
                <div className="section-head">
                  <h2>我的任务</h2>
                  {!home && !preview && (
                    <button className="view-switch" onClick={() => setFilter('view', 'board')}>
                      <Kanban size={16} />小组看板
                    </button>
                  )}
                  {home ? (
                    <Link to="/tasks">
                      查看全部 <ChevronRight size={15} />
                    </Link>
                  ) : (
                    <select
                      aria-label="筛选小组"
                      value={group}
                      onChange={(e) => setFilter('group', e.target.value)}
                    >
                      <option value="">全部小组</option>
                      {taskRows.map(row => (
                        <option key={row.id} value={row.name}>{row.path}</option>
                      ))}
                    </select>
                  )}
                </div>
                <div className="tabs">
                  {taskFilters.map(({ value, label }) => (
                    <button
                      key={value}
                      aria-pressed={filter.value === value}
                      onClick={() => setFilter('status', value)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {missingTask && <p role="alert" className="my-4 text-sm">该任务已撤回、已删除或当前账号无权查看。</p>}
                {list.isError && (
                  <p role="alert" className="my-4 text-sm text-red-700">
                    {errorMessage(list.error)}
                    <button className="ml-3 text-brand" onClick={() => list.refetch()}>重试</button>
                  </p>
                )}
                {!dialog && taskError && <p role="alert" className="my-4 text-sm text-red-700">{taskError}</p>}
                {tasks.slice(0, home ? 5 : undefined).map((task) => (
                  <div className="task" key={taskKey(task)}>
                    {task.sender_id || task.assignee_id ? (
                      <button className={'stage-label stage-' + taskStage(task)} onClick={() => setDialog(task)}>
                        {stages[taskStage(task)]}
                      </button>
                    ) : <input
                      aria-label={(task.done ? '重新打开任务 ' : '标记完成 ') + task.title}
                      type="checkbox"
                      disabled={change.isPending}
                      checked={task.done}
                      onChange={() => save({ ...task, done: !task.done })}
                    />}
                    <button className="task-main" disabled={change.isPending} onClick={() => setDialog(task)}>
                      <span>
                        <span className={task.done ? 'line-through text-slate-400' : ''}>{task.title}</span>
                        {task.assigned_by && <small className="block truncate text-slate-500">来自 {task.assigned_by}</small>}
                        {task.assignee_name && <small className="block truncate text-slate-500">负责人 {task.assignee_name}</small>}
                      </span>
                      <span className={'tag color-' + (groups.indexOf(task.group) % 6)}>{task.group}</span>
                      <Flag
                        aria-label={task.priority + '优先级'}
                        size={15}
                        className={'flag priority-' + task.priority}
                      />
                      <time dateTime={task.due} title={task.due} className={!task.done && task.due < day() ? 'urgent' : ''}>
                        <CalendarDays size={14} />
                        {!task.done && task.due < day() && '逾期 · '}
                        {dueLabel(task.due)}
                      </time>
                    </button>
                  </div>
                ))}
                {!tasks.length && !list.isError && (
                  !list.isLoading && !data.tasks.length && !filter.value && !group ? (
                    <div className="first-task">
                      <ClipboardList size={30} />
                      <p>还没有任务</p>
                      <Button variant="outline" onClick={() => setDialog('create')}>
                        <Plus size={16} /> 创建第一个任务
                      </Button>
                    </div>
                  ) : (
                    <Empty text={list.isLoading ? '正在加载任务…' : '暂无' + filter.label + '任务'} />
                  )
                )}
              </section>
            )}
            {(home || inbox || pathname === '/activity') && (
              <div className="feed-column">
                <section className="panel listing feed">
                  <div className="section-head">
                    <h2>
                      {inbox ? '收件箱' : trash ? '动态回收站' : '团队动态'}
                      {inbox && unreadCount > 0 && <span className="feed-count">{unreadCount} 条未读</span>}
                    </h2>
                    {home && (
                      <Link to="/activity">
                        查看全部 <ChevronRight size={15} />
                      </Link>
                    )}
                    {pathname === '/activity' && (trash ? (
                      <Link to="/activity"><Undo2 size={15} />返回团队动态</Link>
                    ) : (
                      <Link to="/activity?view=trash"><Trash2 size={15} />回收站</Link>
                    ))}
                    {inbox && events.length > 0 && (
                      <div className="inbox-actions">
                        {unreadCount > 0 && (
                          <button disabled={mark.isPending} onClick={() => read()}>
                            <Check size={15} />全部已读
                          </button>
                        )}
                        <button disabled={!readyToClear || complete.isPending || clear.isPending} onClick={() => {
                          clear.reset()
                          setClearRequest({ through: events[0].id, count: readyToClear })
                        }}>
                          <Trash2 size={15} />清除已完成{readyToClear > 0 && ' (' + readyToClear + ')'}
                        </button>
                      </div>
                    )}
                  </div>
                  {inbox && complete.isError && <p role="alert">{errorMessage(complete.error)}</p>}
                  {inbox && clearedCount !== null && (
                    <p role="status" className="mb-2 text-sm text-slate-500">已清除 {clearedCount} 条已完成消息</p>
                  )}
                  {trash && events.length > 0 && (
                    <div className="trash-toolbar">
                      <label>
                        <input type="checkbox" checked={allChecked} disabled={manage.isPending}
                          ref={node => { if (node) node.indeterminate = checked.length > 0 && !allChecked }}
                          onChange={() => setCheckedIds(allChecked ? [] : events.map(item => item.id))} />
                        {feed.hasNextPage ? '全选已加载' : '全选'}
                      </label>
                      {checked.length > 0 && (
                        <>
                          <span role="status">已选 {checked.length} 条</span>
                          <div className="ml-auto flex">
                            <button className="event-restore" disabled={manage.isPending}
                              onClick={() => changeEvents(checked, 'restore')}><Undo2 size={15} />批量恢复</button>
                            <button className="event-remove" disabled={manage.isPending} onClick={() => {
                              manage.reset()
                              setConfirmEvent({ items: checked, action: 'purge' })
                            }}><Trash2 size={15} />彻底删除</button>
                          </div>
                        </>
                      )}
                    </div>
                  )}
                  {manage.isError && !confirmEvent && <p role="alert">{errorMessage(manage.error)}</p>}
                  {events.slice(0, home ? 5 : undefined).map(event => (
                    <div className="event-row" key={event.thread_id ?? event.id}
                      data-selected={trash && checkedIds.includes(event.id)}>
                      {trash && (
                        <input type="checkbox" aria-label={'选择 ' + event.name + ' ' + event.action + ' ' + event.title}
                          checked={checkedIds.includes(event.id)} disabled={manage.isPending}
                          onChange={e => setCheckedIds(e.target.checked
                            ? [...checkedIds, event.id] : checkedIds.filter(id => id !== event.id))} />
                      )}
                      <button className="event" disabled={trash} onClick={() => openEvent(event)}>
                        <EventAvatar event={event} />
                        <div>
                          <p><strong>{event.name}</strong> {event.action}</p>
                          <span title={event.title}>{event.title}</span>
                        </div>
                        <span className="event-meta">
                          <EventTime time={event.time} compact={home} />
                          {!inbox && !trash && <span><History size={13} />{event.count ?? 1} 条记录</span>}
                        </span>
                        {inbox && event.unread && <i aria-label="未读" />}
                      </button>
                      {inbox && (event.task_done ? (
                        <span className="inbox-done"><CircleCheckBig size={15} />已完成</span>
                      ) : (
                        <button className="inbox-complete" disabled={complete.isPending || clear.isPending}
                          onClick={() => toggleCompleted(event)}>
                          {event.completed ? <><Undo2 size={15} />撤销完成</> : <><Check size={15} />完成</>}
                        </button>
                      ))}
                      {trash && !checked.length && (
                        <button className="event-restore" disabled={manage.isPending} onClick={() => changeEvents([event], 'restore')}>
                          <Undo2 size={15} />恢复
                        </button>
                      )}
                      {!inbox && !checked.length && (preview || event.can_delete) && (
                        <button className="event-remove" disabled={manage.isPending}
                          aria-label={(trash ? '彻底删除 ' : '删除动态 ') + event.title}
                          title={trash ? '彻底删除' : '将最新一条记录移入回收站'}
                          onClick={() => confirmRemoval(event)}>
                          <Trash2 size={16} />{trash && '彻底删除'}
                        </button>
                      )}
                    </div>
                  ))}
                  {feed.isError && (
                    <div role="alert" className="flex items-center justify-between gap-2 py-4 text-sm">
                      {errorMessage(feed.error)}
                      <Button variant="outline" onClick={() => feed.refetch()}>重试</Button>
                    </div>
                  )}
                  {!events.length && !feed.isError && (
                    <Empty text={feed.isLoading ? '正在加载…' : inbox ? '暂无消息' : trash ? '回收站为空' : '暂无动态'} />
                  )}
                  {!home && feed.hasNextPage && (
                    <Button variant="ghost" className="w-full" disabled={feed.isFetching} onClick={() => feed.fetchNextPage()}>
                      {feed.isFetchingNextPage ? '加载中…' : '加载更多'}
                    </Button>
                  )}
                </section>
                {showProgress && <GroupProgress tasks={data.tasks} groups={groups} />}
              </div>
            )}
            {expensePage && (
              <Suspense fallback={<p role="status">正在加载报销管理…</p>}>
                <Expenses user={user} groups={available} list={expenses} />
              </Suspense>
            )}
            {preview && pathname === '/expenses' && (
              <section className="panel listing">
                <div className="section-head">
                  <h2>报销记录</h2>
                  <select
                    aria-label="审核状态"
                    value={params.get('status') || ''}
                    onChange={(e) => setFilter('status', e.target.value)}
                  >
                    <option value="">全部状态</option>
                    <option value="pending">待审核</option>
                    <option value="approved">已通过</option>
                  </select>
                </div>
                {data.expenses
                  .filter(
                    (item) =>
                      !params.get('status') ||
                      item.status === (params.get('status') === 'pending' ? '待审核' : '已通过'),
                  )
                  .map((item) => (
                    <div className="expense" key={item.title}>
                      <span className="flex-1">{item.title}</span>
                      <strong>¥{item.amount.toFixed(2)}</strong>
                      <span className={'tag ' + (item.status === '待审核' ? 'color-2' : 'color-1')}>
                        {item.status}
                      </span>
                    </div>
                  ))}
                {!data.expenses.length && <Empty text="暂无报销记录" />}
              </section>
            )}
          </div>
        </main>
      </div>
      {roleTarget && (
        <Modal title={roleTarget.role === 'finance' ? '撤销财务权限' : '授予财务权限'}
          close={() => { if (!finance.isPending) setRoleTarget(undefined) }}>
          <p className="break-all">{roleTarget.name}（#{roleTarget.id}）{roleTarget.role === 'finance'
            ? '将恢复为普通队员，仅可查看自己的报销。'
            : '将能查看全队报销记录和凭证、审核他人的单据、登记打款并导出明细。'}</p>
          {finance.isError && <p role="alert">{errorMessage(finance.error)}</p>}
          <div className="mt-5 flex justify-end gap-2">
            <Button variant="ghost" disabled={finance.isPending} onClick={() => setRoleTarget(undefined)}>取消</Button>
            <Button disabled={finance.isPending} onClick={() => finance.mutate(roleTarget, {
              onSuccess: () => setRoleTarget(undefined),
            })}>{roleTarget.role === 'finance' ? '确认撤销' : '确认授权'}</Button>
          </div>
        </Modal>
      )}
      {clearRequest && (
        <Modal title="清除已完成消息？" close={() => { if (!clear.isPending) setClearRequest(null) }}>
          <p>将从你的收件箱清除 {clearRequest.count} 条消息，包括手动标为完成的消息和已完成任务的消息。</p>
          <p className="mt-2 text-sm text-slate-500">清除后无法恢复。任务和团队动态将保留。</p>
          {clear.isError && <p role="alert">{errorMessage(clear.error)}</p>}
          <div className="mt-6 flex justify-end gap-3">
            <Button variant="outline" disabled={clear.isPending} onClick={() => setClearRequest(null)}>取消</Button>
            <Button disabled={clear.isPending} onClick={clearCompleted}>确认清除</Button>
          </div>
        </Modal>
      )}
      {confirmEvent && (
        <Modal title={confirmEvent.action === 'purge' ? '彻底删除 ' + confirmEvent.items.length + ' 条动态？' : '将这条动态移入回收站？'}
          close={() => { if (!manage.isPending) setConfirmEvent(null) }}>
          <ul className="mb-4 max-h-[36dvh] space-y-2 overflow-auto break-all rounded-lg bg-slate-50 p-4">
            {confirmEvent.items.map(item => <li key={item.id}>{item.name} {item.action} · {item.title}</li>)}
          </ul>
          <p className="text-sm text-slate-500">
            {confirmEvent.action === 'purge' ? '彻底删除后无法恢复。' : '仅移除这一次操作，其他记录仍可查看。可在回收站恢复。'}
            关联任务和已送达的收件箱消息将保留。
          </p>
          {manage.isError && <p role="alert" className="mt-3 text-red-700">{errorMessage(manage.error)}</p>}
          <div className="mt-6 flex justify-end gap-3">
            <Button variant="outline" disabled={manage.isPending} onClick={() => setConfirmEvent(null)}>取消</Button>
            <Button className="bg-red-600 hover:bg-red-700" disabled={manage.isPending}
              onClick={() => changeEvents(confirmEvent.items, confirmEvent.action)}>
              {confirmEvent.action === 'purge' ? '确认彻底删除' : '移入回收站'}
            </Button>
          </div>
        </Modal>
      )}
      {dialog === 'profile' && (
        <Modal title="个人信息" close={close}>
          <div className="mb-6 flex items-center gap-4">
            <Avatar user={user} />
            <div>
              <strong>{user.name}</strong>
              <p className="text-sm text-slate-500">{role}</p>
              {!preview && <p className="mt-1 text-sm text-slate-500">{user.departments?.join(' · ') || '未分配部门'}</p>}
            </div>
          </div>
          {preview && <p className="mb-5 text-sm text-slate-500">示例数据仅保存在当前浏览器中。</p>}
          <Button variant="outline" className="w-full" onClick={logout}>
            <LogOut size={16} />
            {preview ? '退出预览，前往飞书登录' : '退出登录'}
          </Button>
        </Modal>
      )}
      {dialog === 'search' && (
        <Modal title="搜索工作台" close={close}>
          <input
            autoFocus
            type="search"
            placeholder="搜索任务、动态、报销"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <div className="mt-3 max-h-[48vh] overflow-auto">
            {results.map((item, index) => (
              <button className="result" key={index} onClick={item.action}>
                <small>{item.label}</small>
                {item.title}
              </button>
            ))}
            {!results.length && <Empty text="没有匹配的内容" />}
          </div>
        </Modal>
      )}
      {(dialog === 'create' || (dialog && typeof dialog === 'object' && 'done' in dialog)) && (
        <TaskEditor
          userId={user.id}
          task={dialog === 'create' ? undefined : dialog}
          members={captain ? roster.filter((member) => member.id !== user.id) : undefined}
          groups={available}
          group={available.includes(group) ? group : user.departments?.[0] || available[0]}
          busy={change.isPending}
          error={taskError ?? undefined}
          save={save}
          close={close}
        />
      )}
      {dialog && typeof dialog === 'object' && 'action' in dialog && !inbox && !confirmEvent && (
        <ActivityTimeline userId={user.id} event={dialog} preview={preview} localEvents={localData.events}
          close={close} remove={confirmRemoval} busy={details.isPending} error={details.error}
          openTask={id => details.mutate(id, { onSuccess: task => setDialog(task) })} />
      )}
      {dialog && typeof dialog === 'object' && 'action' in dialog && inbox && (
        <Modal title="动态详情" close={close}>
          <div className="flex items-center gap-3">
            <EventAvatar event={dialog} />
            <p>
              {dialog.name} {dialog.action}
              <br />
              <small className="text-slate-500">{new Date(dialog.time).toLocaleString('zh-CN')}</small>
            </p>
          </div>
          <p className="my-5 break-all rounded-lg bg-slate-50 p-4">{dialog.title}</p>
          {details.isPending && <p role="status">正在打开任务…</p>}
          {details.isError && <p role="alert">{errorMessage(details.error)}</p>}
          {!preview && !dialog.linked && (
            <p className="text-sm text-slate-500">
              {dialog.action === '删除了任务' ? '任务已删除' : dialog.action === '撤回了任务' ? '任务已撤回' : '当前无法查看该任务的详情。'}
            </p>
          )}
        </Modal>
      )}
    </div>
  )
}

function ActivityTimeline({ userId, event, preview, localEvents, close, remove, openTask, busy, error }: {
  userId: number; event: Event; preview: boolean; localEvents: Event[]
  close: () => void; remove: (event: Event) => void; openTask: (id: string) => void; busy: boolean; error: unknown
}) {
  const history = useActivityPages(userId, preview, '/activity/' + event.id + '/history')
  const rows = preview
    ? localEvents.filter(item => !item.trashed && !item.inboxOnly && (item.thread_id ?? item.id) === (event.thread_id ?? event.id))
    : history.data?.pages.flatMap(page => page.items) ?? []
  const latest = rows[0]
  return (
    <Modal title="任务动态" close={close}>
      {history.isLoading && <p role="status">正在加载记录…</p>}
      {history.isError ? (
        <p role="alert">{errorMessage(history.error)}</p>
      ) : latest && (
        <>
          <div className="timeline-head">
            <h3>{latest.title}</h3>
            {latest.linked && <Button variant="outline" disabled={busy} onClick={() => openTask(latest.id)}>
              {busy ? '打开中…' : '打开任务'}<ChevronRight size={14} />
            </Button>}
          </div>
          {!!error && <p role="alert">{errorMessage(error)}</p>}
          <ol className="timeline" aria-label="任务操作记录">
            {rows.map(item => (
              <li key={item.id}>
                <EventAvatar event={item} />
                <div className="min-w-0 flex-1">
                  <p><strong>{item.name}</strong> {item.action}</p>
                  <EventTime time={item.time} compact={false} />
                  {item.text && <p className="timeline-note">{item.text}</p>}
                  {!item.text && item.title !== latest.title && <p className="mt-1">{item.title}</p>}
                  {item.filename && <p className="mt-1 flex items-center gap-1"><Paperclip size={13} />{item.filename}</p>}
                </div>
                {(item.can_delete || preview) && (
                  <button className="event-remove" aria-label={'删除记录 ' + item.action}
                    title="移入回收站" onClick={() => remove(item)}><Trash2 size={15} /></button>
                )}
              </li>
            ))}
          </ol>
          {history.hasNextPage && (
            <Button variant="ghost" className="w-full" disabled={history.isFetching} onClick={() => history.fetchNextPage()}>
              {history.isFetchingNextPage ? '加载中…' : '查看更早记录'}
            </Button>
          )}
        </>
      )}
    </Modal>
  )
}

function GroupMenu({ rows, groups, roster, board, selected }: {
  rows: GroupRow[]; groups: string[]; roster: boolean; board: boolean; selected: string
}) {
  const [folded, setFolded] = useState<string[]>([])
  const prefix = roster ? '/members?department=' : board ? '/tasks?view=board&group=' : '/tasks?group='
  return (
    <div className="groups">
      <h2>{roster ? '按小组查看成员' : '按小组查看'}</h2>
      {rows.map(row => {
        if (row.ancestors.some(id => folded.includes(id))) return null
        const closed = folded.includes(row.id)
        const value = roster ? row.id : row.name
        return (
          <div className="group-row" key={row.id} style={{ paddingLeft: Math.min(row.depth, 4) * 16 }}>
            <Link to={prefix + encodeURIComponent(value)} aria-current={selected === value ? 'page' : undefined}>
              <i className={'color-' + (groups.indexOf(row.name) % 6)} />
              <span className="truncate" title={row.path}>{row.name}</span>
            </Link>
            {row.hasChildren && (
              <button aria-expanded={!closed} aria-label={(closed ? '展开' : '折叠') + row.name}
                onClick={() => setFolded(closed ? folded.filter(id => id !== row.id) : [...folded, row.id])}>
                {closed ? <ChevronRight size={16} /> : <ChevronDown size={16} />}
              </button>
            )}
          </div>
        )
      })}
    </div>
  )
}

function Empty({ text }: { text: string }) {
  return (
    <p className="grid justify-items-center gap-3 py-14 text-sm text-slate-500">
      <CircleDashed size={26} />
      {text}
    </p>
  )
}

function GroupProgress({ tasks, groups }: { tasks: Task[]; groups: string[] }) {
  return (
    <section className="panel listing progress-list">
      <div className="section-head">
        <h2>我的小组进度</h2>
        <span>已完成 / 总数</span>
      </div>
      {groups.map((group, i) => {
        const items = tasks.filter((task) => task.group === group)
        if (!items.length) return null
        const done = items.filter((task) => task.done).length
        const url = '/tasks?group=' + encodeURIComponent(group) + (done === items.length ? '&status=done' : '')
        return (
          <Link key={group} className={'group-progress color-' + (i % 6)} to={url}>
            <span>{group}</span>
            <progress value={done} max={items.length} aria-label={group + '完成进度'} />
            <span>{done} / {items.length}</span>
          </Link>
        )
      })}
    </section>
  )
}
