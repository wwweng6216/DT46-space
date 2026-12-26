import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, Pencil } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { stages, taskStage, taskSummary, workflowActions, type Action, type Task, type TaskAttachment, type Subtask } from './workspace'
import { TaskContent } from './TaskContent'
import { TaskRichEditor, useTaskDraft } from './TaskRichEditor'
import { TaskPeople } from './TaskPeople'

type Entry = {
  attachments?: TaskAttachment[]
  id: string
  kind: Action
  author: string
  mine: boolean
  revision: number
  time: number
  text: string
  filename?: string
}
const labels = {
  start: '开始任务', comment: '评论', submit: '提交成果', approve: '验收通过', return: '退回修改', reopen: '重新打开',
}
export type BoardIntent = 'approve' | 'return' | 'reopen' | 'submit'
type Props = { intent?: BoardIntent; task: Task; userId: number; members?: Profile[]; close: () => void; edit?: (task: Task) => void }

type CommentAction = { kind: 'edit' | 'delete'; entry: Entry }

function CommentForm({ action, path, cancel, refresh }: {
  action: CommentAction
  path: string
  cancel: () => void
  refresh: () => Promise<void>
}) {
  const { entry, kind } = action
  const token = useAuth(state => state.token)
  const draft = useTaskDraft(entry.text, entry.attachments)
  const [removeFile, setRemoveFile] = useState(false)
  const change = useMutation({
    async mutationFn() {
      const url = path + '/' + entry.id
      const headers = { Authorization: 'Bearer ' + token }
      if (kind === 'delete') {
        await api.delete(url, { headers, params: { revision: entry.revision } })
      } else {
        await api.put(url, {
          revision: entry.revision, text: draft.text, remove_file: removeFile,
          attachment_ids: draft.files.map(file => file.id),
        }, { headers })
      }
    },
    onSuccess: cancel,
    onSettled: refresh,
  })
  const busy = change.isPending || draft.uploading
  const empty = !taskSummary(draft.text).trim() && !draft.files.length && (!entry.filename || removeFile)
  return <div className="mt-2 grid gap-2">
    {kind === 'delete' ? <p>删除这条评论及其附件？删除后无法恢复。</p> : <>
      <TaskRichEditor draft={draft} label="编辑评论" placeholder="修改评论或添加附件" autoFocus disabled={change.isPending} />
      {entry.filename && <label className="break-all">
        <input type="checkbox" checked={removeFile} disabled={busy} onChange={event => setRemoveFile(event.target.checked)} />
        {' '}移除附件 {entry.filename}
      </label>}
      {draft.text.length > 40000 && <p role="alert">内容过长，请缩短评论。</p>}
    </>}
    {change.isError && <p role="alert" className="text-red-600">{errorMessage(change.error)}</p>}
    <div className="flex justify-end gap-2">
      <Button type="button" variant="outline" disabled={busy} onClick={cancel}>取消</Button>
      <Button type="button" className={kind === 'delete' ? 'bg-red-600 hover:bg-red-700' : ''}
        disabled={busy || (kind === 'edit' && (empty || draft.text.length > 40000))} onClick={() => change.mutate()}>
        {kind === 'delete' ? '确认删除' : '保存修改'}
      </Button>
    </div>
  </div>
}

export function TaskDetail({ task: initial, userId, members = [], close, edit, intent }: Props) {
  const quick = !edit && (!intent || intent === 'submit')
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const [comment, setComment] = useState<CommentAction>()
  const [updated, setUpdated] = useState<Task>()
  const task = updated && (updated.version ?? 0) > (initial.version ?? 0) ? updated : initial
  const draft = useTaskDraft()
  const [mentions, setMentions] = useState<number[]>([])
  const user = members.find(member => member.id === userId)
  const name = (id: number) => members.find(member => member.id === id)?.name ?? '#' + id
  const [requestId, setRequestId] = useState(() => crypto.randomUUID())
  const headers = { Authorization: 'Bearer ' + token }
  const base = '/tasks/' + (task.sender_id ?? userId) + '/' + task.id
  const path = base + '/entries'
  const key = ['entries', userId, path]
  const history = useQuery({
    enabled: !quick,
    queryKey: key,
    staleTime: 0,
    refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<Entry[]>(path, { headers, signal })).data,
  })
  const download = useMutation({
    async mutationFn(entry: Entry) {
      const result = await api.get(path + '/' + entry.id + '/file', { headers, responseType: 'blob' })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(result.data)
      link.download = entry.filename!
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    },
  })
  async function refresh() {
    await Promise.all([
      client.invalidateQueries({ queryKey: key }),
      client.invalidateQueries({ queryKey: ['tasks', userId] }),
      client.invalidateQueries({ queryKey: ['board', userId] }),
      client.invalidateQueries({ queryKey: ['feed', userId] }),
      client.invalidateQueries({ queryKey: ['research', userId] }),
      client.invalidateQueries({ queryKey: ['portfolio', userId] }),
    ])
  }
  const toggle = useMutation({
    async mutationFn(item: Subtask) {
      return (await api.patch<Task>(base + '/subtasks/' + item.id, {
        version: task.version, done: !item.done,
      }, { headers })).data
    },
    onSuccess: setUpdated,
    onSettled: refresh,
  })
  const send = useMutation({
    async mutationFn(kind: Action) {
      const data = new FormData()
      data.set('kind', kind)
      data.set('version', String(task.version))
      data.set('request_id', requestId)
      data.set('text', draft.text)
      for (const file of draft.files) data.append('attachment_ids', file.id)
      if (kind === 'comment') {
        for (const id of mentions) data.append('mention_ids', String(id))
      }
      await api.post(path, data, { headers, timeout: 90000 })
    },
    async onSuccess(_, kind) {
      draft.setDraft({ text: '', files: [] })
      setMentions([])
      setRequestId(crypto.randomUUID())
      await refresh()
      if (kind !== 'comment') close()
    },
    onError() {
      void client.invalidateQueries({ queryKey: ['tasks', userId] })
    },
  })
  const stage = taskStage(task)
  const actions = workflowActions(task, userId).filter(action => intent ? action === intent : !quick || action === 'submit')
  const hasContent = Boolean(draft.text.trim() || draft.files.length)
  const activeComment = !task.archived_at && history.data?.some(entry => entry.id === comment?.entry.id)
    ? comment : undefined
  const locked = send.isPending || toggle.isPending || !!activeComment
  const busy = locked || draft.uploading || draft.text.length > 40000
  const subtasks = task.subtasks ?? []
  const completed = subtasks.filter(item => item.done).length
  const prompt = intent === 'return' ? '请说明需要修改的内容' : intent === 'approve' ? '验收意见（选填）'
    : intent === 'reopen' ? '重新打开的原因（选填）' : stage === 'review' && task.can_review
    ? '填写验收意见，退回时请说明原因'
    : actions.includes('submit') ? '填写成果说明或评论，可直接粘贴截图' : '写评论或添加附件'
  return (
    <Modal title={intent ? labels[intent] : quick ? '提交成果' : '任务详情'} close={() => !send.isPending && !toggle.isPending && close()}>
      <div className="task-detail flex items-center justify-between gap-2">
        <span className={'stage-label stage-' + stage}>{task.archived_at ? '已归档' : stages[stage]}</span>
        {edit && task.can_manage && !task.archived_at && (
          <Button variant="ghost" className="h-8 px-2" disabled={locked || draft.uploading} onClick={() => edit(task)}>
            <Pencil size={14} /> 编辑任务
          </Button>
        )}
      </div>
      <h3 className="mt-3 text-lg font-semibold break-all">{task.title}</h3>
      <p className="mt-2 text-sm text-slate-500">{task.group} · {task.priority}优先级 · 截止 {task.due}</p>
      <p className="mt-1 text-sm text-slate-500">
        发起人 {task.assigned_by ?? '我'} · 负责人 {task.assignee_name ?? name(task.assignee_id ?? userId)} · 团队公开
      </p>
      {!!task.executor_ids?.length && <p className="mt-1 text-sm text-slate-500">执行人 {task.executor_ids.map(name).join('、')}</p>}
      <TaskContent text={task.description} files={task.attachments} />
      {subtasks.length > 0 && <section className="my-4">
        <div className="mb-2 flex items-center gap-3 text-sm">
          <strong>子任务</strong><progress aria-label="子任务进度" value={completed} max={subtasks.length} />
          {completed}/{subtasks.length} · {Math.round(completed * 100 / subtasks.length)}%
        </div>
        {subtasks.map(item => <label className="people-choice" key={item.id}>
          <input type="checkbox" checked={item.done} onChange={() => toggle.mutate(item)}
            disabled={locked || stage === 'done' || stage === 'review' || item.assignee_id !== userId} />
          <span className={item.done ? 'line-through text-slate-500' : ''}>{item.title}</span>
          <span className="ml-auto shrink-0 text-slate-500">{name(item.assignee_id)}</span>
        </label>)}
        {completed < subtasks.length && task.assignee_id === userId &&
          <p className="mt-2 text-sm text-slate-500">全部子任务完成后自动进入待验收，负责人可补交成果。</p>}
        {toggle.isError && <p role="alert" className="text-red-600">{errorMessage(toggle.error)}</p>}
      </section>}
      {quick && task.return_reason && <p>{taskSummary(task.return_reason)}</p>}
      {!quick && <section className="task-history">
        <h3 className="font-semibold">协作记录</h3>
        {history.isLoading && <p role="status">加载中…</p>}
        {history.isError && <p role="alert">{errorMessage(history.error)}</p>}
        {history.data?.length === 0 && <p>暂无记录</p>}
        {!history.isError && history.data?.map((entry) => (
          <article key={entry.id}>
            <div className="flex flex-wrap items-center gap-2">
              <strong>{entry.author}</strong>
              <span className="text-brand">{labels[entry.kind]}</span>
              {entry.revision > 1 && <span className="text-slate-500">已编辑</span>}
              <time className="ml-auto">{new Date(entry.time).toLocaleString('zh-CN', {
                month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
              })}</time>
            </div>
            {!(activeComment?.entry.id === entry.id && activeComment.kind === 'edit') &&
              <TaskContent text={entry.text} files={entry.attachments} />}
            {entry.filename && (
              <button className="mt-2 flex max-w-full items-center gap-2 text-brand"
                disabled={download.isPending} onClick={() => download.mutate(entry)}>
                <Download size={15} className="shrink-0" /><span className="truncate">{entry.filename}</span>
              </button>
            )}
            {activeComment?.entry.id === entry.id ?
              <CommentForm action={activeComment} path={path} cancel={() => setComment(undefined)} refresh={refresh} /> :
              entry.kind === 'comment' && entry.mine && entry.revision > 0 && !task.archived_at &&
              <div className="mt-1 flex justify-end gap-3">
                <button type="button" className="px-1 py-2 text-brand" disabled={locked}
                  onClick={() => setComment({ kind: 'edit', entry })}>编辑</button>
                <button type="button" className="px-1 py-2 text-red-600" disabled={locked}
                  onClick={() => setComment({ kind: 'delete', entry })}>删除</button>
              </div>}
          </article>
        ))}
        {download.isError && <p role="alert">下载失败，请刷新任务后重试。</p>}
      </section>}
      {task.archived_at ? (
        <p className="mt-4 text-sm text-slate-500">已于 {new Date(task.archived_at * 1000).toLocaleDateString('zh-CN')} 归档，恢复后可继续协作。</p>
      ) : <>
        <div className="my-3 grid gap-2">
          <TaskRichEditor key={requestId} draft={draft} label={quick ? '成果说明' : '协作说明'}
            autoFocus={quick} placeholder={prompt} disabled={locked} />
          {!quick && !intent && user && <fieldset disabled={locked}>
            <TaskPeople user={user} roster={members} label="@ 提醒" selected={mentions} onChange={setMentions} />
          </fieldset>}
          {draft.text.length > 40000 && <p role="alert">内容过长，请缩短说明。</p>}
        </div>
        {send.isError && <p role="alert" className="mb-3 text-red-600">{errorMessage(send.error)}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          {quick || intent ? <Button variant="outline" disabled={send.isPending} onClick={close}>取消</Button> :
            <Button variant={actions.length ? 'outline' : 'default'} disabled={busy || !hasContent}
              onClick={() => send.mutate('comment')}>发送评论</Button>}
          {actions.map((action) => (
            <Button key={action} variant={action === 'return' || action === 'start' ? 'outline' : 'default'}
              disabled={busy || (action === 'approve' && !history.isSuccess) || !!mentions.length || (['submit', 'return'].includes(action) && !hasContent)}
              onClick={() => send.mutate(action)}>
              {action === 'submit' ? (stage === 'review' ? '补交成果' : '提交验收') : labels[action]}
            </Button>
          ))}
        </div>
      </>}
    </Modal>
  )
}
