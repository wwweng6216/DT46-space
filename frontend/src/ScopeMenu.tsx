import { useState } from 'react'
import { ChevronDown, ChevronRight, Layers, Users } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { GroupRow } from './groups'
import { useResearch } from './useResearch'

type Props = {
  rows: GroupRow[]
  groups: string[]
  roster: boolean
  preview: boolean
  selected: string
  userId: number
  projectId: number
  close?: () => void
}

export function ScopeMenu(props: Props) {
  const [showProjects, setShowProjects] = useState(Boolean(props.projectId))
  return (
    <div className="groups">
      {props.preview ? <h2>按小组查看</h2> :
        <div className="scope-switch" role="group" aria-label="浏览方式">
          <button aria-pressed={!showProjects} onClick={() => setShowProjects(false)}>
            <Users size={15} />小组
          </button>
          <button aria-pressed={showProjects} onClick={() => setShowProjects(true)}>
            <Layers size={15} />兵种
          </button>
        </div>}
      <div className="scope-links">
        {showProjects ? <ProjectMenu userId={props.userId} projectId={props.projectId} close={props.close} /> :
          <GroupMenu {...props} />}
      </div>
    </div>
  )
}

function ProjectMenu({ userId, projectId, close }: Pick<Props, 'userId' | 'projectId' | 'close'>) {
  const overview = useResearch(userId, false)
  const [season, setSeason] = useState<number>()
  if (overview.isError) return <button className="scope-empty" onClick={() => overview.refetch()}>加载失败，重试</button>
  if (!overview.data) return <p className="scope-empty" role="status">正在加载兵种…</p>
  const { projects, seasons } = overview.data
  const active = projects.find(item => item.id === projectId)
  const current = seasons.find(item => item.id === (season ?? active?.season_id)) ?? seasons[0]
  const visible = projects.filter(item => item.season_id === current?.id)
  return <>
    {seasons.length > 1 && <select aria-label="切换兵种赛季" value={current.id}
      onChange={event => setSeason(Number(event.target.value))}>
      {seasons.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select>}
    {visible.map(project => (
      <Link key={project.id} onClick={close} to={'/research?project=' + project.id}
        aria-current={project.id === projectId ? 'page' : undefined} title={project.name}>
        <span className="truncate">{project.name}</span>
        <small title="已完成 / 总任务" aria-label={'已完成 ' + project.done_count + ' 项，共 ' + project.task_count + ' 项'}>
          {project.done_count} / {project.task_count}
        </small>
      </Link>
    ))}
    {!visible.length && <p className="scope-empty">当前赛季暂无兵种项目</p>}
    <Link className="scope-all" onClick={close} to="/research">全部兵种项目<ChevronRight size={15} /></Link>
  </>
}

function GroupMenu({ rows, groups, roster, preview, selected, close }: Props) {
  const [folded, setFolded] = useState<string[]>([])
  const prefix = roster ? '/members?department=' : preview ? '/tasks?group=' : '/tasks?view=board&group='
  return (
    <>
      {rows.map(row => {
        if (row.ancestors.some(id => folded.includes(id))) return null
        const closed = folded.includes(row.id)
        const value = roster ? row.id : row.name
        return (
          <div className="group-row" key={row.id} style={{ paddingLeft: Math.min(row.depth, 4) * 16 }}>
            <Link onClick={close} to={prefix + encodeURIComponent(value)} aria-current={selected === value ? 'page' : undefined}>
              <i className={'color-' + (groups.indexOf(row.name) % 6)} />
              <span className="truncate" title={row.path}>{row.name}</span>
            </Link>
            {row.hasChildren && (
              <button aria-expanded={!closed} aria-label={(closed ? '展开' : '折叠') + row.name}
                onClick={() => setFolded(closed ? folded.filter(id => id !== row.id) : [...folded, row.id])}>
                {closed ? <ChevronRight size={16} /> : <ChevronDown size={16} />}
              </button>
            )}
          </div>
        )
      })}
    </>
  )
}
