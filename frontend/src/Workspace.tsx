import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import * as Drawer from '@radix-ui/react-dialog'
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
  FolderOpen,
  History,
  Inbox,
  Kanban,
  LayoutDashboard,
  LogOut,
  Menu,
  PanelLeftClose,
  Paperclip,
  Plus,
  ReceiptText,
  Bot,
  Search,
  SquareCheckBig,
  Trash2,
  Undo2,
  Users,
  X,
  type LucideIcon,
} from 'lucide-react'
import { errorMessage, type Profile } from './auth'
import { TaskBoard } from './TaskBoard'
import type { BoardIntent } from './TaskDetail'
import { initialDailyLimit, useEntryPreload, useMembers, useTasks, useTaskPages, useTaskSearchTerm, type GroupTotal } from './tasks'
import { followFilters, TodayPanel } from './Today'
import { TaskRow } from './TaskRow'
import { statuses, useExpenses } from './expenses'
import { useActivityPages, useInbox, type ActivityAction } from './inbox'
import { flattenGroups, taskGroupScope } from './groups'
import { ScopeMenu } from './ScopeMenu'
import { ThemePicker } from './ThemePicker'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import {
  changeTask,
  elapsed,
  eventTime,
  filterTasks,
  taskGroups,
  taskSummary,
  overview,
  previewData,
  previewFeed,
  taskKey,
  workflowActions,
  type Activity as Event,
  type Task,
  type Workspace as Data,
} from './workspace'

const Members = lazy(() => import('./Members'))
const TaskArchive = lazy(() => import('./TaskArchive').then(module => ({ default: module.TaskArchive })))
const loadEditor = () => import('./TaskEditor')
const LazyTaskEditor = lazy(() => loadEditor().then(module => ({ default: module.TaskEditor })))
const TaskDetail = lazy(() => import('./TaskDetail').then(module => ({ default: module.TaskDetail })))
const Research = lazy(() => import('./Research'))
const Reports = lazy(() => import('./Reports'))
const Portfolio = lazy(() => import('./Portfolio'))
const Expenses = lazy(() => import('./Expenses'))
const FileLibrary = lazy(() => import('./FileLibrary'))

const links: [string, string, LucideIcon][] = [
  ['/', '工作台', LayoutDashboard],
  ['/tasks', '我的任务', SquareCheckBig],
  ['/board', '任务看板', Kanban],
  ['/research', '研发中心', Bot],
  ['/files', '文件管理', FolderOpen],
  ['/expenses', '报销管理', ReceiptText],
  ['/activity', '团队动态', Activity],
  ['/inbox', '收件箱', Inbox],
  ['/members', '战队成员', Users],
]
const mobileLinks = links.filter(([path]) => ['/', '/tasks', '/board', '/research'].includes(path))
const storeKey = 'dt46.preview.v1'
const taskScopes = [
  ['related', '与我相关'], ['responsible', '我负责的'], ['executing', '我执行的'],
  ['initiated', '我发起的'], ['review', '待我验收'], ['team', '全队任务'],
] as const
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
  return (
    <time dateTime={date.toISOString()} title={date.toLocaleString('zh-CN')}>
      {compact ? elapsed(time) : eventTime.format(date)}
    </time>
  )
}

type Props = { user: Profile; preview: boolean; logout: () => void }
const mobileScreen = window.matchMedia('(max-width: 760px)')

type Dialog = 'navigation' | 'scope' | 'profile' | 'search' | 'create' | Task | Event | null

export function Workspace({ user, preview, logout }: Props) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [mobile, setMobile] = useState(mobileScreen.matches)
  const swipeStart = useRef<React.Touch | null>(null)
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem('dt46.sidebar') === 'closed'
    } catch {
      return false
    }
  })
  const sidebarLabel = collapsed ? '展开侧边栏' : '收起侧边栏'
  const [confirmEvent, setConfirmEvent] = useState<{ items: Event[]; action: Exclude<ActivityAction, 'restore'> } | null>(null)
  const [checkedIds, setCheckedIds] = useState<string[]>([])
  const [clearRequest, setClearRequest] = useState<{ through: string; count: number } | null>(null)
  const [clearedCount, setClearedCount] = useState<number | null>(null)
  const [dialog, setDialog] = useState<Dialog>(null)
  const [loadedEditor, setLoadedEditor] = useState<typeof import('./TaskEditor')>()
  const TaskEditor = loadedEditor?.TaskEditor ?? LazyTaskEditor
  const [locatedEntry, setLocatedEntry] = useState<string>()
  const [submission, setSubmission] = useState<{ task: Task; intent: BoardIntent }>()
  const [notice, setNotice] = useState<string>()
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(undefined), 4000)
    return () => window.clearTimeout(timer)
  }, [notice])
  function submit(task: Task, intent: BoardIntent = 'submit') {
    setSubmission({ task, intent })
  }
  const [missingTask, setMissingTask] = useState(false)
  const [localData, setData] = useState(() => (preview ? loadPreview() : empty))
  const [dailyLimit, setDailyLimit] = useState(initialDailyLimit)
  const legacyBoard = pathname === '/tasks' && params.get('view') === 'board'
  const board = !preview && (pathname === '/board' || legacyBoard)
  const archive = board && params.get('archive') === '1'
  const active = links.find(([path]) => path === (board ? '/board' : pathname)) ?? links[0]
  const home = active[0] === '/'
  const research = !preview && pathname === '/research'
  const filePage = !preview && pathname === '/files'
  const researchView = params.get('view')
  const { today, pin, change, invalid, detail } = useTasks(user.id, home && !preview, dailyLimit)
  const captain = !preview && user.role === 'captain'
  const onRoster = pathname === '/members' && !preview
  const editing = dialog === 'create' || (typeof dialog === 'object' && dialog !== null && 'done' in dialog)
  const selectedTask = editing && dialog !== 'create' && dialog.version ? dialog : undefined
  const pending = detail.isPending ? detail.variables : undefined
  useEntryPreload(user.id, selectedTask, pending)
  const { members, sync } = useMembers(user, onRoster || research || editing || !!submission || detail.isPending)
  const legacyRequest = pathname === '/tasks' ? params.get('request') : null
  const projectCreation = pathname === '/tasks' && params.get('create') === '1'
  const requestedScope = board ? params.get('scope') ?? (legacyBoard ? 'related' : 'team')
    : params.get('status') === 'review' ? 'review' : params.get('scope')
  const [taskScope] = taskScopes.find(([key]) => key === requestedScope) ?? taskScopes[0]
  function openTask(ownerId: number, id: string) {
    // 看板和来源链接已经并行下载编辑器，模块就绪时直接渲染，避免再次等待 Suspense。
    if (!loadedEditor) void loadEditor().then(setLoadedEditor, () => {})
    detail.mutate({ ownerId, id }, { onSuccess: setDialog })
  }
  const expensePage = !preview && pathname === '/expenses'
  const expenses = useExpenses(user, expensePage || dialog === 'search')
  const roster = members.data ?? []
  const inbox = pathname === '/inbox'
  const trash = pathname === '/activity' && params.get('view') === 'trash'
  const tree = user.group_tree ?? []
  const directory = flattenGroups(tree)
  const requestedGroup = board || pathname === '/tasks' ? params.get('group') || '' : ''
  const selectedGroups = taskGroupScope(directory, requestedGroup)
  if (requestedGroup) selectedGroups.add(requestedGroup)
  const listing = pathname === '/tasks' && !board
  const review = taskScope === 'review' && !preview
  const status = review ? null : params.get('status')
  const follow = !preview && followFilters.find(item => item.value === status)
  const filter = follow || taskFilters.find(item => item.value === status) || taskFilters[0]
  const query = listing ? (params.get('q') ?? '').slice(0, 200) : ''
  const settled = useTaskSearchTerm(query)
  const searching = !preview && !!query.trim() && settled === undefined
  const list = useTaskPages(user.id, listing && !preview && !searching, filter.value || 'todo',
    [...selectedGroups], settled ?? '', taskScope)
  const feedView = inbox ? 'inbox' : trash ? 'trash'
    : pathname === '/activity' || dialog === 'search' ? 'activity' : home ? 'home' : 'summary'
  const { feed, events: remoteEvents, unread, mark, details, manage, complete, clear, completedCount } =
    useInbox(user.id, preview, feedView)
  const data = preview ? localData : {
    tasks: listing && !searching ? list.data?.pages.flatMap(page => page.items) ?? [] : [], events: remoteEvents,
    expenses: dialog !== 'search' || expenses.isError ? [] : (expenses.data ?? []).map(item => ({
      id: item.id, title: item.title, amount: item.cents / 100, status: statuses[item.status],
    })),
  }
  const taskError = invalid
    ? '请检查任务名称、小组、优先级和截止日期。'
    : change.error && errorMessage(change.error)
  const [storageError, setStorageError] = useState(false)
  const [now, setNow] = useState(() => new Date())
  const { available, filters: knownGroups } = taskGroups(user.groups, data.tasks)
  const groups = [...new Set([
    ...knownGroups,
    ...(list.data?.pages[0].groups ?? []),
    ...(today.data?.groups.map(row => row.name) ?? []),
  ])]
  if (board && requestedGroup && !groups.includes(requestedGroup)) groups.push(requestedGroup)
  const extra = groups.filter(name => !tree.some(g => g.name === name))
  const taskRows = flattenGroups([...tree, ...extra.map(name => ({
    id: name, name, parent: preview && name === '视觉组' ? '算法组' : null,
  }))])
  const department = params.get('department') || ''
  const selected = department === 'none' || directory.some(g => g.id === department) ? department : ''
  const group = groups.includes(requestedGroup) ? requestedGroup : ''
  const projectId = research ? Number(params.get('project')) || 0 : 0
  const scopeProps = {
    rows: onRoster ? directory : taskRows, groups, roster: onRoster, preview, userId: user.id,
    selected: onRoster ? selected : group, projectId,
  }
  const counts = overview(localData)
  const unreadCount = preview ? counts.unread : unread
  const scope = taskGroupScope(taskRows, group)
  const tasks = preview ? filterTasks(data.tasks, filter.value, scope).filter(task =>
    task.title.toLowerCase().includes(query.trim().toLowerCase())) : data.tasks
  let events = data.events
  if (preview) {
    if (inbox) events = data.events.filter(e => e.avatar !== 0 && !e.cleared)
    else if (trash) events = data.events.filter(e => e.trashed && !e.inboxOnly)
    else events = previewFeed(data.events)
  }
  const checked = trash ? events.filter(item => checkedIds.includes(item.id)) : []
  const allChecked = checked.length > 0 && checked.length === events.length
  const readyToClear = preview ? events.filter(item => item.completed).length : completedCount
  const role = preview ? '本地预览' : captain ? '管理员' : user.role === 'leader' ? '组长' : '队员'
  const newLabel = expensePage ? '申请报销' : '新建任务'
  const stats = preview ? {
    todo: counts.todo,
    today: filterTasks(data.tasks, 'today', '').length,
    overdue: filterTasks(data.tasks, 'overdue', '').length,
    done: counts.done,
  } : today.data?.stats

  useEffect(() => {
    if (!preview) return
    try {
      localStorage.setItem(storeKey, JSON.stringify(localData))
    } catch {
      setStorageError(true)
    }
  }, [preview, localData])

  useEffect(() => {
    function resize() {
      setMobile(mobileScreen.matches)
      setDialog(current => current === 'navigation' ? null : current)
    }
    mobileScreen.addEventListener('change', resize)
    return () => mobileScreen.removeEventListener('change', resize)
  }, [])

  useEffect(() => {
    try {
      localStorage.setItem('dt46.sidebar', collapsed ? 'closed' : 'open')
    } catch {
      // The current session can still toggle the sidebar with storage disabled.
    }
  }, [collapsed])

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 60000)
    function keydown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.code === 'Backslash' &&
        !event.repeat && !event.defaultPrevented && !mobileScreen.matches &&
        !document.querySelector('[role="dialog"]') &&
        !(event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]'))) {
        event.preventDefault()
        setCollapsed(value => !value)
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k' && !event.defaultPrevented) {
        event.preventDefault()
        if (event.repeat || document.querySelector('[role="dialog"]')) return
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
  const directSubmit = params.get('action') === 'submit'
  useEffect(() => {
    if (linkedTask || searching || !requestedGroup || group || (!preview && !list.isSuccess)) return
    const next = new URLSearchParams(params)
    next.delete('group')
    setParams(next, { replace: true })
  }, [group, requestedGroup, linkedTask, list.isSuccess, searching, preview, params, setParams])

  const loadTask = detail.mutate
  useEffect(() => {
    if (preview) return
    if (projectCreation) setDialog('create')
    if (legacyRequest) {
      navigate('/tasks', { replace: true })
      loadTask({ ownerId: 'legacy', id: legacyRequest }, { onSuccess: setDialog, onError: () => setMissingTask(true) })
    }
  }, [legacyRequest, projectCreation, preview, loadTask, navigate])
  useEffect(() => {
    if (!linkedTask || preview) return
    const [owner, id] = linkedTask.split('/')
    const next = new URLSearchParams(params)
    next.delete('task')
    next.delete('action')
    setParams(next, { replace: true })
    if (!/^(me|[1-9]\d*)$/.test(owner) || !/^[\da-f-]{36}$/.test(id)) {
      setMissingTask(true)
      return
    }
    loadTask({ ownerId: owner === 'me' ? user.id : Number(owner), id }, {
      onSuccess(task) {
        if (directSubmit && workflowActions(task, user.id).includes('submit')) submit(task)
        else setDialog(task)
      },
      onError: () => setMissingTask(true),
    })
  }, [linkedTask, directSubmit, loadTask, params, setParams, preview, user.id])

  function close() {
    if (projectCreation) navigate('/tasks', { replace: true })
    setLocatedEntry(undefined)
    change.reset()
    details.reset()
    setDialog(null)
  }
  function save(task: Task, remove = false) {
    function onSuccess() {
      if (dialog === 'create' && archive) navigate('/board')
      else if (dialog === 'create' && board && group && !scope.has(task.group)) setFilter('group', '')
      if (dialog === 'create' && !board && (!home || filter.value || group)) navigate('/tasks')
      if (dialog) close()
    }
    if (preview) {
      setData((current) => changeTask(current, task, user.name, remove))
      onSuccess()
    } else {
      const project = projectCreation && dialog === 'create' && Number(params.get('project'))
      change.mutate({ task: project ? { ...task, project_id: project } : task, remove }, { onSuccess })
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
    if (event.request_id) {
      close()
      navigate('/tasks?request=' + event.request_id)
      return
    }
    if (event.expense_id) {
      close()
      navigate('/expenses?expense=' + event.expense_id)
      return
    }
    details.reset()
    setDialog(event)
    if (inbox && event.linked) details.mutate(event.id, { onSuccess: (task) => setDialog(task) })
  }
  function confirmRemoval(event: Event, action: 'remove' | 'thread' | 'purge' = 'remove') {
    manage.reset()
    setConfirmEvent({ items: [event], action })
  }
  function changeEvents(items: Event[], action: ActivityAction) {
    const ids = items.map(item => item.id)
    function onSuccess() {
      setConfirmEvent(null)
      setCheckedIds([])
      if (action === 'remove' || action === 'thread') close()
    }
    if (preview) {
      setData(current => ({
        ...current,
        events: current.events.flatMap(item => {
          if (action === 'thread') {
            const sameThread = (item.thread_id ?? item.id) === (items[0].thread_id ?? items[0].id)
            return sameThread ? [{ ...item, trashed: true }] : [item]
          }
          if (!ids.includes(item.id)) return [item]
          if (action === 'purge') return item.avatar === 0 ? [] : [{ ...item, inboxOnly: true }]
          return [{ ...item, trashed: action === 'remove' }]
        }),
      }))
      onSuccess()
      return
    }
    manage.mutate({ ids, action, count: items[0]?.count }, { onSuccess })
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
    setParams(next, { replace: key === 'q' })
  }
  function clearFilters() {
    const next = new URLSearchParams(params)
    next.delete('group')
    next.delete('q')
    next.delete('status')
    if (review) next.set('scope', 'review')
    setParams(next)
  }
  function selectScope(key: string) {
    const next = new URLSearchParams(params)
    next.set('scope', key)
    if (review || key === 'review' || follow) next.delete('status')
    setParams(next)
  }
  const scopePicker = preview ? null : mobile ? (
    <select className="scope-picker" aria-label="任务范围" value={taskScope} onChange={e => selectScope(e.target.value)}>
      {taskScopes.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
  ) : (
    <div className="task-scopes" role="group" aria-label="任务范围">
      {taskScopes.map(([key, label]) => (
        <button key={key} aria-pressed={taskScope === key} onClick={() => selectScope(key)}>{label}</button>
      ))}
    </div>
  )
  const closeNavigation = mobile ? () => setDialog(null) : undefined
  const navigation = (
    <>
      <div className="sidebar-heading">
        <Link to="/" className="brand" aria-label="DT46 Space" onClick={closeNavigation}>
          <img className="team-logo" width="40" height="40" src="/DT46-vision.webp" alt="" />
          <span>DT46 Space</span>
        </Link>
        {mobile && <Drawer.Close className="icon-action" aria-label="收起侧边栏"><X size={20} /></Drawer.Close>}
      </div>
      <div className="sidebar-links">
        <nav aria-label="主要导航">
          {links.filter(([path]) => !preview || !['/members', '/research', '/board', '/files'].includes(path)).map(([path, name, Icon]) => (
            <Link
              key={path}
              to={path}
              onClick={closeNavigation}
              title={name}
              aria-current={active[0] === path && !group && !projectId ? 'page' : undefined}
            >
              <Icon size={19} />
              <span>{name}</span>
              {path === '/inbox' && unreadCount > 0 && <b>{unreadCount}</b>}
            </Link>
          ))}
        </nav>
        <ScopeMenu {...scopeProps} close={closeNavigation} key={onRoster ? 'members' : projectId || (group ? 'groups' : 'home')} />
      </div>
      <button className="profile" onClick={() => setDialog('profile')} aria-label="个人信息">
        <Avatar user={user} />
        <span>
          <strong>{user.name}</strong>
          <small>{role}</small>
        </span>
        <ChevronsUpDown size={16} />
      </button>
    </>
  )

  return (
    <div className={'shell' + (collapsed ? ' compact' : '')}>
      {!mobile && <aside id="workspace-sidebar">{navigation}</aside>}
      <div className="content">
        <header>
          {mobile ? <Drawer.Root open={dialog === 'navigation'}
            onOpenChange={open => setDialog(open ? 'navigation' : null)}>
            {preview ? <Drawer.Trigger className="sidebar-toggle" aria-label="展开侧边栏"><Menu size={22} /></Drawer.Trigger> :
            <nav className="mobile-nav" aria-label="快捷导航">
              {mobileLinks.map(([path, name, Icon]) => (
                <Link key={path} to={path} aria-current={active[0] === path ? 'page' : undefined}
                  onClick={() => window.scrollTo(0, 0)}>
                  <Icon size={20} />{name}
                </Link>
              ))}
              <Drawer.Trigger aria-label="更多，展开侧边栏" data-active={!mobileLinks.includes(active)}>
                <Menu size={20} />更多
              </Drawer.Trigger>
            </nav>}
            <Drawer.Portal>
              <Drawer.Overlay className="drawer-backdrop" />
              <Drawer.Content asChild aria-describedby={undefined}>
                <aside className="mobile-drawer"
                  onTouchStart={event => {
                    swipeStart.current = event.touches.length === 1 ? event.touches[0] : null
                  }}
                  onTouchEnd={event => {
                    const start = swipeStart.current
                    swipeStart.current = null
                    if (!start) return
                    const end = event.changedTouches[0]
                    const distance = start.clientX - end.clientX
                    if (distance > 64 && distance > Math.abs(start.clientY - end.clientY) * 1.5) setDialog(null)
                  }}>
                  <Drawer.Title className="sr-only">战队导航</Drawer.Title>
                  {navigation}
                </aside>
              </Drawer.Content>
            </Drawer.Portal>
          </Drawer.Root> : <button className="sidebar-toggle" aria-label={sidebarLabel} aria-controls="workspace-sidebar"
            aria-expanded={!collapsed} title={sidebarLabel + (navigator.platform.includes('Mac') ? ' (⌘\\)' : ' (Ctrl+\\)')}
            onClick={() => setCollapsed(!collapsed)}>
            <PanelLeftClose size={20} className={collapsed ? 'rotate-180' : undefined} />
          </button>}
          <h1>
            <span>{group || (board ? '任务看板' : active[1])}</span>
            {!preview && <button className="scope-trigger" onClick={() => setDialog('scope')}
              aria-label="切换小组或兵种" aria-haspopup="dialog"><ChevronDown size={17} /></button>}
          </h1>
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
          {!research && !filePage && <Button className="new-task" aria-label={newLabel} disabled={change.isPending}
            onClick={() => expensePage ? setFilter('expense', 'new') : setDialog('create')}>
            <Plus size={18} />
            <span>{newLabel}</span>
          </Button>}
        </header>
        <main className="workspace">
          {storageError && <p role="alert">浏览器无法保存预览数据，刷新后更改可能丢失。</p>}
          {mark.isError && <p role="alert">标记已读失败，{errorMessage(mark.error)}</p>}
          {detail.isError && (home || board || research || filePage) && <p role="alert">{errorMessage(detail.error)}</p>}
          {pin.isError && <p role="alert">{errorMessage(pin.error)}</p>}
          {filePage && (
            <Suspense fallback={<Empty text="正在加载文件…" />}>
              <FileLibrary userId={user.id} openTask={(ownerId, id, entryId) => {
                setLocatedEntry(entryId ?? undefined)
                openTask(ownerId, id)
              }} />
            </Suspense>
          )}
          {research && (
            <Suspense fallback={<Empty text="正在加载研发项目…" />}>
              <div className="research-nav">
                {Object.entries({ projects: '兵种项目', risks: '风险提醒', weekly: '研发周报', portfolio: '贡献档案' })
                  .map(([view, label]) => <Link key={view}
                    aria-current={(researchView || 'projects') === view ? 'page' : undefined}
                    to={view === 'projects' ? '/research' : '/research?view=' + view}>{label}</Link>)}
              </div>
              {researchView === 'portfolio' ? <Portfolio user={user} roster={roster} openTask={openTask} /> :
                researchView === 'weekly' || researchView === 'risks' ?
                  <Reports user={user} view={researchView} openTask={openTask} /> :
                  <Research user={user} roster={roster} openTask={openTask} />}
            </Suspense>
          )}
          {onRoster && (
            <Suspense fallback={<Empty text="加载成员…" />}>
              <Members user={user} roster={roster} members={members} sync={sync} />
            </Suspense>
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
                      <strong>{stats ? stats[value || 'todo'] : '—'}</strong>
                    </div>
                    <ChevronRight size={16} className="stat-arrow" />
                  </Link>
                ))}
              </div>
            </section>
          )}
          <div className={home ? 'columns' : ''}>
            {archive && (
              <Suspense fallback={<Empty text="正在加载归档…" />}>
                <TaskArchive userId={user.id} open={openTask} groups={taskRows} />
              </Suspense>
            )}
            {board && !archive && (
              <TaskBoard scopePicker={scopePicker} userId={user.id} taskScope={taskScope} groups={taskRows} group={group}
                select={(value) => setFilter('group', value)} open={openTask} submit={submit} />
            )}
            {home && !preview && (
              <div className="min-w-0">
                {taskError && !dialog && <p role="alert">{taskError}</p>}
                {today.isError ? <p role="alert">{errorMessage(today.error)}
                  <Button variant="ghost" onClick={() => today.refetch()}>重试</Button></p> :
                  today.data ? <TodayPanel data={today.data} submit={submit} open={setDialog} openReview={openTask}
                    toggle={pin.mutate} busy={pin.isPending || change.isPending}
                    userId={user.id}
                    expand={dailyLimit < 100 ? () => setDailyLimit(Math.min(100, dailyLimit + 20)) : undefined} /> :
                    <Empty text="正在加载今日任务…" />}
              </div>
            )}
            {((home && preview) || listing) && (
              <section className="panel listing task-list">
                <div className="section-head flex-wrap py-2">
                  {scopePicker ?? <h2>我的任务</h2>}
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
                <div className="task-tools">
                  {!review && <div className="tabs" role="group" aria-label="任务筛选">
                    {taskFilters.map(({ value, label }) => (
                      <button key={value} aria-pressed={filter.value === value}
                        onClick={() => setFilter('status', value)}>{label}</button>
                    ))}
                    {!preview && (taskScope === 'related' || follow) && (
                      <select aria-label="跟进筛选" className="follow-filter" data-active={!!follow}
                        value={follow ? follow.value : ''} onChange={event => setFilter('status', event.target.value)}>
                        <option value="">跟进</option>
                        {followFilters.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
                      </select>
                    )}
                  </div>}
                  {listing && <div className="list-search" role="search" aria-label="搜索当前任务列表">
                    <Search size={16} />
                    <input type="search" aria-label="搜索任务标题" placeholder="搜索任务标题" maxLength={200}
                      value={query} onChange={event => setFilter('q', event.target.value)} />
                    {query && <button aria-label="清除搜索" onClick={() => setFilter('q', '')}><X size={16} /></button>}
                  </div>}
                </div>
                {missingTask && <p role="alert" className="my-4 text-sm">该任务已撤回、已删除或当前账号无权查看。</p>}
                {list.isError && (
                  <p role="alert" className="my-4 text-sm text-red-700">
                    {errorMessage(list.error)}
                    <button className="ml-3 text-brand" onClick={() => list.refetch()}>重试</button>
                  </p>
                )}
                {!dialog && taskError && <p role="alert" className="my-4 text-sm text-red-700">{taskError}</p>}
                {tasks.slice(0, home ? 5 : undefined).map(task => (
                  <TaskRow key={taskKey(task)} task={task} userId={user.id} busy={change.isPending}
                    open={setDialog} save={save} toggle={preview ? undefined : pin.mutate} pinning={pin.isPending}
                    submit={submit} />
                ))}
                {list.hasNextPage && !preview && !searching && <Button className="w-full" variant="ghost"
                  disabled={list.isFetching} onClick={() => list.fetchNextPage()}>加载更多任务</Button>}
                {!tasks.length && (searching || list.isLoading) && <p role="status" className="task-empty">正在加载任务…</p>}
                {!tasks.length && !searching && !list.isLoading && !list.isError && (
                  query.trim() || group || filter.value ? (
                    <div className="task-empty" role="status">
                      <p>{query.trim() || group ? '没有符合筛选条件的任务' :
                        follow ? follow.empty : '暂无' + filter.label + '任务'}</p>
                      {!query.trim() && !group && filter.value === 'returned' ?
                        <button onClick={() => setFilter('status', 'waiting')}>查看等待验收的任务</button> :
                        <button onClick={clearFilters}>清除筛选</button>}
                    </div>
                  ) : taskScope === 'related' ? (
                    <div className="first-task">
                      <ClipboardList size={30} />
                      <p>暂无待完成的任务</p>
                      <Button variant="outline" onClick={() => setDialog('create')}>
                        <Plus size={16} /> 新建任务
                      </Button>
                    </div>
                  ) : (
                    <Empty text={review ? '暂无待验收任务' : '暂无待完成的任务'} />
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
                            <button className="event-remove" disabled={manage.isPending || checked.some(item => item.can_purge === false)} onClick={() => {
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
                    <div className="event-row" key={trash || inbox ? event.id : event.thread_id ?? event.id}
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
                      {!inbox && !checked.length && (preview || event.can_delete) && (!trash || event.can_purge !== false) && (
                        <button className="event-remove" disabled={manage.isPending}
                          aria-label={(trash ? '彻底删除 ' : '删除动态 ') + event.title}
                          title={trash ? '彻底删除' : '将这组动态移入回收站'}
                          onClick={() => confirmRemoval(event, trash ? 'purge' : 'thread')}>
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
                {home && !preview && !!today.data?.groups.length && <GroupProgress groups={today.data.groups} />}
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
        <Modal title={confirmEvent.action === 'purge' ? '彻底删除 ' + confirmEvent.items.length + ' 条动态？'
          : confirmEvent.action === 'thread' ? '将 ' + confirmEvent.items[0].count + ' 条记录移入回收站？'
          : '将这条记录移入回收站？'}
          close={() => { if (!manage.isPending) setConfirmEvent(null) }}>
          <ul className="mb-4 max-h-[36dvh] space-y-2 overflow-auto break-all rounded-lg bg-slate-50 p-4">
            {confirmEvent.items.map(item => <li key={item.id}>{item.name} {item.action} · {item.title}</li>)}
          </ul>
          <p className="text-sm text-slate-500">
            {confirmEvent.action === 'purge' ? '彻底删除后无法恢复。'
              : confirmEvent.action === 'thread' ? '这组记录将从工作台和团队动态中移除，可在回收站恢复。'
              : '仅移除这一次操作，其他记录仍可查看。可在回收站恢复。'}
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
          {!preview && <Link className="text-brand mb-4 block text-sm" onClick={close}
            to="/research?view=portfolio">我的贡献档案</Link>}
          <Button variant="outline" className="w-full" onClick={logout}>
            <LogOut size={16} />
            {preview ? '退出预览，前往飞书登录' : '退出登录'}
          </Button>
        </Modal>
      )}
      <div role="status" className="task-notice">
        {notice && <><CircleCheckBig size={17} /><span className="truncate">{notice}</span></>}
      </div>
      {detail.isPending && <TaskLoading close={detail.reset} />}
      {submission && <Suspense fallback={<TaskLoading close={() => setSubmission(undefined)} />}>
        <TaskDetail members={roster} task={submission.task} intent={submission.intent} userId={user.id}
          onTransition={setNotice} close={() => setSubmission(undefined)} />
      </Suspense>}
      {dialog === 'scope' && <Modal title="切换视图" close={close}>
        <ScopeMenu {...scopeProps} close={close} />
      </Modal>}
      {dialog === 'search' && <WorkspaceSearch userId={user.id} preview={preview} data={data}
        events={trash ? [] : events} close={close} openTask={setDialog} openEvent={openEvent} />}
      {editing && (
        <Suspense fallback={<TaskLoading close={close} />}>
          <TaskEditor
            user={user}
            locatedEntry={locatedEntry}
            onTransition={setNotice}
            task={dialog === 'create' ? undefined : dialog}
            members={preview ? undefined : roster}
            groups={available}
            group={available.includes(group) ? group :
              directory.find(row => user.managed_groups?.includes(row.id))?.name || user.departments?.[0] || available[0]}
            busy={change.isPending}
            error={taskError ?? undefined}
            save={save}
            close={close}
          />
        </Suspense>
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

function TaskLoading({ close }: { close: () => void }) {
  return <Modal title="正在打开任务" close={close}>
    <div className="grid gap-3 py-3 motion-safe:animate-pulse" role="status" aria-label="正在加载任务">
      <div className="h-5 w-2/3 rounded bg-slate-400/20" />
      <div className="h-3 rounded bg-slate-400/20" />
      <div className="h-3 w-4/5 rounded bg-slate-400/20" />
    </div>
  </Modal>
}

function WorkspaceSearch({ userId, preview, data, events, close, openTask, openEvent }: {
  userId: number; preview: boolean; data: Data; events: Event[]; close: () => void
  openTask: (task: Task) => void; openEvent: (event: Event) => void
}) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const term = query.trim().toLowerCase()
  const settled = useTaskSearchTerm(query)
  const search = useTaskPages(userId, !preview && settled !== undefined, 'all', [], settled, 'team')
  const pending = !preview && (settled === undefined || search.isLoading)
  const matches = preview ? data.tasks : pending ? [] : search.data?.pages.flatMap(page => page.items) ?? []
  const results = [
    ...matches.map((task) => ({ label: '任务', title: task.title, action: () => openTask(task) })),
    ...events.map((event) => ({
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
    <Modal title="搜索工作台" close={close}>
      <input
        autoFocus
        type="search" maxLength={200}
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
        {!pending && search.isError && <p role="alert">{errorMessage(search.error)}</p>}
        {!pending && search.hasNextPage && <Button variant="ghost" disabled={search.isFetching}
          onClick={() => search.fetchNextPage()}>加载更多任务</Button>}
        {pending && <p className="py-4 text-center text-sm" role="status">搜索中…</p>}
        {!pending && !search.isError && !results.length && <Empty text="没有匹配的内容" />}
      </div>
    </Modal>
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
                  {item.text && <p className="timeline-note">{taskSummary(item.text)}</p>}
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

function Empty({ text }: { text: string }) {
  return (
    <p className="grid justify-items-center gap-3 py-14 text-sm text-slate-500">
      <CircleDashed size={26} />
      {text}
    </p>
  )
}

function GroupProgress({ groups }: { groups: GroupTotal[] }) {
  return (
    <section className="panel listing progress-list">
      <div className="section-head">
        <h2>我的小组进度</h2>
        <span>已完成 / 总数</span>
      </div>
      {groups.map(({ name: group, done, total }, i) => {
        const url = '/tasks?group=' + encodeURIComponent(group) + (done === total ? '&status=done' : '')
        return (
          <Link key={group} className={'group-progress color-' + (i % 6)} to={url}>
            <span>{group}</span>
            <progress value={done} max={total} aria-label={group + '完成进度'} />
            <span>{done} / {total}</span>
          </Link>
        )
      })}
    </section>
  )
}
