import { useMutation, useQueryClient } from '@tanstack/react-query'
import axios from 'axios'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import type { Fault, Session } from './FieldPanel'
import type { Project, Vehicle } from './Research'

export type FieldEdit = { version: number } & (
  | { kind: 'quick'; vehicle?: Vehicle; session?: Session }
  | { kind: 'schedule' }
  | { kind: 'result'; session: Session }
  | { kind: 'ticket' | 'fix' | 'retest'; fault: Fault }
)

const titles = {
  quick: '故障快记', schedule: '预约联调', result: '记录联调结果',
  ticket: '故障工单', fix: '提交修复', retest: '记录复测',
}

function request(editor: FieldEdit, fields: FormData) {
  const text = (name: string) => String(fields.get(name) ?? '').trim()
  const ids = (name: string) => fields.getAll(name).map(Number)
  const write = (path: string, data: object, method = 'post') => ({
    path, method, data: { version: editor.version, ...data },
  })
  switch (editor.kind) {
    case 'quick':
      return write('/faults', {
        vehicle_id: Number(text('vehicle')), description: text('description'), session_id: editor.session?.id,
      })
    case 'schedule': {
      const vehicle_ids = ids('vehicles')
      const participant_ids = ids('participants')
      if (!vehicle_ids.length || !participant_ids.length) throw new Error('请至少选择一辆车和一名参与人。')
      return write('/sessions', {
        starts_at: Date.parse(text('starts') + '+08:00'), items: text('items'),
        document_url: text('document'), vehicle_ids, participant_ids,
      })
    }
    case 'result':
      return write('/sessions/' + editor.session.id + '/result', { result: text('result') })
    case 'ticket': {
      const [owner, task_id] = text('task').split('/')
      return write('/faults/' + editor.fault.id, {
        module: text('module'), severity: text('severity'), owner_id: Number(text('owner')),
        reproduction: text('reproduction'),
        task: task_id ? { owner_id: Number(owner), task_id } : editor.fault.task ? null : undefined,
      }, 'put')
    }
    case 'fix':
      return write('/faults/' + editor.fault.id + '/fix', { solution: text('solution') })
    case 'retest':
      return write('/faults/' + editor.fault.id + '/retest', {
        passed: text('passed') === 'yes', evidence: text('evidence'),
      })
  }
}

function TicketFields({ project, fault }: { project: Project; fault: Fault }) {
  const selected = fault.task ? fault.task.owner_id + '/' + fault.task.task_id : ''
  return <>
    <div className="grid grid-cols-2 gap-3">
      <label>故障模块<input name="module" required maxLength={80} placeholder="例如 底盘" defaultValue={fault.module} /></label>
      <label>严重程度
        <select name="severity" defaultValue={fault.severity ?? ''} required>
          <option value="" disabled>请选择</option>
          {fault.severity !== 'critical' && <option value="normal">一般</option>}
          <option value="critical">关键（阻塞上场）</option>
        </select>
      </label>
    </div>
    <label>修复负责人
      <select name="owner" defaultValue={fault.owner_id ?? ''} required>
        <option value="">{project.members.length ? '请选择项目成员' : '请先添加项目成员'}</option>
        {project.members.map(member => <option key={member.user_id} value={member.user_id}>
          {member.name} · #{member.user_id}
        </option>)}
      </select>
    </label>
    <label>复现步骤<textarea name="reproduction" required maxLength={2000} rows={3} defaultValue={fault.reproduction} /></label>
    <label>关联修复任务（可选）
      <select name="task" defaultValue={selected}>
        <option value="">暂不关联</option>
        {project.tasks.map(({ owner_id, task }) => {
          const key = owner_id + '/' + task.id
          return <option key={key} value={key}>{task.title} · {task.assignee_name || '我'} · {task.due}</option>
        })}
      </select>
    </label>
  </>
}

type Props = {
  editor: FieldEdit
  project: Project
  user: Profile
  roster: Profile[]
  close: () => void
  saved: () => void
}

export default function FieldEditor({ editor, project, user, roster, close, saved }: Props) {
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const save = useMutation({
    mutationFn: async ({ fields, version }: { fields: FormData; version: number }) => {
      const { path, method, data } = request({ ...editor, version }, fields)
      await api.request({
        url: '/research/projects/' + project.id + path, method, data,
        headers: { Authorization: 'Bearer ' + token },
      })
    },
    async onSuccess() {
      await client.invalidateQueries({ queryKey: ['research', user.id], exact: true })
      saved()
    },
    async onError(error) {
      if (axios.isAxiosError(error) && error.response?.status === 409) {
        await client.invalidateQueries({ queryKey: ['research', user.id], exact: true })
      }
    },
  })
  const busy = save.isPending
  const conflict = axios.isAxiosError(save.error) && save.error.response?.status === 409 && editor.version < project.version
  const canRetry = conflict && (editor.kind === 'quick' || editor.kind === 'schedule')
  let message = errorMessage(save.error)
  if (axios.isAxiosError(save.error) && Array.isArray(save.error.response?.data?.detail)) {
    message = '请检查必填内容、时间及文档链接。'
  }
  if (conflict) message = canRetry ? '已刷新项目，请核对内容后再次保存。' : '现场记录已更新，请关闭窗口后重新打开。'
  const vehicles = editor.kind === 'quick' && editor.session
    ? project.vehicles.filter(vehicle => editor.session?.vehicle_ids.includes(vehicle.id))
    : project.vehicles
  return <Modal title={titles[editor.kind]} close={() => !busy && close()}>
    <form className="research-editor grid gap-4" onSubmit={event => {
      event.preventDefault()
      if (!busy && (!conflict || canRetry)) {
        save.mutate({ fields: new FormData(event.currentTarget), version: canRetry ? project.version : editor.version })
      }
    }}>
      <fieldset className="grid min-w-0 gap-4" disabled={busy}>
        <p className="text-sm text-slate-500">{project.name}
          {'fault' in editor && ' · ' + vehicles.find(v => v.id === editor.fault.vehicle_id)?.code + ' · ' + editor.fault.description}
          {'session' in editor && editor.session && ' · 联调 #' + editor.session.id + ' · ' + editor.session.items}
        </p>
        {editor.kind === 'quick' && <>
          <label>故障车辆
            <select name="vehicle" required defaultValue={editor.vehicle?.id ?? (vehicles.length === 1 ? vehicles[0].id : '')}>
              <option value="">请选择车辆</option>
              {vehicles.map(vehicle => <option key={vehicle.id} value={vehicle.id}>{vehicle.code}</option>)}
            </select>
          </label>
          <label>现场问题<textarea name="description" rows={3} maxLength={2000} required placeholder="例如 急停后右前轮失去响应" /></label>
        </>}
        {editor.kind === 'schedule' && <>
          <label>联调时间（北京时间）<input type="datetime-local" name="starts" required /></label>
          <fieldset className="flex flex-wrap gap-3">
            <legend className="mb-2">联调车辆</legend>
            {vehicles.map(vehicle => <label className="share-choice" key={vehicle.id}>
              <input type="checkbox" name="vehicles" value={vehicle.id} />{vehicle.code}
            </label>)}
          </fieldset>
          <fieldset>
            <legend className="mb-2">参与人</legend>
            <div className="flex max-h-36 flex-wrap gap-3 overflow-auto">
              {roster.map(member => <label className="share-choice" key={member.id}>
                <input type="checkbox" name="participants" value={member.id} />
                {member.name} · #{member.id}
              </label>)}
            </div>
          </fieldset>
          <label>测试项目<textarea name="items" rows={3} required maxLength={2000} /></label>
          <label>飞书技术文档（可选）<input type="url" name="document" maxLength={2048} placeholder="https://" /></label>
        </>}
        {editor.kind === 'result' && <label>现场结果<textarea name="result" required rows={4} maxLength={2000} /></label>}
        {editor.kind === 'ticket' && <TicketFields project={project} fault={editor.fault} />}
        {editor.kind === 'fix' && <label>修复方案<textarea name="solution" required rows={4} maxLength={2000} /></label>}
        {editor.kind === 'retest' && <>
          <label>复测结果
            <select name="passed" required defaultValue="">
              <option value="">请选择结果</option>
              <option value="no">失败，重开工单</option>
              <option value="yes">通过，关闭工单</option>
            </select>
          </label>
          <label>复测依据<textarea name="evidence" required rows={4} maxLength={2000} placeholder="记录测试条件、结果或报告链接" /></label>
        </>}
      </fieldset>
      {save.error && <p role="alert" className="text-red-600">{message}</p>}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" disabled={busy} onClick={close}>取消</Button>
        <Button disabled={busy || (conflict && !canRetry)}>{busy ? '保存中…' : '保存'}</Button>
      </div>
    </form>
  </Modal>
}
