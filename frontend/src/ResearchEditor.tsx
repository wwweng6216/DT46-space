import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import axios from 'axios'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { flattenGroups } from './groups'
import { day, priorities, type Task } from './workspace'
import type { LinkedTask, Member, Milestone, Project, Vehicle } from './Research'
import type { TrashedProject } from './useResearch'

export const permissions = { coordinate: '协调', dispatch: '派发', manage: '项目管理' }
export const statuses = { pending: '待验证', blocked: '受阻', retest: '待复测', ready: '可上场' }

export type Editor =
  | { kind: 'season' }
  | { kind: 'project'; season: { id: number; name: string } }
  | { kind: 'rename' | 'remove'; project: Project }
  | { kind: 'restore'; item: TrashedProject }
  | { kind: 'vehicle'; project: Project }
  | { kind: 'status'; project: Project; vehicle: Vehicle }
  | { kind: 'member'; project: Project; member?: Member }
  | { kind: 'milestone'; project: Project; milestone?: Milestone }
  | { kind: 'assign'; project: Project; selected?: Vehicle }
  | { kind: 'link'; project: Project; selected?: Vehicle; link?: LinkedTask }

const titles = {
  season: '新建赛季', project: '新建兵种项目', vehicle: '添加实体车', status: '更新车况',
  rename: '修改兵种项目', remove: '删除兵种项目', restore: '恢复兵种项目',
  member: '项目成员授权', milestone: '项目里程碑', assign: '派发任务', link: '关联任务',
}

function writeRequest(editor: Editor, fields: FormData, requestId: string, task?: LinkedTask) {
  const field = (name: string) => String(fields.get(name) ?? '').trim()
  const name = field('name')
  if (editor.kind === 'season') return { method: 'post', url: '/research/seasons', data: { name } }
  if (editor.kind === 'project') return {
    method: 'post', url: '/research/projects', data: { name, season_id: editor.season.id },
  }
  if (editor.kind === 'restore') return {
    method: 'post', url: '/research/projects/' + editor.item.id + '/restore', data: { version: editor.item.version },
  }
  const { project } = editor
  const write = (method: 'post' | 'put' | 'delete', path: string, data: object) => ({
    method, url: '/research/projects/' + project.id + path, data: { ...data, version: project.version },
  })
  const vehicle_ids = fields.getAll('vehicles').map(Number)
  switch (editor.kind) {
    case 'rename':
      if (!name) throw new Error('请输入兵种名称。')
      return write('put', '', { name })
    case 'remove':
      return write('delete', '', {})
    case 'vehicle':
      return write('post', '/vehicles', { code: field('code') })
    case 'status':
      return write('put', '/vehicles/' + editor.vehicle.id, {
        status: field('status'), note: field('note'), owner_id: Number(field('owner')) || null,
      })
    case 'member': {
      const access = field('access') || null
      return write('put', '/members/' + (editor.member?.user_id ?? field('member')), {
        access, lead: !!access && fields.has('lead'),
      })
    }
    case 'milestone': {
      const data = { name, planned: field('planned'), actual: field('actual') || null }
      return editor.milestone ? write('put', '/milestones/' + editor.milestone.id, data) : write('post', '/milestones', data)
    }
    case 'assign':
      return write('post', '/tasks', {
        id: requestId, title: name, group: field('group'), assignee_id: Number(field('member')),
        priority: field('priority'), due: field('due'), vehicle_ids,
      })
    case 'link':
      if (!task) throw new Error('请选择要关联的任务。')
      return write('post', '/links', {
        owner_id: task.owner_id, task_id: task.task.id, task_version: task.task.version, vehicle_ids,
      })
  }
}

function StatusFields({ vehicle, members }: { vehicle: Vehicle; members: Member[] }) {
  const [status, setStatus] = useState<string>(vehicle.status)
  return <>
    <label>车况
      <select name="status" value={status} onChange={event => setStatus(event.target.value)}>
        {Object.entries(statuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </label>
    <label>{status === 'blocked' ? '阻塞原因' : status === 'ready' ? '确认依据' : '车况说明'}
      <textarea key={status} name="note" rows={3} maxLength={1000} required={status === 'blocked' || status === 'ready'}
        defaultValue={status === vehicle.status ? vehicle.note : ''}
        placeholder={status === 'ready' ? '填写复测记录编号、测试结果或报告链接' : undefined} />
    </label>
    <label>负责人
      <select name="owner" defaultValue={vehicle.owner_id ?? ''} required={status === 'blocked'}>
        <option value="">暂未指定</option>
        {members.map(member => <option key={member.user_id} value={member.user_id}>{member.name} · #{member.user_id}</option>)}
      </select>
    </label>
    {status === 'blocked' && !members.length && <p role="alert">请先由管理员添加项目成员，再指定阻塞负责人。</p>}
  </>
}

function MemberFields({ member, candidates, lead }: { member?: Member; candidates: Profile[]; lead?: Member }) {
  const [access, setAccess] = useState<string>(member?.access ?? 'coordinate')
  return <>
    {member ? <strong>{member.name} · #{member.user_id}</strong> : <label>战队成员
      <select name="member" required defaultValue="">
        <option value="">{candidates.length ? '请选择成员' : '暂无可添加的战队成员'}</option>
        {candidates.map(item => <option key={item.id} value={item.id}>
          {[item.name, ...(item.departments ?? []), '#' + item.id].join(' · ')}
        </option>)}
      </select>
    </label>}
    <label>项目授权
      <select name="access" value={access} onChange={event => setAccess(event.target.value)}>
        {Object.entries(permissions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        {member && <option value="">移出项目并撤权</option>}
      </select>
    </label>
    {access ? <label className="share-choice">
      <input type="checkbox" name="lead" defaultChecked={member?.lead} />设为项目负责人
      {lead && lead.user_id !== member?.user_id && '（接替' + lead.name + '）'}
    </label> : <p className="text-red-600">保存后，该成员将失去本项目的授权。</p>}
  </>
}

function AssignmentFields({ user, candidates }: { user: Profile; candidates: Profile[] }) {
  const [memberId, selectMember] = useState<number>()
  const member = candidates.find(item => item.id === memberId)
  const tree = flattenGroups(user.group_tree ?? [])
  const direct = tree.filter(row => member?.department_ids?.includes(row.id))
  const parents = tree.filter(row => !direct.includes(row) && direct.some(item => item.ancestors.includes(row.id)))
  return <>
    <label>任务名称<input name="name" required maxLength={80} /></label>
    <label>负责人
      <select name="member" required defaultValue="" onChange={event => selectMember(Number(event.target.value))}>
        <option value="">请选择项目成员</option>
        {candidates.map(item => <option key={item.id} value={item.id}>{item.name} · #{item.id}</option>)}
      </select>
    </label>
    {!candidates.length && <p role="alert">请由管理员添加已分组的其他项目成员。</p>}
    <label>所属小组
      <select name="group" key={memberId} required>
        {!direct.length && <option value="">请先选择负责人</option>}
        {[...direct, ...parents].map(row => <option key={row.id} value={row.name}>{row.path}</option>)}
      </select>
    </label>
    <div className="grid grid-cols-2 gap-3">
      <label>优先级<select name="priority" defaultValue="中">
        {priorities.map(value => <option key={value}>{value}</option>)}
      </select></label>
      <label>截止日期<input name="due" type="date" required max="9999-12-31" defaultValue={day()} /></label>
    </div>
  </>
}

type Props = {
  editor: Editor
  user: Profile
  roster: Profile[]
  close: () => void
  onSeason: (season: number) => void
}

export function ResearchEditor({ editor, user, roster, close, onSeason }: Props) {
  const token = useAuth(state => state.token)
  const headers = { Authorization: 'Bearer ' + token }
  const client = useQueryClient()
  const [requestId] = useState(() => editor.kind === 'assign' ? crypto.randomUUID() : '')
  const [chosen, selectTask] = useState('')
  const project = 'project' in editor ? editor.project : undefined
  const memberIds = new Set(project?.members.map(member => member.user_id))
  const history = useQuery({
    queryKey: ['tasks', user.id, 'research-links'],
    enabled: editor.kind === 'link' && !editor.link,
    gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Task[]>('/tasks', { headers, signal })).data,
  })
  const linked = new Set(project?.tasks.map(link => link.owner_id + '/' + link.task.id))
  const candidates = new Map<string, LinkedTask>()
  for (const task of history.data ?? []) {
    const owner_id = task.sender_id ?? user.id
    const key = owner_id + '/' + task.id
    if (task.can_manage && task.assignee_id && !linked.has(key)) candidates.set(key, { task, owner_id, vehicle_ids: [] })
  }
  const selected = editor.kind === 'link' ? editor.link ?? candidates.get(chosen) : undefined
  const save = useMutation({
    mutationFn: async (fields: FormData) => (await api.request<{ id: number }>({
      ...writeRequest(editor, fields, requestId, selected), headers,
    })).data,
    async onSuccess(result) {
      await client.invalidateQueries({ queryKey: ['research', user.id], exact: editor.kind === 'remove' })
      if (editor.kind === 'season') onSeason(result.id)
      if (editor.kind === 'remove') onSeason(editor.project.season_id)
      if (editor.kind === 'restore') onSeason(editor.item.season_id)
      if (editor.kind === 'rename') void client.invalidateQueries({ queryKey: ['requests', user.id] })
      if (editor.kind === 'assign' || editor.kind === 'link' || editor.kind === 'member') {
        for (const key of ['tasks', 'board', 'feed']) void client.invalidateQueries({ queryKey: [key, user.id] })
      }
      close()
    },
    onError() {
      void client.invalidateQueries({ queryKey: ['research', user.id], exact: true })
    },
  })
  const busy = save.isPending
  const invalid = axios.isAxiosError(save.error) && Array.isArray(save.error.response?.data?.detail)
  return (
    <Modal title={titles[editor.kind]} close={() => !busy && close()}>
      <form className="research-editor grid gap-4" onSubmit={event => {
        event.preventDefault()
        if (!busy) save.mutate(new FormData(event.currentTarget))
      }}>
        <fieldset className="grid min-w-0 gap-4" disabled={busy}>
          {project && editor.kind !== 'rename' && editor.kind !== 'remove' && <p className="text-sm break-all text-slate-500">
            {project.name}{editor.kind === 'status' && ' · ' + editor.vehicle.code}
          </p>}
          {editor.kind === 'season' && <label>赛季名称<input name="name" required maxLength={80} placeholder="例如 2027 赛季" /></label>}
          {editor.kind === 'project' && <label>兵种名称 · {editor.season.name}
            <input name="name" required maxLength={80} placeholder="例如 全向步兵" />
          </label>}
          {editor.kind === 'rename' && <label>兵种名称
            <input name="name" required maxLength={80} defaultValue={editor.project.name} />
          </label>}
          {editor.kind === 'remove' && <>
            <p>将「{editor.project.name}」移入回收站？</p>
            <p className="text-sm text-slate-500">项目会从兵种列表和风险提醒中隐藏。成员、车辆、任务、联调和跨组需求记录都会保留，可在本赛季的回收站恢复。</p>
          </>}
          {editor.kind === 'restore' && <p>恢复「{editor.item.name}」及原有成员权限和关联记录？</p>}
          {editor.kind === 'vehicle' && <label>实体车编号<input name="code" required maxLength={40} placeholder="例如 3 号车" /></label>}
          {editor.kind === 'status' && <StatusFields vehicle={editor.vehicle} members={editor.project.members} />}
          {editor.kind === 'member' && <MemberFields member={editor.member} lead={editor.project.members.find(item => item.lead)}
            candidates={roster.filter(item => !memberIds.has(item.id))} />}
          {editor.kind === 'milestone' && <>
            <label>里程碑名称<input name="name" required maxLength={80} defaultValue={editor.milestone?.name} /></label>
            <label>计划日期<input name="planned" type="date" required defaultValue={editor.milestone?.planned} /></label>
            <label>实际完成日期（可选）<input name="actual" type="date" defaultValue={editor.milestone?.actual ?? ''} /></label>
          </>}
          {editor.kind === 'assign' && <AssignmentFields user={user}
            candidates={roster.filter(item => item.id !== user.id && memberIds.has(item.id) && item.department_ids?.length)} />}
          {editor.kind === 'link' && (editor.link ? <strong>{editor.link.task.title}</strong> : <>
            <label>已有派发任务
              <select required value={selected ? chosen : ''} onChange={event => selectTask(event.target.value)}>
                <option value="">{history.isLoading ? '正在加载…' : '请选择任务'}</option>
                {Array.from(candidates, ([key, { task }]) => <option key={key} value={key}>
                  {task.title} · {task.assignee_name} · {task.due}
                </option>)}
              </select>
            </label>
            {history.isError && <p role="alert">{errorMessage(history.error)} <button type="button" className="text-brand"
              onClick={() => history.refetch()}>重试</button></p>}
            {history.isSuccess && !candidates.size && <p>暂无你可管理的其他已派发任务。</p>}
          </>)}
          {(editor.kind === 'link' || editor.kind === 'assign') && editor.project.vehicles.length > 0 &&
            <fieldset className="flex flex-wrap gap-3">
              <legend className="mb-2">关联实体车（留空表示整个项目）</legend>
              {editor.project.vehicles.map(vehicle => <label key={vehicle.id} className="share-choice">
                <input name="vehicles" type="checkbox" value={vehicle.id}
                  defaultChecked={editor.selected?.id === vehicle.id || selected?.vehicle_ids.includes(vehicle.id)} />
                {vehicle.code}
              </label>)}
            </fieldset>}
        </fieldset>
        {save.error && <p role="alert" className="text-red-600">{invalid ? '请检查名称、日期及必填项。' : errorMessage(save.error)}</p>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
          <Button disabled={busy || (editor.kind === 'link' && !selected)}
            className={editor.kind === 'remove' ? 'bg-red-600 hover:bg-red-700' : undefined}>
            {busy ? '处理中…' : editor.kind === 'remove' ? '移入回收站' : editor.kind === 'restore' ? '确认恢复' : '保存'}
          </Button>
        </div>
      </form>
    </Modal>
  )
}
