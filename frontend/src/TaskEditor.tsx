import { useState } from 'react'
import { Link } from 'react-router-dom'
import { filterRoster, flattenGroups } from './groups'
import type { Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { day, priorities, type Task } from './workspace'
import { TaskDetail } from './TaskDetail'

type EditorProps = {
  task?: Task
  user: Profile
  members?: Profile[]
  groups: string[]
  group: string
  save: (task: Task, remove?: boolean) => void
  busy: boolean
  error?: string
  close: () => void
}

export function TaskEditor({ task, user, members, groups, group, save, busy, error, close }: EditorProps) {
  const [title, setTitle] = useState(task?.title ?? '')
  const [id] = useState(() => task?.id ?? crypto.randomUUID())
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [editing, setEditing] = useState(false)
  const [assignee, setAssignee] = useState(task?.assignee_id?.toString() ?? '')
  const [selected, setSelected] = useState(task?.group ?? group)
  const tree = flattenGroups(user.group_tree ?? [])
  const department = tree.find(row => row.name === selected)
  const external = user.role === 'leader' && (!department || !user.scope?.includes(department.id))
  const eligible = members?.filter(member => member.id !== task?.sender_id) ?? []
  const options = user.role === 'leader'
    ? department && (!external || user.cross_assign) ? filterRoster(eligible, tree, department.id) : []
    : eligible
  const unavailable = assignee && !options.some(member => member.id === Number(assignee))
  const invalid = !!unavailable && (selected !== task?.group || Number(assignee) !== task?.assignee_id)
  if (task?.version && !editing) {
    return <TaskDetail task={task} userId={user.id} close={close} edit={() => setEditing(true)} />
  }
  return (
    <Modal title={task ? '编辑任务' : '新建任务'} close={() => !busy && close()}>
      <form
        className="grid gap-5"
        onSubmit={(event) => {
          event.preventDefault()
          const fields = new FormData(event.currentTarget)
          if (busy || invalid || confirmDelete || !title.trim()) return
          save({
            id,
            version: task?.version,
            sender_id: task?.sender_id,
            assignee_id: members ? Number(assignee) || null : undefined,
            shared: members && !task?.schedule_only ? fields.has('shared') : undefined,
            title: title.trim(),
            group: selected,
            due: String(fields.get('due')),
            priority: String(fields.get('priority')),
            done: task?.done ?? false,
          })
        }}
      >
        <label>
          任务名称
          <input
            autoFocus
            required
            readOnly={task?.schedule_only}
            disabled={busy || confirmDelete}
            value={title}
            maxLength={80}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="输入任务名称"
          />
        </label>
        {!task && members && (
          <Link className="text-sm text-brand" to="/tasks?view=requests&create=1" onClick={close}>
            发起跨组需求，由接收组安排负责人 →
          </Link>
        )}
        <div className="grid grid-cols-2 gap-4">
          <label>
            所属小组
            <select name="group" disabled={busy || confirmDelete || !!task?.sender_id || task?.project_dispatched} value={selected}
              onChange={event => setSelected(event.target.value)}>
              {task && !groups.includes(task.group) && <option value={task.group}>{task.group}（历史）</option>}
              {groups.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
          <label>
            优先级
            <select name="priority" disabled={busy || confirmDelete} defaultValue={task?.priority ?? '中'}>
              {priorities.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
        </div>
        {members && (
          <label>
            负责人
            <select name="assignee" disabled={busy || confirmDelete || task?.project_dispatched} value={assignee}
              onChange={(event) => setAssignee(event.target.value)}>
              {!task?.sender_id && <option value="">本人（个人任务）</option>}
              {unavailable && (
                <option value={assignee} disabled>{invalid ? '请重新选择负责人' : task?.assignee_name}</option>
              )}
              {options.map((member) => (
                <option key={member.id} value={member.id}>
                  {[member.name, ...(member.departments ?? []), '#' + member.id].join(' · ')}
                </option>
              ))}
            </select>
            {external && !user.cross_assign ? (
              <span className="mt-2 block text-xs text-slate-500">当前小组在管理范围外，可切换所属小组或发起跨组需求。</span>
            ) : !options.length ? (
              <span className="mt-2 block text-xs text-slate-500">该组暂无可分配的其他队员。</span>
            ) : external && assignee && <span className="mt-2 block text-xs text-slate-500">跨组派发将通知接收组组长。</span>}
          </label>
        )}
        {members && assignee && !task?.schedule_only && (
          <label className="share-choice">
            <input type="checkbox" name="shared" disabled={busy || confirmDelete} defaultChecked={task?.shared} />
            在所属小组公开任务卡片
          </label>
        )}
        <label>
          截止日期
          <input
            name="due"
            type="date"
            required
            disabled={busy || confirmDelete}
            max="9999-12-31"
            defaultValue={task?.due ?? day()}
          />
        </label>
        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        {task && confirmDelete ? (
          <div className="grid gap-3 rounded-xl bg-red-50 p-3">
            <p className="break-all text-sm text-red-900">确认删除「{task.title}」？删除后无法恢复。</p>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirmDelete(false)}>
                取消
              </Button>
              <Button type="button" className="bg-red-600 hover:bg-red-700" disabled={busy}
                onClick={() => save(task, true)}>
                {busy ? '删除中…' : '确认删除'}
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex justify-end gap-2">
            {task && !task.schedule_only && (
              <Button type="button" variant="ghost" className="mr-auto px-2 text-red-600 hover:bg-red-50"
                disabled={busy} onClick={() => setConfirmDelete(true)}>
                删除任务
              </Button>
            )}
            <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
            <Button disabled={busy || invalid || !title.trim()}>{busy ? '保存中…' : task ? '保存修改' : '创建任务'}</Button>
          </div>
        )}
      </form>
    </Modal>
  )
}
