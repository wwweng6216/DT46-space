import { CalendarDays, Flag, Undo2 } from 'lucide-react'
import { Button } from './components/ui/button'
import { PinButton } from './Today'
import { day, dueLabel, stages, taskStage, taskSummary, workflowActions, type Task } from './workspace'

type Props = {
  task: Task
  userId: number
  busy: boolean
  pinning: boolean
  open: (task: Task) => void
  save: (task: Task) => void
  toggle?: (task: Task) => void
  submit: (task: Task) => void
}

export function TaskRow({ task, userId, busy, pinning, open, save, toggle, submit }: Props) {
  const stage = taskStage(task)
  const overdue = !task.done && task.due < day()
  const responsible = task.assignee_id === userId
  const canPin = !task.done && stage !== 'review' && (responsible || task.executor_ids?.includes(userId))
  const canResubmit = task.return_reason && workflowActions(task, userId).includes('submit')
  const subtasks = task.subtasks ?? []
  return (
    <div className="task">
      {!task.sender_id && !task.assignee_id && (
        <input type="checkbox" checked={task.done} disabled={busy}
          aria-label={(task.done ? '重新打开任务 ' : '标记完成 ') + task.title}
          onChange={() => save({ ...task, done: !task.done })} />
      )}
      <button className="task-main" disabled={busy} onClick={() => open(task)}>
        <span className={'stage-label stage-' + (task.return_reason ? 'returned' : stage)}>
          {task.return_reason ? '待修改' : stages[stage]}
        </span>
        <span className="task-copy">
          <strong className={task.done ? 'line-through' : undefined}>{task.title}</strong>
          <span className="task-meta">
            <span>{task.group}</span>
            {task.assigned_by && <span>来自 {task.assigned_by}</span>}
            {task.assignee_name && !responsible && <span>负责人 {task.assignee_name}</span>}
            {subtasks.length > 0 && <span className="text-brand">
              子任务 {subtasks.filter(sub => sub.done).length}/{subtasks.length}
            </span>}
          </span>
          {task.return_reason && <span className="daily-reason"><Undo2 size={14} />{taskSummary(task.return_reason)}</span>}
        </span>
        <span className={'task-priority priority-' + task.priority} aria-label={task.priority + '优先级'}>
          <Flag size={14} className="flag" /><span>{task.priority}</span>
        </span>
        <time dateTime={task.due} title={task.due} className={overdue ? 'urgent' : ''}>
          <CalendarDays size={14} />
          {overdue && '逾期 · '}{dueLabel(task.due)}
        </time>
      </button>
      {canResubmit && <Button className="task-resubmit" variant="outline" disabled={busy}
        onClick={() => submit(task)}>重新提交</Button>}
      {toggle && canPin && <PinButton task={task} toggle={toggle} busy={pinning} />}
    </div>
  )
}
