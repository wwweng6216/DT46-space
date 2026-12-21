import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import type { Profile } from './auth'
import { flattenGroups } from './groups'

type Props = {
  label: string
  roster: Profile[]
  user: Profile
  selected: number[]
  onChange: (ids: number[]) => void
  single?: boolean
  disabled?: boolean
}

export function TaskPeople({ label, roster, user, selected, onChange, single, disabled }: Props) {
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const tree = flattenGroups(user.group_tree ?? [])
  const query = search.trim().toLocaleLowerCase()
  const names = selected.map(id => roster.find(member => member.id === id)?.name ?? '#' + id)
  const rows = tree.map(group => ({
    ...group,
    members: roster.filter(member => member.department_ids?.includes(group.id)),
  }))
  const ungrouped = roster.filter(member => !tree.some(group => member.department_ids?.includes(group.id)))

  function choices(people: Profile[]) {
    return people.map(member => (
      <label className="people-choice" key={member.id}>
        <input type={single ? 'radio' : 'checkbox'} checked={selected.includes(member.id)}
          onChange={event => {
            if (single) {
              onChange([member.id])
              setOpen(false)
              setSearch('')
            } else {
              onChange(event.target.checked ? [...selected, member.id] : selected.filter(id => id !== member.id))
            }
          }} />
        <span>{member.name}{member.id === user.id && '（我）'}</span>
        <small className="ml-auto text-slate-500">#{member.id}</small>
      </label>
    ))
  }

  function branch(parent: string | null, depth = 0) {
    return rows.filter(row => row.depth === depth && (!parent || row.parent === parent)).map(row => {
      const members = row.members.filter(member => matches(member, row.path))
      const children = branch(row.id, depth + 1)
      if (!members.length && !children.some(Boolean)) return null
      return <details key={row.id} open={!!query || row.depth === 0}>
        <summary>{row.name}</summary>
        <div className="ml-3 border-l border-slate-200 pl-2">{choices(members)}{children}</div>
      </details>
    })
  }

  function matches(member: Profile, path = '') {
    return [member.name, member.id, path, ...(member.departments ?? [])].join(' ').toLocaleLowerCase().includes(query)
  }

  const branches = open ? branch(null) : []
  const other = ungrouped.filter(member => matches(member))
  return <div className="task-people">
    <button type="button" aria-expanded={open} disabled={disabled} onClick={() => setOpen(!open)}>
      <span>{label}</span>
      <span className="flex-1 text-left text-brand">{names.join('、') || '选择成员'}</span>
      <ChevronDown size={16} />
    </button>
    {open && <div className="people-list">
      <input autoFocus type="search" aria-label={'搜索' + label} placeholder="搜索姓名、小组或编号"
        value={search} onChange={event => setSearch(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter') event.preventDefault() }} />
      <div className="max-h-56 overflow-y-auto">
        {branches}
        {!!other.length && !!tree.length && <p className="my-1 text-slate-500">其他成员</p>}
        {choices(other)}
        {!other.length && !branches.some(Boolean) && <p className="p-2 text-slate-500">未找到成员</p>}
      </div>
      {!single && <div className="flex justify-between p-1 text-brand">
        <button type="button" onClick={() => onChange([])}>清空</button>
        <button type="button" onClick={() => setOpen(false)}>完成选择（{selected.length}）</button>
      </div>}
    </div>}
  </div>
}
