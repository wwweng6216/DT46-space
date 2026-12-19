import { ArrowUpRight, ChevronRight, Pin, PinOff, Undo2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Button } from './components/ui/button'
import type { Today } from './tasks'
import { dueLabel, taskKey, taskStage, type Task } from './workspace'

export function PinButton({ task, toggle, busy }: { task: Task; toggle: (task: Task) => void; busy: boolean }) {
  const label = task.pinned ? '取消今日置顶' : '置顶到今天'
  return (
    <button className="daily-pin" title={label} aria-label={label + ' ' + task.title} aria-pressed={!!task.pinned}
      disabled={busy} onClick={() => toggle(task)}>
      {task.pinned ? <PinOff size={16} /> : <Pin size={16} />}
    </button>
  )
}

type Props = {
  data: Today
  submit: (task: Task) => void
  open: (task: Task) => void
  toggle: (task: Task) => void
  complete: (task: Task) => void
  busy: boolean
  expand?: () => void
}

export function TodayPanel({ data, submit, open, toggle, complete, busy, expand }: Props) {
  return (
    <section className="panel listing daily">
      <div className="section-head">
        <h2>{data.recommended ? '接下来可以做' : '今日任务'}</h2>
        <Link to="/tasks">全部任务 <ChevronRight size={15} /></Link>
      </div>
      {!data.items.length && <p className="py-7 text-center text-slate-500">今天没有待处理任务</p>}
      {data.items.map(task => (
        <article key={taskKey(task)} className="daily-row">
          <PinButton task={task} toggle={toggle} busy={busy} />
          <button className="daily-title" onClick={() => open(task)}>
            <strong>{task.title}</strong>
            <span className="daily-meta">
              {task.pinned && <span className="text-brand">已置顶</span>}
              <time className={task.due < data.date ? 'urgent' : ''} dateTime={task.due}>
                {task.due < data.date ? '逾期 · ' : ''}{dueLabel(task.due)}截止
              </time>
              <span>{task.group}</span>
              {task.priority === '高' && <span className="urgent">高优先级</span>}
              {taskStage(task) === 'doing' && !task.return_reason && <span>进行中</span>}
              {task.assigned_by && <span>来自 {task.assigned_by}</span>}
            </span>
            {task.return_reason && <span className="daily-reason"><Undo2 size={14} />退回 · {task.return_reason}</span>}
          </button>
          {task.sender_id ?
            <Button className="h-9 px-3" variant="outline" onClick={() => submit(task)}>
              {task.return_reason ? '重新提交' : '提交成果'}
            </Button> :
            <label className="daily-check"><input type="checkbox" disabled={busy} checked={false}
              aria-label={'标记完成 ' + task.title} onChange={() => complete(task)} />完成</label>}
        </article>
      ))}
      {data.more && (expand ?
        <Button variant="ghost" className="w-full" onClick={expand}>显示更多</Button> :
        <Link to="/tasks" className="block py-2 text-center text-brand">查看全部待办</Link>)}
      <div className="daily-follow">
        <Link to="/tasks?status=review">待我验收 <b>{data.review}</b></Link>
        <Link to="/tasks?status=waiting">等验收 <b>{data.waiting}</b></Link>
        <Link to="/tasks?status=following">我派出的 <b>{data.following}</b><ArrowUpRight size={14} /></Link>
      </div>
    </section>
  )
}
