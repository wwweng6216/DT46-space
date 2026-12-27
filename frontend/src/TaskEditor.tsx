import { useState } from 'react'
import { Plus, X } from 'lucide-react'
import type { Profile } from './auth'
import { Button } from './components/ui/button'
import { flattenGroups } from './groups'
import { Modal } from './components/ui/dialog'
import { day, priorities, taskStage, type Subtask, type Task } from './workspace'
import { TaskDetail } from './TaskDetail'
import { TaskPeople } from './TaskPeople'
import { RemovalNotice, TaskComposer, useTaskDraft } from './TaskComposer'

type EditorProps = {
  task?: Task
  locatedEntry?: string
  directEdit?: boolean
  projectName?: string
  projectOnly?: boolean
  user: Profile
  members?: Profile[]
  groups: string[]
  group: string
  save: (task: Task, remove?: boolean) => void
  busy: boolean
  error?: string
  onTransition?: (message: string) => void
  close: () => void
}

export function TaskEditor(props: EditorProps) {
  const { task, user, members = [], close } = props
  const [editing, setEditing] = useState<Task>()
  const roster = [user, ...members.filter(person => person.id !== user.id)]
  if (task?.version && !editing && !props.directEdit) {
    return <TaskDetail task={task} userId={user.id} members={roster} close={close} edit={setEditing}
      locatedEntry={props.locatedEntry} onTransition={props.onTransition} />
  }
  return <TaskForm {...props} task={editing ?? task} members={roster} />
}

function TaskForm({ task, projectName, projectOnly, user, members = [], groups, group, save, busy, error, close }: EditorProps) {
  const [title, setTitle] = useState(task?.title ?? '')
  const [id] = useState(() => task?.id ?? crypto.randomUUID())
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [assignee, setAssignee] = useState(task?.assignee_id ?? user.id)
  const [executors, setExecutors] = useState(task?.executor_ids ?? [])
  const [subtasks, setSubtasks] = useState<Subtask[]>(task?.subtasks ?? [])
  const [selectedGroup, setSelected] = useState(task?.group ?? (groups.includes(group) ? group : groups[0]))
  const departments = members.find(person => person.id === assignee)?.department_ids ?? []
  const tree = projectOnly ? flattenGroups(user.group_tree ?? []) : []
  const direct = tree.filter(row => departments.includes(row.id))
  const parents = tree.filter(row => !direct.includes(row) && direct.some(item => item.ancestors.includes(row.id)))
  const choices = projectOnly ? [...direct, ...parents].map(row => row.name) : groups
  const selected = projectOnly && !choices.includes(selectedGroup) ? choices[0] : selectedGroup
  const draft = useTaskDraft(task?.description, task?.attachments)
  const participants = [...new Set([assignee, ...executors])]
  const frozen = task && ['review', 'done'].includes(taskStage(task))
  const invalid = subtasks.some(item => !item.title.trim() || !participants.includes(item.assignee_id))
  const blocked = busy || invalid || draft.uploading || draft.text.length > 100000 || !title.trim() || !selected
  function updateItem(id: string, patch: Partial<Pick<Subtask, 'title' | 'assignee_id'>>) {
    setSubtasks(items => items.map(item => item.id === id ? { ...item, ...patch } : item))
  }
  return <Modal title={task ? '编辑任务' : '新建任务'} close={() => !busy && close()}>
    <form className="task-form" onSubmit={event => {
      event.preventDefault()
      if (blocked || confirmDelete) return
      const fields = new FormData(event.currentTarget)
      save({
        id, version: task?.version, sender_id: task?.sender_id, project_id: task?.project_id,
        title: title.trim(), group: selected, priority: String(fields.get('priority')), due: String(fields.get('due')),
        done: task?.done ?? false, assignee_id: assignee, executor_ids: executors,
        description: draft.text, attachments: draft.files,
        subtasks: subtasks.map(item => ({ ...item, title: item.title.trim() })),
      })
    }}>
      <fieldset disabled={busy || confirmDelete} className="grid min-w-0 gap-4">
        {projectName && <p className="text-sm text-slate-500">兵种项目 · {projectName}{projectOnly && ' · 仅可选择项目成员'}</p>}
        <label>任务名称
          <input autoFocus required readOnly={task?.schedule_only} value={title} maxLength={80}
            onChange={event => setTitle(event.target.value)} placeholder="输入任务名称" />
        </label>
        <div className="task-schedule">
          <label>所属小组
            <select name="group" disabled={task?.schedule_only} value={selected ?? ''}
              onChange={event => setSelected(event.target.value)}>
              {task && !groups.includes(task.group) && <option value={task.group}>{task.group}（历史）</option>}
              {projectOnly && !choices.length && <option value="">请选择已分组的负责人</option>}
              {choices.map(value => <option key={value}>{value}</option>)}
            </select>
          </label>
          <label>优先级
            <select name="priority" defaultValue={task?.priority ?? '中'}>
              {priorities.map(value => <option key={value}>{value}</option>)}
            </select>
          </label>
          <label>截止日期
            <input name="due" type="date" required max="9999-12-31" defaultValue={task?.due ?? day()} />
          </label>
        </div>
        {!task?.schedule_only && <>
          <div className="grid gap-2">
            <TaskPeople user={user} roster={members} label="负责人" single selected={[assignee]}
              disabled={frozen} onChange={ids => setAssignee(ids[0])} />
            <TaskPeople user={user} roster={members} label="执行人" selected={executors}
              disabled={frozen} onChange={setExecutors} />
          </div>
          <section>
            <h3 className="mb-2 text-sm font-medium">任务描述</h3>
            <TaskComposer label="任务描述" placeholder="填写任务要求，可直接粘贴截图" draft={draft} disabled={busy || confirmDelete} />
            <RemovalNotice original={task?.attachments} draft={draft} />
            {draft.text.length > 100000 && <p role="alert">描述过长，请缩短内容。</p>}
          </section>
          <section>
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium">子任务{Boolean(subtasks.length) && '（' + subtasks.length + '）'}</h3>
              {!frozen && <Button type="button" className="h-8 px-2 text-brand" variant="ghost" disabled={subtasks.length >= 200}
                onClick={() => setSubtasks([...subtasks, {
                  id: crypto.randomUUID(), title: '', assignee_id: executors[0] ?? assignee, done: false,
                }])}><Plus size={15} />添加子任务</Button>}
            </div>
            {subtasks.map((item, index) => <div key={item.id} className="task-subrow">
              <input required disabled={frozen} maxLength={200} value={item.title} placeholder="子任务名称"
                aria-label={'子任务 ' + (index + 1)} onChange={event => updateItem(item.id, { title: event.target.value })} />
              <select disabled={frozen || item.done} aria-label={'子任务 ' + (index + 1) + ' 执行人'} value={item.assignee_id}
                onChange={event => updateItem(item.id, { assignee_id: Number(event.target.value) })}>
                {!participants.includes(item.assignee_id) && <option disabled value={item.assignee_id}>请重新选择</option>}
                {participants.map(id => <option key={id} value={id}>{members.find(person => person.id === id)?.name ?? '#' + id}</option>)}
              </select>
              {!frozen && <button type="button" aria-label={'移除子任务 ' + (index + 1)}
                onClick={() => setSubtasks(subtasks.filter(sub => sub.id !== item.id))}><X size={16} /></button>}
            </div>)}
            {subtasks.some(item => !participants.includes(item.assignee_id)) &&
              <p role="alert" className="mt-1 text-sm text-red-600">请为子任务重新选择负责人或执行人。</p>}
          </section>
        </>}
      </fieldset>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {task && confirmDelete ? <div className="grid gap-3 rounded-xl bg-red-50 p-3">
        <p className="break-all text-sm text-red-900">确认删除「{task.title}」？任务、评论和全部附件（含回收站中的文件）将永久删除，无法恢复。</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirmDelete(false)}>取消</Button>
          <Button type="button" className="bg-red-600 hover:bg-red-700" disabled={busy}
            onClick={() => save(task, true)}>{busy ? '删除中…' : '确认删除'}</Button>
        </div>
      </div> : <div className="form-actions flex flex-wrap items-center justify-end gap-2">
        {task && (!task.done || !task.version) && !task.schedule_only && <Button type="button" variant="ghost" className="mr-auto px-2 text-red-600 hover:bg-red-50"
          disabled={busy || draft.uploading} onClick={() => setConfirmDelete(true)}>删除任务</Button>}
        <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
        <Button disabled={blocked}>{busy ? '保存中…' : task ? '保存修改' : '创建任务'}</Button>
      </div>}
    </form>
  </Modal>
}
