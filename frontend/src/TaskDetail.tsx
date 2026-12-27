import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { Check, Download, Link2, Pencil } from 'lucide-react'
import { accessLost, api, errorMessage, taskDestination, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { eventTime, stages, taskStage, taskSummary, workflowActions, type Action, type Task, type Subtask } from './workspace'
import { entryOptions, type Entry } from './tasks'
import { downloadLegacyFile, TaskContent } from './TaskContent'
import { RemovalNotice, TaskComposer, useTaskDraft } from './TaskComposer'
import { TaskPeople } from './TaskPeople'

const labels = {
  start: '开始任务', comment: '评论', submit: '提交成果', approve: '验收通过', return: '退回修改', reopen: '重新打开',
}
const confirmations = {
  start: '已开始任务', submit: '已提交验收', approve: '验收通过', return: '已退回修改', reopen: '已重新打开',
}
export type BoardIntent = 'approve' | 'return' | 'reopen' | 'submit'
type Props = {
  intent?: BoardIntent
  task: Task
  userId: number
  members?: Profile[]
  close: () => void
  onTransition?: (message: string) => void
  edit?: (task: Task) => void
  locatedEntry?: string
}

type CommentAction = { kind: 'edit' | 'delete'; entry: Entry }

function CommentForm({ action, path, cancel, refresh, latest }: {
  action: CommentAction
  latest?: Entry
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
  const conflict = entry.revision !== latest?.revision
  const empty = !taskSummary(draft.text).trim() && !draft.files.length && (!entry.filename || removeFile)
  return <div className="mt-2 grid gap-2">
    {kind === 'delete' ? <p>确认删除这条评论？评论的全部附件（含回收站中的文件）将一并永久删除，无法恢复。</p> : <>
      <TaskComposer draft={draft} label="编辑评论" placeholder="修改评论或添加附件" autoFocus disabled={change.isPending} />
      {entry.filename && <label className="break-all">
        <input type="checkbox" checked={removeFile} disabled={busy} onChange={event => setRemoveFile(event.target.checked)} />
        {' '}移除附件 {entry.filename}
      </label>}
      <RemovalNotice original={entry.attachments} draft={draft} removedSingle={removeFile} />
      {draft.text.length > 40000 && <p role="alert">内容过长，请缩短评论。</p>}
    </>}
    {conflict && <p role="alert" className="text-sm text-amber-800">
      {latest ? '这条评论已更新。' : '这条评论已被删除。'}
      {kind === 'edit' ? '请先复制需要保留的内容，再取消编辑。' : '请取消后重新核对。'}
    </p>}
    {change.isError && !conflict && <p role="alert" className="text-red-600">{errorMessage(change.error)}</p>}
    <div className="flex justify-end gap-2">
      <Button type="button" variant="outline" disabled={busy} onClick={cancel}>取消</Button>
      <Button type="button" className={kind === 'delete' ? 'bg-red-600 hover:bg-red-700' : ''}
        disabled={busy || conflict || (kind === 'edit' && (empty || draft.text.length > 40000))} onClick={() => change.mutate()}>
        {kind === 'delete' ? '确认删除' : '保存修改'}
      </Button>
    </div>
  </div>
}

function CopyTaskLink({ ownerId, id }: { ownerId: number; id: string }) {
  const [state, setState] = useState<'ready' | 'copied' | 'manual'>('ready')
  const link = new URL(taskDestination(ownerId + '/' + id), location.origin).href
  useEffect(() => {
    if (state !== 'copied') return
    const timer = window.setTimeout(() => setState('ready'), 2500)
    return () => window.clearTimeout(timer)
  }, [state])
  async function copy() {
    try {
      await navigator.clipboard.writeText(link)
      setState('copied')
    } catch {
      setState('manual')
    }
  }
  if (state === 'manual') return (
    <label className="manual-task-link">请手动复制任务链接
      <input readOnly autoFocus value={link} onFocus={event => event.currentTarget.select()} />
    </label>
  )
  return <Button variant="ghost" className="px-2" onClick={copy} aria-live="polite">
    {state === 'copied' ? <><Check size={15} />已复制</> : <><Link2 size={15} />复制链接</>}
  </Button>
}

export function TaskDetail({ task: initial, userId, members = [], close, onTransition, edit, intent, locatedEntry }: Props) {
  const quick = !edit && (!intent || intent === 'submit')
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const [comment, setComment] = useState<CommentAction>()
  const [updated, setUpdated] = useState<Task>()
  const task = updated && (updated.version ?? 0) >= (initial.version ?? 0) ? updated : initial
  const draft = useTaskDraft()
  const [mentions, setMentions] = useState<number[]>([])
  const user = members.find(member => member.id === userId)
  const name = (id: number) => members.find(member => member.id === id)?.name ?? '#' + id
  const [requestId, setRequestId] = useState(() => crypto.randomUUID())
  const headers = { Authorization: 'Bearer ' + token }
  const base = '/tasks/' + (task.sender_id ?? userId) + '/' + task.id
  const path = base + '/entries'
  const options = entryOptions(userId, token, path)
  const key = options.queryKey
  const history = useQuery({
    ...options,
    enabled: !quick,
    refetchOnMount: false,
    refetchInterval: 15000,
  })
  const located = useRef<HTMLElement>(null)
  const found = history.data?.some(entry => entry.id === locatedEntry)
  useEffect(() => {
    if (found) located.current?.scrollIntoView({ block: 'center' })
  }, [found, locatedEntry])
  const download = useMutation({
    mutationFn: (entry: Entry) => downloadLegacyFile(path + '/' + entry.id + '/file', entry.filename!, token),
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
      if (kind !== 'comment') {
        onTransition?.(confirmations[kind] + ' · ' + task.title)
        close()
      }
    },
    onError() {
      void client.invalidateQueries({ queryKey: ['tasks', userId] })
    },
  })
  const reload = useMutation({
    mutationFn: async () => (await api.get<Task>(base, { headers })).data,
    async onSuccess(latest) {
      setUpdated(latest)
      send.reset()
      toggle.reset()
      await refresh()
    },
  })
  const conflict = [send.error, toggle.error].find(error => isAxiosError(error) && error.response?.status === 409)
  const stage = taskStage(task)
  const resubmitting = quick && !!task.return_reason
  const title = resubmitting ? '重新提交成果' : intent ? labels[intent] : quick ? '提交成果' : '任务详情'
  const actions = workflowActions(task, userId).filter(action => intent ? action === intent : !quick || action === 'submit')
  const hasContent = Boolean(draft.text.trim() || draft.files.length)
  const entries = history.data ?? []
  const latestComment = comment && entries.find(entry => entry.id === comment.entry.id)
  // 保持同一个编辑器挂载，远端删除评论时仍能复制本地草稿。
  const visibleEntries = comment && !latestComment ? [...entries, comment.entry] : entries
  const locked = send.isPending || toggle.isPending || reload.isPending || !!comment
  const busy = locked || !!conflict || draft.uploading || draft.text.length > 40000
  const subtasks = task.subtasks ?? []
  const completed = subtasks.filter(item => item.done).length
  const prompt = intent === 'return' ? '请说明需要修改的内容' : intent === 'approve' ? '验收意见（选填）'
    : intent === 'reopen' ? '重新打开的原因（选填）' : stage === 'review' && task.can_review
    ? '填写验收意见，退回时请说明原因'
    : actions.includes('submit') ? '填写成果说明或评论，可直接粘贴截图' : '写评论或添加附件'
  if (history.data === null || accessLost(reload.error)) {
    return <Modal title="任务详情" close={close}>
      <p role="alert">任务不存在或当前账号无权查看。</p>
    </Modal>
  }
  return (
    <Modal title={title} close={() => !send.isPending && !toggle.isPending && close()}>
      <div className="task-detail flex flex-wrap items-center gap-1">
        <span className={'mr-auto stage-label stage-' + (task.return_reason ? 'returned' : stage)}>
          {task.archived_at ? '已归档' : task.return_reason ? '待修改' : stages[stage]}
        </span>
        {!quick && !intent && <CopyTaskLink ownerId={task.sender_id ?? userId} id={task.id} />}
        {edit && task.can_manage && !task.archived_at && (
          <Button variant="ghost" className="px-2" disabled={locked || !!conflict || draft.uploading} onClick={() => edit(task)}>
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
            disabled={locked || !!conflict || stage === 'done' || stage === 'review' || item.assignee_id !== userId} />
          <span className={item.done ? 'line-through text-slate-500' : ''}>{item.title}</span>
          <span className="ml-auto shrink-0 text-slate-500">{name(item.assignee_id)}</span>
        </label>)}
        {completed < subtasks.length && task.assignee_id === userId &&
          <p className="mt-2 text-sm text-slate-500">全部子任务完成后自动进入待验收，负责人可补交成果。</p>}
        {toggle.isError && !conflict && <p role="alert" className="text-red-600">{errorMessage(toggle.error)}</p>}
      </section>}
      {quick && task.return_reason && <div className="return-note">
        <strong>退回意见</strong>
        <p>{taskSummary(task.return_reason)}</p>
      </div>}
      {!quick && <section className="task-history">
        <h3 className="font-semibold">协作记录</h3>
        {history.isLoading && <p role="status">加载中…</p>}
        {history.isError && <p role="alert">
          {history.data ? '刷新失败，当前显示上次加载的协作记录。' : errorMessage(history.error)}
          <button className="ml-2 text-brand" disabled={history.isFetching} onClick={() => history.refetch()}>重试</button>
        </p>}
        {history.isSuccess && !visibleEntries.length && <p>暂无记录</p>}
        {visibleEntries.map((entry) => (
          <article key={entry.id} ref={entry.id === locatedEntry ? located : undefined}
            data-located={entry.id === locatedEntry || undefined}>
            <div className="flex flex-wrap items-center gap-2">
              <strong>{entry.author}</strong>
              <span className="text-brand">{labels[entry.kind]}</span>
              {entry.revision > 1 && <span className="text-slate-500">已编辑</span>}
              <time className="ml-auto">{eventTime.format(entry.time)}</time>
            </div>
            {!(comment?.entry.id === entry.id && comment.kind === 'edit') &&
              <TaskContent text={entry.text} files={entry.attachments} />}
            {entry.filename && (
              <button className="mt-2 flex max-w-full items-center gap-2 text-brand"
                disabled={download.isPending} onClick={() => download.mutate(entry)}>
                <Download size={15} className="shrink-0" /><span className="truncate">{entry.filename}</span>
              </button>
            )}
            {comment?.entry.id === entry.id ?
              <CommentForm action={comment} latest={latestComment} path={path} cancel={() => setComment(undefined)} refresh={refresh} /> :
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
        <>
          <p className="mt-4 text-sm text-slate-500">已于 {new Date(task.archived_at * 1000).toLocaleDateString('zh-CN')} 归档，恢复后可继续协作。</p>
          {hasContent && <div className="mt-3"><p>未发送的草稿</p><TaskContent text={draft.text} files={draft.files} /></div>}
        </>
      ) : <>
        <div className="my-3 grid gap-2">
          <TaskComposer key={requestId} draft={draft} label={quick ? '成果说明' : '协作说明'}
            autoFocus={quick} placeholder={prompt} disabled={locked} />
          {!quick && !intent && user && <fieldset disabled={locked}>
            <TaskPeople user={user} roster={members} label="@ 提醒" selected={mentions} onChange={setMentions} />
          </fieldset>}
          {draft.text.length > 40000 && <p role="alert">内容过长，请缩短说明。</p>}
        </div>
        {conflict && <div className="mb-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950" role="alert">
          <p>{errorMessage(conflict)}</p>
          <button className="mt-1 text-brand" disabled={locked || draft.uploading} onClick={() => reload.mutate()}>
            {reload.isPending ? '正在更新…' : '更新任务并保留输入'}
          </button>
          {reload.isError && <p>{errorMessage(reload.error)}</p>}
        </div>}
        {reload.isSuccess && (intent || quick) && !actions.length &&
          <p role="status" className="mb-3 text-sm text-amber-800">当前任务已无法执行此操作，请复制需要保留的内容后关闭。</p>}
        {send.isError && !conflict && <p role="alert" className="mb-3 text-red-600">{errorMessage(send.error)}</p>}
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
