import { ChevronRight, ClipboardCheck, Clock3, Pin, Send, Undo2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Button } from './components/ui/button'
import type { Today } from './tasks'
import { dueLabel, taskKey, taskStage, taskSummary, workflowActions, type Task } from './workspace'

export const followFilters = [
  { value: 'returned', label: '待我修改', empty: '目前没有需要你修改的任务', Icon: Undo2 },
  { value: 'waiting', label: '等待验收', empty: '目前没有等待验收的成果', Icon: Clock3 },
  { value: 'following', label: '我派出的', empty: '目前没有需要跟进的派出任务', Icon: Send },
] as const

const followLinks = [{ value: 'review', label: '待我验收', Icon: ClipboardCheck }, ...followFilters] as const

export function PinButton({ task, toggle, busy }: { task: Task; toggle: (task: Task) => void; busy: boolean }) {
  const label = task.pinned ? '取消今日置顶' : '置顶到今天'
  return (
    <button className="daily-pin" title={label} aria-label={label + ' ' + task.title} aria-pressed={!!task.pinned}
      disabled={busy} onClick={() => toggle(task)}>
      <Pin size={16} fill={task.pinned ? 'currentColor' : 'none'} />
    </button>
  )
}

type Props = {
  data: Today
  submit: (task: Task) => void
  open: (task: Task) => void
  openReview: (ownerId: number, id: string) => void
  toggle: (task: Task) => void
  userId: number
  busy: boolean
  expand?: () => void
}

export function TodayPanel({ data, submit, open, openReview, toggle, userId, busy, expand }: Props) {
  const reviews = data.review_items ?? []
  return (
    <section className="panel listing daily">
      <div className="section-head">
        <h2>{data.recommended && !reviews.length ? '接下来可以做' : '今日任务'}</h2>
        <Link to="/tasks">全部任务 <ChevronRight size={15} /></Link>
      </div>
      <div className="daily-follow" role="group" aria-label="任务跟进">
        {followLinks.map(({ value, label, Icon }) => (
          <Link key={value} to={value === 'review' ? '/tasks?scope=review' : '/tasks?status=' + value}
            data-attention={data[value] > 0 && (value === 'review' || value === 'returned') ? value : undefined}>
            <Icon size={16} />
            <span>{label}</span>
            <b>{data[value] ?? '—'}</b>
          </Link>
        ))}
      </div>
      {reviews.map(item => (
        <button key={item.owner_id + '/' + item.id} className="daily-review" onClick={() => openReview(item.owner_id, item.id)}>
          <span className="daily-title">
            <strong>{item.title}</strong>
            <span className="daily-meta">
              {item.assignee_name && <span>负责人 {item.assignee_name}</span>}
              <span>{item.group}</span>
              <time dateTime={item.due} className={item.due < data.date ? 'urgent' : ''}>
                {item.due < data.date && '逾期 · '}{dueLabel(item.due)}截止
              </time>
            </span>
          </span>
          <span>查看成果 <ChevronRight size={15} /></span>
        </button>
      ))}
      {reviews.length > 0 && data.review > reviews.length &&
        <Link className="review-more" to="/tasks?scope=review">查看全部 {data.review} 项待验收任务 <ChevronRight size={15} /></Link>}
      {!data.items.length && !reviews.length && (
        <div className="daily-empty">
          {data.review > 0 ?
            <Link to="/tasks?scope=review">查看待验收的 {data.review} 项成果 <ChevronRight size={16} /></Link> :
            <p>今天没有需要你提交的任务</p>}
        </div>
      )}
      {reviews.length > 0 && data.recommended && <h3 className="daily-next">接下来可以做</h3>}
      {data.items.map(task => (
        <article key={taskKey(task)} className="daily-row">
          <PinButton task={task} toggle={toggle} busy={busy} />
          <button className="daily-title" onClick={() => open(task)}>
            <strong>{task.title}</strong>
            <span className="daily-meta">
              <time className={task.due < data.date ? 'urgent' : ''} dateTime={task.due}>
                {task.due < data.date ? '逾期 · ' : ''}{dueLabel(task.due)}截止
              </time>
              <span>{task.group}</span>
              {task.priority === '高' && <span className="daily-high">高优先级</span>}
              {taskStage(task) === 'doing' && !task.return_reason && <span>进行中</span>}
              {task.assigned_by && <span>来自 {task.assigned_by}</span>}
            </span>
            {task.return_reason && <span className="daily-reason"><Undo2 size={14} />退回 · {taskSummary(task.return_reason)}</span>}
          </button>
          {workflowActions(task, userId).includes('submit') ?
            <Button className="h-9 px-3" variant="outline" onClick={() => submit(task)}>
              {task.return_reason ? '重新提交' : '提交成果'}
            </Button> :
            <Button variant="outline" onClick={() => open(task)}>查看任务</Button>}
        </article>
      ))}
      {data.more && (expand ?
        <Button variant="ghost" className="w-full" onClick={expand}>显示更多</Button> :
        <Link to="/tasks" className="block py-2 text-center text-brand">查看全部待办</Link>)}
    </section>
  )
}
