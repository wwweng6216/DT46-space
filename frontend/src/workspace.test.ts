import { expect, test } from 'vitest'
import { flattenGroups, filterRoster, taskGroupScope } from './groups'
import { previewData, previewFeed, changeTask, overview, updateTaskList, filterTasks, taskGroups, taskStage, workflowActions } from './workspace'

test('预览按任务合并改名和多次更新，回收站仍保留单条记录', () => {
  const data = previewData()
  const task = data.tasks[0]
  const updated = changeTask(changeTask(data, { ...task, done: true }, '林'), { ...task, title: '新名称' }, '林')
  const feed = previewFeed(updated.events)
  expect(feed).toHaveLength(data.events.length + 1)
  expect(feed[0]).toMatchObject({ title: '新名称', count: 2 })
  updated.events[0].trashed = true
  expect(previewFeed(updated.events)[0]).toMatchObject({ title: task.title, count: 1 })
})

test('父组包含所有下级，多组成员只计一次，同名组按 ID 区分', () => {
  const rows = flattenGroups([
    { id: 'a', name: '算法', parent: null },
    { id: 'b', name: '视觉', parent: 'a' },
    { id: 'c', name: '识别', parent: 'b' },
    { id: 'd', name: '视觉', parent: 'outside' },
  ])
  expect(rows.map(g => g.depth)).toEqual([0, 1, 2, 0])
  const roster = [['a', 'b'], ['c'], ['d'], []].map(department_ids => ({ department_ids }))
  expect(filterRoster(roster, rows, 'a')).toEqual(roster.slice(0, 2))
  expect(filterRoster(roster, rows, 'd')).toEqual([roster[2]])
  expect(filterRoster(roster, rows, 'none')).toEqual([roster[3]])
  expect(filterRoster(roster, rows, 'gone')).toEqual(roster)
  expect([...taskGroupScope(rows, '算法')]).toEqual(['算法', '视觉', '识别'])
})

test('负责人在子任务全部完成后提交，执行人只能开始任务', () => {
  const task = { ...previewData().tasks[0], assignee_id: 2, executor_ids: [3] }
  expect(taskStage(task)).toBe('todo')
  expect(taskStage({ ...task, done: true })).toBe('done')
  expect(workflowActions(task, 2)).toEqual(['start', 'submit'])
  expect(workflowActions(task, 3)).toEqual(['start'])
  expect(workflowActions(task, 4)).toEqual([])
  const sub = { id: '1', assignee_id: 3, title: '测试', done: false }
  expect(workflowActions({ ...task, stage: 'doing', subtasks: [sub] }, 2)).toEqual([])
  expect(workflowActions({ ...task, stage: 'doing', subtasks: [{ ...sub, done: true }] }, 2)).toEqual(['submit'])
  const review = { ...task, stage: 'review' as const, subtasks: [{ ...sub, done: true }] }
  expect(workflowActions(review, 2)).toEqual(['submit'])
  expect(workflowActions(review, 3)).toEqual([])
})

test('管理权限与验收权限独立', () => {
  const task = { ...previewData().tasks[0], assignee_id: 2, can_manage: true, stage: 'review' as const }
  expect(workflowActions(task, 2)).toEqual([])
  expect(workflowActions({ ...task, can_review: true }, 2)).toEqual(['approve', 'return'])
  expect(workflowActions({ ...task, done: true, schedule_only: true }, 2)).toEqual([])
  expect(workflowActions({ ...task, done: true }, 2)).toEqual(['reopen'])
})

test('筛选包含历史小组，新建只使用飞书部门', () => {
  const task = { ...previewData().tasks[0], group: '原小组' }
  expect(taskGroups(['导航组', '视觉组'], [task, task])).toEqual({
    available: ['导航组', '视觉组'], filters: ['导航组', '视觉组', '原小组'],
  })
  expect(taskGroups([], []).available).toContain('视觉组')
})

test('截止日期筛选只统计对应的待办，已完成任务和小组筛选独立生效', () => {
  const task = previewData().tasks[0]
  const overdue = { ...task, id: 'late', due: '2026-12-17' }
  const today = { ...task, id: 'current', due: '2026-12-18' }
  const done = { ...overdue, id: 'done', done: true }
  const tasks = [overdue, today, done, { ...task, due: '2026-12-19' }]
  expect(filterTasks(tasks, 'today', '', '2026-12-18')).toEqual([today])
  expect(filterTasks(tasks, 'overdue', '', '2026-12-18')).toEqual([overdue])
  expect(filterTasks(tasks, 'done', '', '2026-12-18')).toEqual([done])
  expect(filterTasks(tasks, 'today', '机械组', '2026-12-18')).toEqual([])
})

test('收到的任务与同 ID 的个人任务分别维护完成状态', () => {
  const own = previewData().tasks[0]
  const received = { ...own, sender_id: 42, assigned_by: '队长' }
  const updated = updateTaskList([own, received], { ...received, done: true })
  expect(updated[0]).toEqual(own)
  expect(updated[1].done).toBe(true)
  expect(updateTaskList(updated, own, true)).toEqual([updated[1]])
})

test('同一任务重试只显示一次，编辑保留顺序，删除同步更新统计', () => {
  const data = previewData()
  const task = { ...data.tasks[0], id: 'new', title: '新任务' }
  const created = updateTaskList(data.tasks, task)
  expect(created[0]).toEqual(task)
  expect(updateTaskList(created, task)).toEqual(created)
  const edited = updateTaskList(created, { ...created[1], done: true })
  expect(edited[0]).toEqual(task)
  expect(overview({ ...data, tasks: edited })).toMatchObject({ todo: 6, done: 5 })
  const removed = updateTaskList(edited, task, true)
  expect(removed.some((t) => t.id === task.id)).toBe(false)
  expect(overview({ ...data, tasks: removed })).toMatchObject({ todo: 5, done: 5 })
})

test('任务勾选和撤销同时更新待办、完成数量以及动态，且不改变个人未读数', () => {
  const data = previewData()
  const task = data.tasks.find((item) => !item.done)!
  const before = overview(data)
  const updated = changeTask(data, { ...task, done: true }, '小林')
  expect(overview(updated)).toEqual({ ...before, todo: before.todo - 1, done: before.done + 1 })
  expect(updated.events[0].title).toBe(task.title)
  expect(overview(changeTask(updated, task, '小林'))).toEqual(before)
})
