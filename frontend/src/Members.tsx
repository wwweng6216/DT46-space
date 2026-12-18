import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { History, RefreshCw } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { filterRoster, flattenGroups, type GroupRow } from './groups'
import type { useMembers } from './tasks'

const roles = { member: '队员', leader: '组长', captain: '管理员' }
const permissions = [
  ['finance', '财务', '审核报销、登记打款和导出明细'],
  ['budget', '预算查看', '查看全队按月、按组汇总的已打款金额'],
  ['cross_assign', '跨组派发', '向管理范围外的成员派发任务'],
  ['manage_members', '成员同步', '从飞书同步成员和小组'],
] as const

function accessOf(member: Profile) {
  return {
    role: member.role as keyof typeof roles,
    managed_groups: member.managed_groups ?? [],
    finance: !!member.finance,
    budget: !!member.budget,
    cross_assign: !!member.cross_assign,
    manage_members: !!member.manage_members,
    access_version: member.access_version,
  }
}

function grantsLabel(member: ReturnType<typeof accessOf>, groups: GroupRow[]) {
  const labels: string[] = []
  if (member.role === 'leader') {
    const names = member.managed_groups.map(id => groups.find(row => row.id === id)?.path ?? '已移除的小组')
    labels.push('管理' + names.join('、') + '及下级小组')
  }
  for (const [key, label] of permissions) if (member[key]) labels.push(label)
  return labels.join(' · ')
}

function accessLabel(member: ReturnType<typeof accessOf>, groups: GroupRow[]) {
  return [roles[member.role], grantsLabel(member, groups)].filter(Boolean).join(' · ')
}

function MemberAvatar({ member }: { member: Profile }) {
  const [failed, setFailed] = useState(false)
  return member.avatar_url && !failed
    ? <img className="avatar" alt="" src={member.avatar_url} onError={() => setFailed(true)} />
    : <span className="avatar">{member.name.slice(0, 1)}</span>
}

type AuditEntry = { id: number; actor: string; target: string; action: string; detail: string; time: number }

function AuditLog({ userId, close }: { userId: number; close: () => void }) {
  const token = useAuth(state => state.token)
  const audit = useQuery({
    queryKey: ['members-audit', userId],
    gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<AuditEntry[]>('/members/audit', {
      headers: { Authorization: 'Bearer ' + token }, signal,
    })).data,
  })
  return (
    <Modal title="成员审计日志" close={close}>
      {audit.isLoading && <p role="status">正在加载审计日志…</p>}
      {audit.isError && <p role="alert">{errorMessage(audit.error)} <button className="text-brand"
        onClick={() => audit.refetch()}>重试</button></p>}
      {audit.isSuccess && !audit.data.length && <p className="text-slate-500">暂无记录</p>}
      {audit.isSuccess && audit.data.map(entry => (
        <article key={entry.id} className="grid gap-1 border-t border-slate-100 py-3 text-sm break-all">
          <p className="font-medium">{entry.actor} · {entry.action}{entry.target && ' · ' + entry.target}</p>
          <p className="whitespace-pre-wrap text-slate-600">{entry.detail}</p>
          <time className="text-xs text-slate-500">{new Date(entry.time).toLocaleString('zh-CN')}</time>
        </article>
      ))}
    </Modal>
  )
}

function AccessEditor({ member, self, groups, close, saved }: {
  member: Profile; self: boolean; groups: GroupRow[]; close: () => void; saved: () => void
}) {
  const client = useQueryClient()
  const token = useAuth(state => state.token)
  const original = accessOf(member)
  const validRoots = original.managed_groups.filter(id => groups.some(group => group.id === id))
  const [draft, setDraft] = useState(() => ({ ...original, managed_groups: validRoots }))
  const [confirm, setConfirm] = useState(false)
  const save = useMutation({
    mutationFn: async () => {
      await api.put('/members/' + member.id + '/access', draft, { headers: { Authorization: 'Bearer ' + token } })
    },
    async onSuccess() {
      await client.invalidateQueries()
      saved()
    },
    onError() {
      void client.invalidateQueries({ queryKey: ['members'] })
      void client.invalidateQueries({ queryKey: ['profile'] })
    },
  })
  const noGroups = draft.role === 'leader' && !draft.managed_groups.length
  const changed = draft.role !== original.role || permissions.some(([key]) => draft[key] !== original[key])
    || original.managed_groups.length !== draft.managed_groups.length
    || original.managed_groups.some(id => !draft.managed_groups.includes(id))
  const stale = member.access_version !== draft.access_version
    || draft.managed_groups.some(id => !groups.some(group => group.id === id))
  function toggleGroup(row: GroupRow, checked: boolean) {
    const ids = new Set(draft.managed_groups)
    if (checked) ids.add(row.id)
    else ids.delete(row.id)
    const roots = groups.filter(group => ids.has(group.id) && !group.ancestors.some(id => ids.has(id)))
    setDraft({ ...draft, managed_groups: roots.map(group => group.id) })
  }
  return (
    <Modal title={confirm ? '确认权限变更' : '编辑权限'} close={() => { if (!save.isPending) close() }}>
      <div className="grid gap-4">
        <p className="break-all"><strong>{member.name}{self && '（我）'}</strong>
          <span className="ml-2 text-sm text-slate-500">#{member.id}</span>
        </p>
        {confirm ? <>
          <div className="grid gap-2 rounded-xl bg-slate-50 p-4 text-sm break-words">
            <p className="text-slate-500">当前权限</p>
            <p>{accessLabel(original, groups)}</p>
            <p className="mt-2 text-slate-500">变更后</p>
            <p className="font-medium">{accessLabel(draft, groups)}</p>
          </div>
          {self && draft.role !== 'captain' && <p className="text-sm text-red-700">保存后你将失去管理员权限。</p>}
          {save.isError && <p role="alert" className="text-sm text-red-700">{errorMessage(save.error)}</p>}
        </> : <>
          <label>角色
            <select value={draft.role} onChange={event => {
              const role = event.target.value as keyof typeof roles
              setDraft({ ...draft, role, managed_groups: [], cross_assign: false })
            }}>
              {Object.entries(roles).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
            </select>
          </label>
          {draft.role === 'leader' && <fieldset className="min-w-0">
            <legend className="mb-2 text-sm font-medium">管理小组（可多选，包含下级小组）</legend>
            {validRoots.length < original.managed_groups.length &&
              <p className="mb-2 text-sm text-red-700">部分小组已移除，保存时将清除对应授权。</p>}
            <div className="max-h-48 overflow-auto rounded-lg border border-slate-200 p-2">
              {!groups.length && <p className="text-sm text-slate-500">请先同步飞书小组。</p>}
              {groups.map(row => {
                const inherited = row.ancestors.some(id => draft.managed_groups.includes(id))
                return (
                  <label key={row.id} title={row.path} className="share-choice py-1.5 break-all"
                    style={{ paddingLeft: Math.min(row.depth, 4) * 14 }}>
                    <input type="checkbox" className="shrink-0" disabled={inherited}
                      checked={inherited || draft.managed_groups.includes(row.id)}
                      onChange={event => toggleGroup(row, event.target.checked)} />
                    {row.name}
                    {inherited && <span className="shrink-0 text-xs text-slate-500">上级已包含</span>}
                  </label>
                )
              })}
            </div>
            {noGroups && !!groups.length && <p className="mt-2 text-sm text-slate-500">请至少选择一个管理小组。</p>}
          </fieldset>}
          <fieldset className="grid gap-3">
            <legend className="mb-3 text-sm font-medium">附加权限</legend>
            {permissions.map(([key, label, detail]) => {
              if (key === 'cross_assign' && draft.role !== 'leader') return null
              return (
                <label className="share-choice" key={key}>
                  <input type="checkbox" className="shrink-0" checked={draft[key]}
                    onChange={event => setDraft({ ...draft, [key]: event.target.checked })} />
                  <span>{label}<span className="mt-0.5 block text-xs font-normal text-slate-500">
                    {key === 'manage_members' && draft.role === 'captain'
                      ? '管理员自带同步权限，勾选后卸任时保留' : detail}
                  </span></span>
                </label>
              )
            })}
          </fieldset>
        </>}
        {stale && !save.isPending && <p className="text-sm text-red-700" role="alert">成员权限或小组已更新，请关闭后重新编辑。</p>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" disabled={save.isPending} onClick={() => confirm ? setConfirm(false) : close()}>
            {confirm ? '返回修改' : '取消'}
          </Button>
          {confirm
            ? <Button disabled={save.isPending || stale} onClick={() => save.mutate()}>
                {save.isPending ? '正在保存…' : '确认保存'}
              </Button>
            : <Button disabled={!changed || noGroups || stale} onClick={() => { save.reset(); setConfirm(true) }}>核对变更</Button>}
        </div>
      </div>
    </Modal>
  )
}

type Props = { user: Profile; roster: Profile[] } & ReturnType<typeof useMembers>

export default function Members({ user, roster, members, sync }: Props) {
  const [params, setParams] = useSearchParams()
  const [editing, setEditing] = useState<number>()
  const [audit, setAudit] = useState(false)
  const [message, setMessage] = useState('')
  const admin = user.role === 'captain'
  const canSync = admin || user.manage_members
  const target = roster.find(member => member.id === editing)
  const directory = flattenGroups(user.group_tree ?? [])
  const department = params.get('department') || ''
  const selected = department === 'none' || directory.some(row => row.id === department) ? department : ''
  const filtered = filterRoster(roster, directory, selected)
  return (
    <section className="panel listing">
      <div className="flex flex-wrap items-center justify-between gap-3 py-5">
        <h2 className="text-lg font-semibold">成员名单
          <span className="ml-2 text-sm font-normal text-slate-500" role="status">
            {selected ? filtered.length + ' / ' : ''}{roster.length} 人
          </span>
        </h2>
        {canSync && <div className="flex flex-wrap gap-2">
          {admin && <Button variant="outline" className="px-3" onClick={() => setAudit(true)}>
            <History size={16} />审计日志
          </Button>}
          <Button className="px-3" disabled={sync.isPending || members.isLoading}
            onClick={() => { setMessage(''); sync.mutate() }}>
            <RefreshCw size={16} className={sync.isPending ? 'animate-spin' : ''} />
            {sync.isPending ? '正在同步…' : '同步飞书成员'}
          </Button>
        </div>}
      </div>
      <div className="roster-filter">
        <select aria-label="按小组筛选成员" value={selected} onChange={event => {
          const next = new URLSearchParams(params)
          if (event.target.value) next.set('department', event.target.value)
          else next.delete('department')
          setParams(next, { replace: true })
        }}>
          <option value="">全部小组</option>
          {directory.map(row => <option key={row.id} value={row.id}>{row.path}</option>)}
          <option value="none">未分配部门</option>
        </select>
        {directory.some(row => row.id === selected && row.hasChildren) && <span>包含下级小组</span>}
      </div>
      {(sync.error || members.error) && (
        <p role="alert" className="mb-3 text-sm text-red-700">{errorMessage(sync.error || members.error)}</p>
      )}
      {(message || sync.isSuccess) && <p role="status" className="mb-3 text-sm break-all text-emerald-700">
        {message || '已同步 ' + roster.length + ' 名成员'}
      </p>}
      {members.isLoading && <p role="status" className="first-task">正在加载成员…</p>}
      {members.isSuccess && !roster.length && <p className="first-task">
        {canSync ? '点击「同步飞书成员」导入应用可见的战队成员。' : '暂无成员'}
      </p>}
      {!!roster.length && !filtered.length && <p className="first-task">该分组暂无成员</p>}
      {filtered.map(member => (
        <div key={member.id} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 border-t border-slate-100 py-4">
          <MemberAvatar key={member.avatar_url} member={member} />
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="min-w-0 font-medium break-words">{member.name}{member.id === user.id && '（我）'}</span>
            <span className="text-xs text-slate-500">#{member.id}</span>
            <span className={'tag ' + (member.role === 'captain' ? 'color-0' : member.role === 'leader' ? 'color-3' : 'color-1')}>
              {roles[member.role as keyof typeof roles]}
            </span>
          </div>
          {admin && <Button variant="outline" className="h-9 px-2" disabled={sync.isPending || member.access_version == null}
            aria-label={member.name + ' 编辑权限'} onClick={() => { setMessage(''); sync.reset(); setEditing(member.id) }}>
            编辑权限
          </Button>}
          <p className="col-span-2 col-start-2 text-sm break-words text-slate-500">
            {member.departments?.join(' · ') || '未分配部门'}
          </p>
          {(admin || member.id === user.id) && <p className="col-span-2 col-start-2 text-xs break-words text-slate-600 empty:hidden">
            {grantsLabel(accessOf(member), directory)}
          </p>}
        </div>
      ))}
      {admin && audit && <AuditLog userId={user.id} close={() => setAudit(false)} />}
      {admin && target && <AccessEditor key={target.id} member={target} self={target.id === user.id}
        groups={directory} close={() => setEditing(undefined)}
        saved={() => { setEditing(undefined); setMessage('已更新 ' + target.name + ' 的权限') }} />}
    </section>
  )
}
