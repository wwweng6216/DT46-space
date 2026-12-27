import { ArchiveRestore, ArrowLeft, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { errorMessage } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { taskGroupScope, type GroupRow } from './groups'
import { useTaskArchive, useTaskPages, useTaskSearchTerm } from './tasks'
import { taskKey, type Task } from './workspace'

type Props = {
  userId: number
  groups: GroupRow[]
  open: (ownerId: number, id: string) => void
}

export function TaskArchive({ userId, groups, open }: Props) {
  const [params, setParams] = useSearchParams()
  const group = params.get('group') ?? ''
  const back = new URLSearchParams(params)
  back.delete('archive')
  const [query, setQuery] = useState('')
  const [deleting, setDeleting] = useState<Task>()
  const archive = useTaskArchive(userId)
  const selected = group ? [...new Set([group, ...taskGroupScope(groups, group)])] : []
  const settled = useTaskSearchTerm(query)
  const term = query.trim() ? settled : ''
  const list = useTaskPages(userId, term !== undefined, 'archived', selected, term, 'team')
  const items = term === undefined ? [] : list.data?.pages.flatMap(page => page.items) ?? []
  const extraGroups = list.data?.pages[0].groups.filter(name => !groups.some(row => row.name === name)) ?? []

  function change(task: Task, action: 'restore' | 'delete') {
    if (!task.version) return
    archive.mutate({ action, id: task.id, owner_id: task.sender_id ?? userId, version: task.version, title: task.title })
    setDeleting(undefined)
  }

  return <section className="board">
    <div className="board-toolbar">
      <Link className="archive-link" to={'/board?' + back}><ArrowLeft size={16} />返回看板</Link>
      <select aria-label="归档小组" value={group} onChange={event => {
        const next = new URLSearchParams(params)
        if (event.target.value) next.set('group', event.target.value)
        else next.delete('group')
        setParams(next)
      }}>
        <option value="">全部小组</option>
        {groups.map(row => <option key={row.id} value={row.name}>{row.path}</option>)}
        {extraGroups.map(name => <option key={name}>{name}</option>)}
      </select>
    </div>
    <div className="panel listing">
      <div className="archive-head">
        <h2>已归档</h2>
        <input type="search" value={query} aria-label="搜索已归档任务" maxLength={200}
          placeholder="搜索已归档任务" onChange={event => setQuery(event.target.value)} />
      </div>
      {archive.isSuccess && <p role="status" className="archive-feedback">
        {archive.variables.action === 'delete' ? '已永久删除' : '已恢复到「已完成」'} · {archive.variables.title}
      </p>}
      {archive.isError && <p role="alert">{errorMessage(archive.error)}</p>}
      {term !== undefined && list.isError && <p role="alert">{errorMessage(list.error)}</p>}
      {(term === undefined || list.isLoading) && <p role="status">正在加载归档…</p>}
      {term !== undefined && list.isSuccess && !items.length && <p className="py-10 text-center text-sm text-slate-500">
        {query || group ? '没有符合条件的归档任务' : '暂无已归档任务'}
      </p>}
      {items.map(task => (
        <div key={taskKey(task)} className="archive-row">
          <button className="min-w-0 flex-1 text-left" onClick={() => open(task.sender_id ?? userId, task.id)}>
            <strong className="block break-all">{task.title}</strong>
            <span>{task.group} · {task.assignee_name} · {task.archived_at &&
              new Date(task.archived_at * 1000).toLocaleDateString('zh-CN')} 归档</span>
          </button>
          {task.can_manage && !task.schedule_only && <div className="flex items-center gap-2">
            <Button variant="outline" disabled={archive.isPending} onClick={() => change(task, 'restore')}>
              <ArchiveRestore size={15} />恢复
            </Button>
            <Button variant="ghost" className="text-red-600" disabled={archive.isPending} onClick={() => setDeleting(task)}>
              <Trash2 size={15} />永久删除
            </Button>
          </div>}
        </div>
      ))}
      {term !== undefined && list.hasNextPage && <Button variant="ghost" disabled={list.isFetchingNextPage}
        onClick={() => list.fetchNextPage()}>加载更多</Button>}
    </div>
    {deleting && <Modal title="永久删除归档任务？" close={() => setDeleting(undefined)}>
      <strong className="block break-all">{deleting.title}</strong>
      <p className="my-4 text-sm">任务成果、评论和全部附件（含回收站中的文件）将永久删除，全队都无法恢复。</p>
      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={() => setDeleting(undefined)}>取消</Button>
        <Button className="bg-red-600 text-white hover:bg-red-700" onClick={() => change(deleting, 'delete')}>确认永久删除</Button>
      </div>
    </Modal>}
  </section>
}
