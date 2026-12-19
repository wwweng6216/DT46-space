import { Link } from 'react-router-dom'
import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, Paperclip, Pencil, X } from 'lucide-react'
import { api, errorMessage, useAuth } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { stages, taskStage, workflowActions, type Action, type Task } from './workspace'

type Entry = {
  id: string
  kind: Action
  author: string
  time: number
  text: string
  filename?: string
}
const labels = {
  start: '开始任务', comment: '评论', submit: '提交成果', approve: '验收通过', return: '退回修改', reopen: '重新打开',
}
type Props = { task: Task; userId: number; close: () => void; edit?: () => void }

export function TaskDetail({ task, userId, close, edit }: Props) {
  const quick = !edit
  const token = useAuth((state) => state.token)
  const client = useQueryClient()
  const [text, setText] = useState('')
  const [file, setFile] = useState<File>()
  const [dragOver, setDragOver] = useState(false)
  const [uploadError, setUploadError] = useState('')
  function chooseFile(files: FileList | null) {
    setDragOver(false)
    if (!files?.length) return
    if (files.length > 1 || !files[0].size || files[0].size > 8 * 1024 * 1024) {
      setUploadError(files.length > 1 ? '一次只能添加一个附件。' : '请选择非空且不超过 8 MB 的文件。')
      return
    }
    setUploadError('')
    setFile(files[0])
  }
  const upload = useRef<HTMLInputElement>(null)
  const [requestId, setRequestId] = useState(() => crypto.randomUUID())
  const headers = { Authorization: 'Bearer ' + token }
  const path = '/tasks/' + (task.sender_id ?? userId) + '/' + task.id + '/entries'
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
  const send = useMutation({
    async mutationFn(kind: Action) {
      const data = new FormData()
      data.set('kind', kind)
      data.set('version', String(task.version))
      data.set('request_id', requestId)
      data.set('text', text.trim())
      if (file) data.set('file', file)
      await api.post(path, data, { headers, timeout: 90000 })
    },
    async onSuccess(_, kind) {
      setText('')
      setFile(undefined)
      setRequestId(crypto.randomUUID())
      await Promise.all([
        client.invalidateQueries({ queryKey: key }),
        client.invalidateQueries({ queryKey: ['tasks', userId] }),
        client.invalidateQueries({ queryKey: ['board', userId] }),
        client.invalidateQueries({ queryKey: ['requests', userId] }),
        client.invalidateQueries({ queryKey: ['feed', userId] }),
        client.invalidateQueries({ queryKey: ['research', userId] }),
        client.invalidateQueries({ queryKey: ['portfolio', userId] }),
      ])
      if (kind !== 'comment') close()
    },
    onError() {
      void client.invalidateQueries({ queryKey: ['tasks', userId] })
    },
  })
  const stage = taskStage(task)
  const actions = workflowActions(task).filter(action => !quick || action === 'submit')
  const hasContent = Boolean(text.trim() || file)
  const busy = send.isPending || (!quick && (history.isLoading || history.isError)) || !!uploadError
  const prompt = stage === 'review' && task.assignee_id
    ? '填写验收意见，退回时请说明原因'
    : actions.includes('submit') ? '写一句成果说明、粘贴链接或添加附件' : '写评论或添加附件'
  return (
    <Modal title={quick ? '提交成果' : '任务详情'} close={() => !send.isPending && close()}>
      {!quick && <div className="flex items-center justify-between gap-2">
        <span className={'stage-label stage-' + stage}>{stages[stage]}</span>
        {!task.request_id && (task.can_manage ?? !task.sender_id) && (
          <Button variant="ghost" className="h-8 px-2" disabled={send.isPending} onClick={edit}>
            <Pencil size={14} /> 编辑任务
          </Button>
        )}
      </div>}
      <h3 className="mt-3 text-lg font-semibold break-all">{task.title}</h3>
      <p className="mt-2 text-sm text-slate-500">{task.group} · {task.priority}优先级 · 截止 {task.due}</p>
      <p className="mt-1 text-sm text-slate-500">
        {task.sender_id && '来自 ' + task.assigned_by + ' · '}负责人 {task.assignee_name ?? '本人'}
        {task.shared && ' · 小组可见任务卡片'}
      </p>
      {task.request_id && (
        <Link className="mt-3 inline-block text-sm text-brand" onClick={close}
          to={'/tasks?view=requests&request=' + task.request_id}>查看跨组需求与统一验收 →</Link>
      )}
      {quick && task.return_reason && <p className="mt-2 break-all text-red-600">退回原因 · {task.return_reason}</p>}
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
              <time className="ml-auto">{new Date(entry.time).toLocaleString('zh-CN', {
                month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
              })}</time>
            </div>
            {entry.text && <p className="mt-1 whitespace-pre-wrap">{entry.text}</p>}
            {entry.filename && (
              <button className="mt-2 flex max-w-full items-center gap-2 text-brand"
                disabled={download.isPending} onClick={() => download.mutate(entry)}>
                <Download size={15} className="shrink-0" /><span className="truncate">{entry.filename}</span>
              </button>
            )}
          </article>
        ))}
        {download.isError && <p role="alert">下载失败，请刷新任务后重试。</p>}
      </section>}
      <textarea autoFocus={quick} aria-label={quick ? '成果说明' : '协作说明'} className="task-note mt-3" placeholder={prompt} maxLength={4000}
        rows={3} disabled={send.isPending} value={text} onChange={(event) => setText(event.target.value)} />
      <div className="attachment-target" data-active={dragOver || undefined}
        onDragOver={event => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          if (!send.isPending) setDragOver(true)
        }}
        onDragLeave={event => {
          if (event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) return
          setDragOver(false)
        }}
        onDrop={event => {
          event.preventDefault()
          if (!send.isPending) chooseFile(event.dataTransfer.files)
        }}>
        <input ref={upload} type="file" hidden disabled={send.isPending} onChange={(event) => {
          chooseFile(event.target.files)
          event.target.value = ''
        }} />
        <Button className="min-w-0 shrink px-1" variant="ghost" disabled={send.isPending}
          onClick={() => upload.current?.click()}>
          <Paperclip size={16} className="shrink-0" />
          <span className="truncate">{dragOver ? '松开添加附件' : file?.name ?? <>添加附件<span className="drag-hint">或拖到这里</span> · 8 MB 以内</>}</span>
        </Button>
        {file && <Button variant="ghost" size="icon" aria-label="移除附件" disabled={send.isPending}
          onClick={() => setFile(undefined)}><X size={16} /></Button>}
      </div>
      {uploadError && <p role="alert" className="mb-3 text-red-600">{uploadError}
        <button className="ml-2 text-brand" onClick={() => setUploadError('')}>取消添加</button>
      </p>}
      {send.isError && <p role="alert" className="mb-3 text-red-600">{errorMessage(send.error)}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        {quick ? <Button variant="outline" disabled={send.isPending} onClick={close}>取消</Button> :
          <Button variant={actions.length ? 'outline' : 'default'} disabled={busy || !hasContent}
            onClick={() => send.mutate('comment')}>发送评论</Button>}
        {actions.map((action) => (
          <Button key={action} variant={action === 'return' || action === 'start' ? 'outline' : 'default'}
            disabled={busy || (['submit', 'return'].includes(action) && !hasContent)}
            onClick={() => send.mutate(action)}>
            {action === 'submit' ? task.sender_id ? '提交验收' : '提交并完成' : labels[action]}
          </Button>
        ))}
      </div>
    </Modal>
  )
}
