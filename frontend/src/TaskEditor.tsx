import { useState } from 'react'
import type { Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { day, priorities, type Task } from './workspace'
import { TaskDetail } from './TaskDetail'

type EditorProps = {
  task?: Task
  userId: number
  members?: Profile[]
  groups: string[]
  group: string
  save: (task: Task, remove?: boolean) => void
  busy: boolean
  error?: string
  close: () => void
}

export function TaskEditor({ task, userId, members, groups, group, save, busy, error, close }: EditorProps) {
  const [title, setTitle] = useState(task?.title ?? '')
  const [id] = useState(() => task?.id ?? crypto.randomUUID())
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [editing, setEditing] = useState(false)
  const [assignee, setAssignee] = useState(task?.assignee_id?.toString() ?? '')
  if (task?.version && !editing) {
    return <TaskDetail task={task} userId={userId} close={close} edit={() => setEditing(true)} />
  }
  return (
    <Modal title={task ? '编辑任务' : '新建任务'} close={() => !busy && close()}>
      <form
        className="grid gap-5"
        onSubmit={(event) => {
          event.preventDefault()
          const fields = new FormData(event.currentTarget)
          if (busy || confirmDelete || !title.trim()) return
          save({
            id,
            version: task?.version,
            assignee_id: members ? Number(fields.get('assignee')) || null : undefined,
            shared: members ? fields.has('shared') : undefined,
            title: title.trim(),
            group: String(fields.get('group')),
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
            disabled={busy || confirmDelete}
            value={title}
            maxLength={80}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="输入任务名称"
          />
        </label>
        {members && (
          <label>
            负责人
            <select name="assignee" disabled={busy || confirmDelete} value={assignee}
              onChange={(event) => setAssignee(event.target.value)}>
              <option value="">本人（个人任务）</option>
              {task?.assignee_id && !members.some((member) => member.id === task.assignee_id) && (
                <option value={task.assignee_id}>{task.assignee_name}（请重新选择）</option>
              )}
              {members.map((member) => (
                <option key={member.id} value={member.id}>
                  {[member.name, ...(member.departments ?? []), '#' + member.id].join(' · ')}
                </option>
              ))}
            </select>
            {!members.length && <span className="mt-2 block text-xs text-slate-500">在「战队成员」同步其他队员后即可分配。</span>}
          </label>
        )}
        {members && assignee && (
          <label className="share-choice">
            <input type="checkbox" name="shared" disabled={busy || confirmDelete} defaultChecked={task?.shared} />
            在所属小组公开任务卡片
          </label>
        )}
        <div className="grid grid-cols-2 gap-4">
          <label>
            所属小组
            <select name="group" disabled={busy || confirmDelete} defaultValue={task?.group || group}>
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
            {task && (
              <Button type="button" variant="ghost" className="mr-auto px-2 text-red-600 hover:bg-red-50"
                disabled={busy} onClick={() => setConfirmDelete(true)}>
                删除任务
              </Button>
            )}
            <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
            <Button disabled={busy || !title.trim()}>{busy ? '保存中…' : task ? '保存修改' : '创建任务'}</Button>
          </div>
        )}
      </form>
    </Modal>
  )
}
