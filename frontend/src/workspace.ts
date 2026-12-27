const defaultGroups = ['视觉组', '机械组', '电控组', '运营组', '算法组', '队长团']

export function taskGroups(departments: string[] | undefined, tasks: Task[]) {
  const available = departments?.length ? departments : defaultGroups
  const filters = [...new Set([...available, ...tasks.map((task) => task.group)])]
  return { available, filters }
}
export const priorities = ['高', '中', '低']
export const stages = { todo: '待开始', doing: '进行中', review: '待验收', done: '已完成' }
export type Stage = keyof typeof stages
export type Action = 'start' | 'comment' | 'submit' | 'approve' | 'return' | 'reopen'
export type Subtask = { id: string; title: string; assignee_id: number; done: boolean }
export type TaskAttachment = { id: string; filename: string }
export type Task = {
  archived_at?: number
  description?: string
  executor_ids?: number[]
  subtasks?: Subtask[]
  attachments?: TaskAttachment[]
  can_review?: boolean
  project_id?: number
  project_version?: number
  id: string
  pinned?: boolean
  return_reason?: string | null
  project_dispatched?: boolean
  schedule_only?: boolean
  shared?: boolean
  request_id?: string
  can_manage?: boolean
  stage?: Stage
  version?: number
  assignee_id?: number | null
  assignee_name?: string
  sender_id?: number
  assigned_by?: string
  title: string
  group: string
  priority: string
  due: string
  done: boolean
}

export function taskStage(task: Task): Stage {
  return task.done ? 'done' : task.stage ?? 'todo'
}

export function workflowActions(task: Task, userId: number): Action[] {
  if (task.archived_at) return []
  const stage = taskStage(task)
  if (stage === 'done') return task.can_manage && !task.schedule_only ? ['reopen'] : []
  const actions: Action[] = []
  const responsible = task.assignee_id === userId
  if (stage === 'review') {
    if (responsible && task.subtasks?.length) actions.push('submit')
    if (task.can_review) actions.push('approve', 'return')
    return actions
  }
  if (stage === 'todo' && (responsible || task.executor_ids?.includes(userId))) actions.push('start')
  if (responsible && !task.subtasks?.some(item => !item.done)) actions.push('submit')
  return actions
}

export type Activity = {
  id: string
  expense_id?: string
  request_id?: string
  can_purge?: boolean
  thread_id?: string
  count?: number
  text?: string
  filename?: string
  name: string
  avatar?: number
  avatar_url?: string
  linked?: boolean
  can_delete?: boolean
  trashed?: boolean
  inboxOnly?: boolean
  completed?: boolean
  task_done?: boolean
  cleared?: boolean
  action: string
  title: string
  time: number
  unread: boolean
}
export type Expense = { id?: string; title: string; amount: number; status: string }
export type Workspace = { tasks: Task[]; events: Activity[]; expenses: Expense[] }

export function previewFeed(events: Activity[]) {
  const threads = new Map<string, Activity>()
  for (const event of events) {
    if (event.trashed || event.inboxOnly) continue
    const key = event.thread_id ?? event.id
    const current = threads.get(key)
    if (current) current.count = (current.count ?? 1) + 1
    else threads.set(key, { ...event, count: 1 })
  }
  return [...threads.values()]
}

export function day(offset = 0) {
  // 与服务端今日清单、飞书提醒统一采用北京时间。
  return new Date(Date.now() + (8 + offset * 24) * 3600000).toISOString().slice(0, 10)
}

export const eventTime = new Intl.DateTimeFormat('zh-CN', {
  month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
})
const monthDay = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric' })

export function dueLabel(date: string) {
  if (date === day()) return '今天'
  if (date === day(1)) return '明天'
  const d = new Date(date + 'T12:00:00')
  return monthDay.format(d)
}

export function filterTasks(tasks: Task[], status: string, group: string | Set<string>, today = day()) {
  const scope = typeof group === 'string' ? new Set(group ? [group] : []) : group
  return tasks.filter((task) => {
    if (scope.size && !scope.has(task.group)) return false
    if (status === 'done') return task.done
    if (task.done) return false
    if (status === 'today') return task.due === today
    if (status === 'overdue') return task.due < today
    return true
  })
}

export function elapsed(time: number) {
  const minutes = Math.floor((Date.now() - time) / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return minutes + ' 分钟前'
  if (minutes < 1440) return Math.floor(minutes / 60) + ' 小时前'
  return Math.floor(minutes / 1440) + ' 天前'
}

export function previewData(): Workspace {
  const tasks = [
    ['完成步兵自瞄算法联调', '视觉组', '高', '0'],
    ['检查云台结构装配间隙', '机械组', '高', '0'],
    ['更新底盘电机控制参数', '电控组', '中', '1'],
    ['整理本周训练赛复盘记录', '运营组', '中', '2'],
    ['采集新赛季装甲板数据集', '视觉组', '低', '3'],
    ['同步哨兵导航接口文档', '电控组', '低', '4'],
    ['更新视觉标定文件', '视觉组', '中', '-1'],
    ['确认训练场使用时间', '运营组', '低', '-1'],
    ['完成底盘供电测试', '电控组', '高', '-2'],
    ['整理备件清单', '机械组', '低', '-2'],
  ].map(([title, group, priority, offset], index) => ({
    id: String(index),
    title,
    group,
    priority,
    due: day(Number(offset)),
    done: Number(offset) < 0,
  }))
  const events = [
    ['陈思雨', '完成了任务', '哨兵导航地图更新', '5'],
    ['周子航', '提交了报销', '底盘加工件采购', '23'],
    ['林小满', '创建了任务', '训练赛场地布置', '60'],
    ['张宇辰', '更新了任务', '步兵整车联调与测试', '120'],
    ['王浩然', '完成了任务', '电源管理板焊接', '180'],
  ].map(([name, action, title, offset], index) => ({
    id: String(index),
    name,
    avatar: index + 1,
    task_done: action === '完成了任务',
    completed: action === '完成了任务',
    action,
    title,
    time: Date.now() - Number(offset) * 60000,
    unread: index < 3,
  }))
  const expenses = [
    { title: '底盘加工件采购', amount: 368, status: '待审核' },
    { title: '相机标定板及配件', amount: 128.5, status: '待审核' },
    { title: '训练场地物资', amount: 75, status: '已通过' },
  ]
  return { tasks, events, expenses }
}

export function overview(data: Workspace) {
  const done = data.tasks.filter((task) => task.done).length
  return {
    todo: data.tasks.length - done,
    done,
    pending: data.expenses.filter((item) => item.status === '待审核').length,
    unread: data.events.filter((item) => item.unread).length,
  }
}

export function taskKey(task: Task) {
  return (task.sender_id ?? 'me') + '/' + task.id
}

export function updateTaskList(tasks: Task[], task: Task, remove = false) {
  const key = taskKey(task)
  if (remove) return tasks.filter((item) => taskKey(item) !== key)
  if (!tasks.some((item) => taskKey(item) === key)) return [task, ...tasks]
  return tasks.map((item) => (taskKey(item) === key ? task : item))
}

export function changeTask(data: Workspace, task: Task, name: string, remove = false): Workspace {
  const old = data.tasks.find((item) => item.id === task.id)
  const tasks = updateTaskList(data.tasks, task, remove)
  let action = old ? '更新了任务' : '创建了任务'
  if (old && task.done !== old.done) action = task.done ? '完成了任务' : '重新打开了任务'
  if (remove) action = '删除了任务'
  const event = {
    id: crypto.randomUUID(),
    thread_id: taskKey(task),
    name,
    avatar: 0,
    action,
    title: task.title,
    time: Date.now(),
    unread: false,
  }
  return { ...data, tasks, events: [event, ...data.events] }
}

export function isRichContent(text: string) {
  return /^<(p|ul|ol|blockquote|pre|img)\b/i.test(text)
}

export function taskSummary(text: string) {
  if (!isRichContent(text)) return text
  const template = document.createElement('template')
  template.innerHTML = text
  for (const image of template.content.querySelectorAll('img')) image.replaceWith('[图片]')
  for (const block of template.content.querySelectorAll('p, li, br, pre, blockquote')) block.after(' ')
  return template.content.textContent?.trim() ?? ''
}
