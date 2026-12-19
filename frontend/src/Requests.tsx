import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import axios from 'axios'
import { CalendarDays, Download, Flag, List, Network, Paperclip, Plus } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { filterRoster, flattenGroups, type GroupRow } from './groups'
import { day, priorities, stages, type Stage } from './workspace'

const statuses = { pending: '待接单', doing: '执行中', review: '待统一验收', done: '已验收' }
const responses = { pending: '待接单', proposed: '协商中', rejected: '已拒绝', accepted: '已接单' }
const actions = {
  accept: '接单并分配', propose: '协商日期', reject: '拒绝需求',
  confirm: '同意日期', revise: '修改并重发', approve: '统一验收',
}
type Action = keyof typeof actions
type Part = {
  target_id: string
  target_name: string
  due: string
  status: keyof typeof responses
  proposed_due: string | null
  reason: string | null
  task_id: string | null
  stage: Stage | null
  assignee_name: string | null
  can_respond: boolean
  can_revise: boolean
  can_open_task: boolean
}
type WorkRequest = {
  id: string
  version: number
  title: string
  description: string
  priority: string
  due: string
  origin_name: string
  requester_id: number
  requester_name: string
  filename: string | null
  status: keyof typeof statuses
  can_approve: boolean
  parts: Part[]
  history?: {
    kind: Action
    actor_name: string
    target_id: string | null
    reason: string | null
    due: string | null
    assignee_name: string | null
    time: number
  }[]
}
type Decision = {
  kind: Action
  target_id?: string
  assignee_id?: number
  due?: string
  reason?: string
}
type Submission = Decision & { version: number; request_id: string }
type Props = { user: Profile; roster: Profile[]; openTask: (ownerId: number, id: string) => void }

function RequestForm({ user, groups, busy, submit, project }: {
  user: Profile; groups: GroupRow[]; busy: boolean; submit: (data: FormData) => void; project: string | null
}) {
  const [id] = useState(() => crypto.randomUUID())
  const origins = groups.filter(group => user.role === 'captain' || user.scope?.includes(group.id))
  const [origin, setOrigin] = useState(project ? '' : origins[0]?.id ?? '')
  const [error, setError] = useState('')
  if (project ? !groups.length : !origins.length || groups.length < 2) {
    return <p role="alert">请联系管理员同步战队小组，并确认你管理的小组。</p>
  }
  return (
    <form onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      data.set('id', id)
      for (const key of ['title', 'description']) data.set(key, String(data.get(key)).trim())
      if (!data.get('title') || !data.get('description')) return setError('请填写需求标题和描述。')
      if (!data.has('target_ids')) return setError('请至少选择一个接收小组。')
      const file = data.get('file')
      if (file instanceof File && file.name) {
        if (!file.size || file.name.length > 180) return setError('请选择非空附件，文件名最多 180 个字符。')
        if (file.size > 8 * 1024 * 1024) return setError('附件不能超过 8 MB。')
      } else data.delete('file')
      setError('')
      submit(data)
    }}>
      <fieldset disabled={busy} className="grid min-w-0 gap-4">
        <label>需求标题<input required name="title" maxLength={80} placeholder="例如，步兵底盘联调" /></label>
        {project ? <input type="hidden" name="project_id" value={project} /> : <label>发起小组
          <select required name="origin_id" value={origin} onChange={event => setOrigin(event.target.value)}>
            {origins.map(group => <option key={group.id} value={group.id}>{group.path}</option>)}
          </select>
        </label>}
        <fieldset className="min-w-0">
          <legend className="mb-2 font-medium">接收小组（可多选）</legend>
          <div className="max-h-40 overflow-y-auto rounded-lg border border-slate-200 p-2">
            {groups.filter(group => group.id !== origin).map(group => (
              <label className="share-choice py-1.5" key={group.id}>
                <input type="checkbox" name="target_ids" value={group.id} className="shrink-0" />
                <span className="wrap-anywhere">{group.path}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <label>需求描述
          <textarea name="description" required maxLength={4000} rows={3} className="task-note mt-2"
            placeholder="说明需要各组交付的内容和验收标准" />
        </label>
        <div className="grid grid-cols-[1fr_1.6fr] gap-3">
          <label>优先级<select name="priority" defaultValue="中">
            {priorities.map(value => <option key={value}>{value}</option>)}
          </select></label>
          <label>截止日期<input required type="date" name="due" max="9999-12-31" defaultValue={day()} /></label>
        </div>
        <label>附件（可选，最多 8 MB）<input name="file" type="file" /></label>
        {error && <p role="alert" className="text-red-600">{error}</p>}
        <Button disabled={busy}>{busy ? '正在提交…' : '发起需求'}</Button>
      </fieldset>
    </form>
  )
}

function RequestCard({ item, open }: { item: WorkRequest; open: () => void }) {
  const stage = item.status === 'pending' ? 'todo' : item.status
  return (
    <button className={'board-card stage-' + stage} onClick={open}>
      <span className="flex items-center gap-2">
        <span className="stage-label">{statuses[item.status]}</span>
        <span className="truncate">{item.origin_name} · {item.requester_name}</span>
        {item.filename && <Paperclip aria-label="含附件" size={14} />}
        <Flag className={'ml-auto flag priority-' + item.priority} aria-label={item.priority + '优先级'} size={15} />
      </span>
      <strong>{item.title}</strong>
      <span className="grid gap-2">
        {item.parts.map(part => (
          <span className="flex items-center justify-between gap-2" key={part.target_id}>
            <span className="truncate">{part.target_name}{part.assignee_name && ' · ' + part.assignee_name}</span>
            <span className="shrink-0">{part.stage ? stages[part.stage] : responses[part.status]}</span>
          </span>
        ))}
      </span>
      <time className="mt-4 border-t border-slate-100 pt-3 text-slate-500" dateTime={item.due}>
        <CalendarDays size={14} />期望截止 {item.due}
      </time>
    </button>
  )
}

function ResponseForm({ part, kind, candidates, cancel, submit }: {
  part: Part; kind: Action; candidates: Profile[]; cancel: () => void; submit: (action: Decision) => void
}) {
  const [reason, setReason] = useState('')
  return (
    <form className="mt-3 grid gap-3" onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      submit({
        kind, target_id: part.target_id,
        assignee_id: Number(data.get('assignee_id')) || undefined,
        due: data.get('due')?.toString(),
        reason: reason.trim() || undefined,
      })
    }}>
      {kind === 'accept' ? (
        <label>负责人
          <select name="assignee_id" required defaultValue="">
            <option value="">请选择负责人</option>
            {candidates.map(member => (
              <option key={member.id} value={member.id}>
                {[member.name, ...(member.departments ?? []), '#' + member.id].join(' · ')}
              </option>
            ))}
          </select>
          {!candidates.length && <span className="mt-2 block text-slate-500">该组暂无可分配的成员。</span>}
        </label>
      ) : (
        <>
          {kind !== 'reject' && <label>{kind === 'propose' ? '建议截止日期' : '截止日期'}
            <input required name="due" type="date" defaultValue={part.due} max="9999-12-31" />
          </label>}
          <label>{kind === 'reject' ? '拒绝原因' : kind === 'propose' ? '协商原因' : '修改说明'}
            <textarea className="task-note mt-2" rows={2} required maxLength={4000}
              value={reason} onChange={event => setReason(event.target.value)} />
          </label>
        </>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" variant="outline" onClick={cancel}>取消</Button>
        <Button disabled={kind === 'accept' ? !candidates.length : !reason.trim()}>确认{actions[kind]}</Button>
      </div>
    </form>
  )
}

function RequestDetail({ item, user, roster, openTask, save, busy }: Props & {
  item: WorkRequest; save: (action: Submission) => void; busy: boolean
}) {
  const token = useAuth(state => state.token)
  // 详情按需求版本重新挂载，同一版本重试沿用操作编号。
  const [requestId] = useState(() => crypto.randomUUID())
  const [editing, setEditing] = useState<{ target: string; kind: Action }>()
  const [approving, setApproving] = useState(false)
  const groups = flattenGroups(user.group_tree ?? [])
  function submit(action: Decision) {
    save({ ...action, version: item.version, request_id: requestId })
  }
  const download = useMutation({
    async mutationFn() {
      const result = await api.get('/requests/' + item.id + '/file', {
        headers: { Authorization: 'Bearer ' + token }, responseType: 'blob',
      })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(result.data)
      link.download = item.filename!
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    },
  })
  return (
    <fieldset className="grid min-w-0 gap-4 wrap-anywhere" disabled={busy}>
      <div>
        <p className="text-sm text-slate-500">{item.origin_name} · {item.requester_name} 发起</p>
        <h3 className="my-1 text-lg font-semibold">{item.title}</h3>
        <p className="text-sm text-slate-500">{statuses[item.status]} · {item.priority}优先级 · 期望截止 {item.due}</p>
      </div>
      <p className="whitespace-pre-wrap">{item.description}</p>
      {item.filename && (
        <button className="text-brand flex min-w-0 items-center gap-2 text-left"
          disabled={download.isPending} onClick={() => download.mutate()}>
          <Download size={16} />{item.filename}
        </button>
      )}
      {download.isError && <p role="alert" className="text-red-600">附件下载失败，请重试。</p>}
      {item.parts.map(part => {
        const choices: Action[] = []
        if (part.can_respond) choices.push('accept', 'propose', 'reject')
        if (part.can_revise && part.status === 'proposed') choices.push('confirm')
        if (part.can_revise) choices.push('revise')
        const kind = editing?.target === part.target_id && choices.includes(editing.kind) ? editing.kind : undefined
        return (
          <section key={part.target_id} aria-label={part.target_name}
            className="min-w-0 rounded-xl border border-slate-200 p-3">
            <div className="flex items-center justify-between gap-2">
              <h4 className="font-semibold">{part.target_name}</h4>
              <span className={'stage-label stage-' + (part.stage ?? 'review')}>
                {part.stage ? stages[part.stage] : responses[part.status]}
              </span>
            </div>
            <p className="mt-1 text-sm text-slate-500">截止 {part.due}{part.assignee_name && ' · 负责人 ' + part.assignee_name}</p>
            {part.proposed_due && <p className="text-brand mt-2">建议截止 {part.proposed_due}</p>}
            {part.reason && <p className="mt-2 whitespace-pre-wrap">{part.reason}</p>}
            {part.task_id && part.can_open_task && (
              <Button variant="outline" className="mt-3" onClick={() => openTask(item.requester_id, part.task_id!)}>
                查看关联任务
              </Button>
            )}
            {kind ? (
              <ResponseForm kind={kind} part={part} cancel={() => setEditing(undefined)} submit={submit}
                candidates={filterRoster(roster, groups, part.target_id).filter(member => member.id !== item.requester_id)} />
            ) : !!choices.length && (
              <div className="mt-3 flex flex-wrap gap-2">
                {choices.map((choice, index) => (
                  <Button key={choice} className="px-3" variant={index ? 'outline' : 'default'}
                    onClick={() => choice === 'confirm' ? submit({ kind: choice, target_id: part.target_id })
                      : setEditing({ kind: choice, target: part.target_id })}>
                    {actions[choice]}
                  </Button>
                ))}
              </div>
            )}
          </section>
        )
      })}
      {!!item.history?.length && (
        <details className="text-sm">
          <summary className="cursor-pointer font-medium">协商与分配记录（{item.history.length}）</summary>
          {item.history.map((entry, index) => (
            <div key={index} className="mt-2 border-t border-slate-100 pt-2">
              <p>{[entry.actor_name, item.parts.find(part => part.target_id === entry.target_id)?.target_name,
                actions[entry.kind], entry.assignee_name, entry.due].filter(Boolean).join(' · ')}</p>
              {entry.reason && <p className="whitespace-pre-wrap">{entry.reason}</p>}
              <time className="text-xs text-slate-500">{new Date(entry.time).toLocaleString('zh-CN')}</time>
            </div>
          ))}
        </details>
      )}
      {item.can_approve && (approving ? (
        <div>
          <p>确认所有接收组的成果均已达标？验收后将完成全部关联任务。</p>
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setApproving(false)}>取消</Button>
            <Button onClick={() => submit({ kind: 'approve' })}>确认统一验收</Button>
          </div>
        </div>
      ) : <Button onClick={() => setApproving(true)}>统一验收</Button>)}
    </fieldset>
  )
}

export default function Requests({ user, roster, openTask }: Props) {
  const [params, setParams] = useSearchParams()
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const headers = { Authorization: 'Bearer ' + token }
  const canCreate = user.role === 'captain' || user.role === 'leader'
  const project = params.get('project')
  const creating = (canCreate || !!project) && params.get('create') === '1'
  const id = creating ? null : params.get('request')
  const key = ['requests', user.id]
  const list = useQuery({
    queryKey: key, staleTime: 0, refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<WorkRequest[]>('/requests', { headers, signal })).data,
  })
  const detail = useQuery({
    queryKey: [...key, id], enabled: !!id, staleTime: 0, refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<WorkRequest>('/requests/' + encodeURIComponent(id!), { headers, signal })).data,
  })
  function show(request?: string) {
    save.reset()
    setParams({ view: 'requests', ...(request && { request }) }, { replace: true })
  }
  const save = useMutation({
    async mutationFn(input: FormData | Submission) {
      if (input instanceof FormData) {
        return (await api.post<WorkRequest>('/requests', input, { headers, timeout: 90000 })).data
      }
      return (await api.post<WorkRequest>('/requests/' + id + '/actions', input, { headers })).data
    },
    async onSuccess(item) {
      await client.cancelQueries({ queryKey: key })
      client.setQueryData([...key, item.id], item)
      if (creating) show(item.id)
      for (const name of ['tasks', 'board', 'feed', 'entries', 'research']) {
        void client.invalidateQueries({ queryKey: [name, user.id] })
      }
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  })
  return (
    <section className="board">
      <div className="board-toolbar">
        <h2>跨组需求</h2>
        <Link className="view-switch" to="/tasks"><List size={16} />任务列表</Link>
        {canCreate && <Button onClick={() => setParams({ view: 'requests', create: '1' }, { replace: true })}>
          <Plus size={16} />发起需求
        </Button>}
      </div>
      {list.isLoading && <p role="status">正在加载需求…</p>}
      {list.isError && <p role="alert">{errorMessage(list.error)}
        <button className="text-brand ml-3" onClick={() => list.refetch()}>重试</button>
      </p>}
      {list.isSuccess && !list.data.length && <div className="first-task panel"><Network />暂无跨组需求</div>}
      {list.isSuccess && !!list.data.length && (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,20rem),1fr))] items-start gap-4">
          {list.data.map(item => <RequestCard key={item.id} item={item} open={() => show(item.id)} />)}
        </div>
      )}
      {(creating || id) && (
        <Modal title={creating ? project ? '发起兵种项目需求' : '发起需求' : '需求详情'} close={() => !save.isPending && show()}>
          {creating ? (
            <RequestForm user={user} project={project} groups={flattenGroups(user.group_tree ?? [])} busy={save.isPending} submit={save.mutate} />
          ) : detail.isError ? (
            <p role="alert">{errorMessage(detail.error)} <button className="text-brand" onClick={() => detail.refetch()}>重试</button></p>
          ) : detail.data ? (
            <RequestDetail key={detail.data.id + '/' + detail.data.version} item={detail.data} user={user}
              roster={roster} busy={save.isPending} save={save.mutate}
              openTask={(owner, task) => { show(); openTask(owner, task) }} />
          ) : <p role="status">正在加载需求…</p>}
          {save.isError && <p role="alert" className="mt-3 text-red-600">
            {axios.isAxiosError(save.error) && Array.isArray(save.error.response?.data?.detail)
              ? '请检查所选小组、日期和填写的内容。' : errorMessage(save.error)}
          </p>}
        </Modal>
      )}
    </section>
  )
}
