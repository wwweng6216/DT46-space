import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  AlertCircle, ArrowUpRight, CheckCircle2, Download, File, FileArchive, FileText, FolderOpen, HardDrive,
  Image, LockKeyhole, RotateCcw, Search, Trash2, Video, X,
} from 'lucide-react'
import { api, errorMessage, useAuth } from './auth'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'
import { statuses, type Claim, type evidence } from './expenses'
import { downloadLegacyFile, downloadTaskFile, TaskImage, useFileUrl, VideoPlayer } from './TaskContent'
import { useTaskSearchTerm } from './tasks'
import './task-editor.css'
import './file-library.css'

const types = {
  video: { label: '视频', Icon: Video },
  image: { label: '图片', Icon: Image },
  document: { label: '文档', Icon: FileText },
  archive: { label: '压缩包', Icon: FileArchive },
  other: { label: '其他', Icon: File },
}
const sources = {
  staged: '未提交', expense: '报销凭证', description: '任务描述', comment: '评论', submit: '提交验收',
  approve: '验收通过', return: '退回修改', start: '开始任务', reopen: '重新打开',
}
const views = { all: '全部文件', mine: '我上传的', expenses: '报销凭证', staged: '未提交', trash: '回收站' }
const changes = { trash: '移入回收站', restore: '恢复', purge: '彻底删除' }
const pageSize = 40
type Kind = keyof typeof types
type Action = keyof typeof changes
type LibraryFile = {
  id: string
  filename: string
  kind: Kind
  legacy: boolean
  size: number | null
  uploader: string
  created_at: number
  removed_at: number | null
  removed_by: string | null
  expires_at: number | null
  reason: string | null
  version: string
  can_purge: boolean
} & (
  | { source: 'staged'; title: null; task_id: null; owner_id: null; entry_id: null }
  | { source: 'expense'; title: string; expense_id: string; evidence: keyof typeof evidence
      group: string; status: Claim['status']; reason: string }
  | { source: Exclude<keyof typeof sources, 'staged' | 'expense'>; title: string; task_id: string; owner_id: number; entry_id: string | null }
)
type FilePage = {
  items: LibraryFile[]
  storage: { free: number; total: number } | null
  count: number
  bytes: number
  totals: Record<string, number>
  staged_count: number
  trash_count: number
  trash_bytes: number
}
type Props = { userId: number; openTask: (ownerId: number, id: string, entryId: string | null) => void }
type Selection = { file: LibraryFile; action: Action | 'details' }

function bytes(value: number | null) {
  if (value === null) return '原件缺失'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = 0
  while (value >= 1024 && n < units.length - 1) {
    value /= 1024
    n++
  }
  return Number(value.toFixed(value < 10 ? 2 : 1)) + ' ' + units[n]
}

const fileDate = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
})

function date(seconds: number) {
  return fileDate.format(seconds * 1000)
}

function originalPath(file: LibraryFile) {
  if (file.source === 'expense') return '/expenses/' + file.expense_id + '/' + file.evidence + '?version=' + file.version
  if (file.legacy) return '/tasks/' + file.owner_id + '/' + file.task_id + '/entries/' + file.entry_id + '/file'
}

function InvoicePreview({ path }: { path: string }) {
  const { url, failed } = useFileUrl(path)
  if (failed) return <p role="alert">无法读取发票，请刷新列表后重试。</p>
  if (!url) return <p role="status">正在加载发票…</p>
  return <div className="file-preview invoice-preview">
    <iframe title="发票预览" src={url} />
    <a className="file-link" href={url} target="_blank" rel="noreferrer">新窗口查看 PDF <ArrowUpRight size={15} /></a>
  </div>
}

function LegacyVideo({ path }: { path: string }) {
  const { url, failed } = useFileUrl(path)
  const [error, setError] = useState(false)
  if (error || failed) return <p role="alert">视频无法播放，请下载原件查看。</p>
  if (!url) return <p role="status">视频加载中…</p>
  return <video src={url} controls playsInline autoPlay onError={() => setError(true)} />
}

function FileIcon({ kind }: { kind: Kind }) {
  const Icon = types[kind].Icon
  return <span className="file-icon" data-kind={kind}><Icon size={20} /></span>
}

function FilePreview({ file }: { file: LibraryFile }) {
  if (file.removed_at || file.size === null) return null
  const path = originalPath(file)
  if (file.source === 'expense' && file.kind === 'document' && path) return <InvoicePreview path={path} />
  if (file.kind === 'image') return <div className="file-preview">
    <TaskImage id={file.id} alt={file.filename} path={path} />
  </div>
  if (file.kind === 'video') return <div className="file-preview">
    {path ? <LegacyVideo path={path} /> : <VideoPlayer file={file} />}
  </div>
  return null
}

function impact(action: Action, file: LibraryFile) {
  if (action === 'purge') return '彻底删除后无法恢复。原件和播放副本将一并清除。'
  if (action === 'restore') return file.source === 'staged'
    ? '恢复后仅你可见，24 小时内可再次下载。'
    : '文件将重新出现在原来的' + sources[file.source] + '中，能查看来源的成员可以再次访问。'
  const change = file.source === 'staged'
    ? '如果编辑器中仍在使用这个文件，提交前需要重新上传。'
    : '文件将从' + sources[file.source] + '中移除，其他成员将无法再访问该附件。'
  return change + '回收站保留 7 天，期间仍占用空间。'
}

export default function FileLibrary({ userId, openTask }: Props) {
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const headers = { Authorization: 'Bearer ' + token }
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const view = Object.keys(views).find(key => key === params.get('view')) ?? 'all'
  const expenses = view === 'expenses'
  const [kind, setKind] = useState('')
  const [order, setOrder] = useState('recent')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const listStart = useRef<HTMLElement>(null)
  const [selection, setSelection] = useState<Selection>()
  const [notice, setNotice] = useState('')
  const settled = useTaskSearchTerm(query)
  const term = query.trim() ? settled : ''
  const trash = view === 'trash'
  const showExpiry = trash || view === 'staged'
  const list = useQuery<FilePage>({
    queryKey: ['tasks', userId, 'files', view, kind, order, term, offset],
    enabled: !!token && term !== undefined,
    gcTime: 0,
    staleTime: 0,
    refetchInterval: 60000,
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === userId && previousQuery.queryKey[3] === view ? previous : undefined,
    queryFn: async ({ signal }) => (await api.get<FilePage>('/files', {
      headers, signal, params: { view, q: term, kind: kind || undefined, order, offset, limit: pageSize },
    })).data,
  })
  const page = list.isError ? undefined : list.data
  useEffect(() => {
    if (!list.isPlaceholderData && page && offset && offset >= page.count) {
      setOffset(Math.max(0, Math.ceil(page.count / pageSize) - 1) * pageSize)
    }
  }, [page, offset, list.isPlaceholderData])

  const download = useMutation({
    mutationFn: (file: LibraryFile) => {
      const path = originalPath(file)
      return path ? downloadLegacyFile(path, file.filename, token) : downloadTaskFile(file, token)
    },
    onError: () => { void list.refetch() },
  })
  const change = useMutation({
    mutationFn: async ({ file, action }: { file: LibraryFile; action: Action }) => {
      const response = await api.post('/files/' + file.id + '/' + action,
        { version: file.version, legacy: file.legacy }, { headers })
      return response.status
    },
    onSuccess(status, { file, action }) {
      setNotice(status === 202
        ? file.filename + ' 已从回收站删除，磁盘清理失败，系统将自动重试。'
        : file.filename + ' 已' + changes[action])
      setSelection(undefined)
    },
    async onSettled() {
      await Promise.all(['tasks', 'entries', 'board', 'feed', 'research', 'portfolio'].map(key =>
        client.invalidateQueries({ queryKey: [key, userId] })))
    },
  })

  function changePage(next: number) {
    setNotice('')
    setOffset(next)
    listStart.current?.scrollIntoView({ block: 'start' })
  }

  function switchView(value: string) {
    setParams(value === 'all' ? {} : { view: value }, { replace: true })
    setQuery('')
    setKind('')
    setNotice('')
    setOffset(0)
    download.reset()
  }
  function show(file: LibraryFile, action: Selection['action']) {
    download.reset()
    change.reset()
    setNotice('')
    setSelection({ file, action })
  }
  function source(file: LibraryFile) {
    if (file.source === 'staged') return
    setSelection(undefined)
    if (file.source === 'expense') {
      navigate('/expenses?expense=' + file.expense_id)
      return
    }
    openTask(file.owner_id, file.task_id, file.entry_id)
  }
  function actions(file: LibraryFile, expanded = false) {
    const label = trash ? '彻底删除' : '移入回收站'
    return <>
      {!trash && file.size !== null && <button className="file-command" aria-label={'下载 ' + file.filename}
        title="下载原件" disabled={download.isPending} onClick={() => download.mutate(file)}>
        <Download size={17} />{expanded && '下载原件'}
      </button>}
      {trash && !file.reason && file.size !== null && <button className="file-command" title="恢复"
        aria-label={'恢复 ' + file.filename} onClick={() => show(file, 'restore')}>
        <RotateCcw size={17} />{expanded && '恢复'}
      </button>}
      {file.reason ? !expanded && <button className="file-command locked" title={file.reason}
        aria-label={file.filename + '，' + file.reason} onClick={() => show(file, 'details')}>
        <LockKeyhole size={15} />
      </button> : (!trash || file.can_purge) && <button className="file-command remove" title={label}
        aria-label={label + ' ' + file.filename} onClick={() => show(file, trash ? 'purge' : 'trash')}>
        <Trash2 size={16} />{expanded && label}
      </button>}
    </>
  }

  const total = Object.values(page?.totals ?? {}).reduce((sum, size) => sum + size, 0)
  const storage = page?.storage
  const freePercent = storage?.total ? storage.free / storage.total * 100 : 0
  const file = selection?.file
  const action = selection?.action
  const current = file && page?.items.find(item => item.id === file.id && item.legacy === file.legacy)
  const outdated = file && (!current || current.version !== file.version || current.size !== file.size
    || current.reason !== file.reason || current.can_purge !== file.can_purge)
  const filtered = Boolean(kind || query)
  return <section className="library" aria-label="文件管理">
    <div className="panel library-summary">
      <div className="library-usage">
        <div className="library-disk" aria-hidden="true"
          style={{ background: `conic-gradient(var(--focus) ${freePercent}%, var(--line) 0)` }}>
          <HardDrive size={21} />
        </div>
        <div>
          <span>服务器剩余空间</span>
          {storage ? <div className="library-capacity">
            <strong>{bytes(storage.free)}</strong><span>共 {bytes(storage.total)}</span>
          </div> : <p>{page ? '暂时无法读取' : '—'}</p>}
        </div>
      </div>
      <div className="library-types">
        <div className="library-total">
          {trash ? '回收站占用' : view === 'all' ? '可见文件大小' : '原件大小'}
          <strong>{page ? bytes(total) : '—'}</strong>
        </div>
        <div className="library-bar" aria-hidden="true">
          {Object.keys(types).map(key => {
            const size = page?.totals[key] ?? 0
            return size > 0 && <span key={key} data-kind={key} style={{ flexGrow: size }} />
          })}
        </div>
        <div className="library-legend">
          {Object.entries(types).map(([key, type]) => <button key={key} data-kind={key}
            aria-pressed={kind === key} onClick={() => { setKind(kind === key ? '' : key); setOffset(0) }}>
            <i />{type.label}<span>{page ? bytes(page.totals[key] ?? 0) : '—'}</span>
          </button>)}
        </div>
      </div>
    </div>
    <section className="panel library-list" ref={listStart}>
      <div className="library-tabs">
        {Object.entries(views).map(([key, label]) => <button key={key} aria-pressed={view === key}
          onClick={() => switchView(key)}>
          {key === 'trash' && <Trash2 size={15} />}{label}
          {key === 'staged' && !!page?.staged_count && <small>{page.staged_count}</small>}
          {key === 'trash' && !!page?.trash_count && <small>{bytes(page.trash_bytes)}</small>}
        </button>)}
      </div>
      <div className="library-tools">
        <label className="claim-search">
          <Search size={16} />
          <input type="search" aria-label="搜索文件" placeholder={expenses ? '搜索用途、凭证、申请人或小组' : '搜索文件名、任务、报销或上传人'} maxLength={180}
            value={query} onChange={event => { setQuery(event.target.value); setOffset(0) }} />
        </label>
        <select aria-label="文件类型" value={kind} onChange={event => { setKind(event.target.value); setOffset(0) }}>
          <option value="">全部类型</option>
          {Object.entries(types).map(([key, type]) => <option key={key} value={key}>{type.label}</option>)}
        </select>
        <select aria-label="排序方式" value={order} onChange={event => { setOrder(event.target.value); setOffset(0) }}>
          <option value="recent">{trash ? '最近移除' : expenses ? '最近提交' : '最新上传'}</option>
          <option value="size">从大到小</option>
        </select>
        {list.isPlaceholderData ? <span role="status">更新中…</span> :
          page && <span>{page.count} 个文件{filtered && ' · ' + bytes(page.bytes)}</span>}
      </div>
      {view === 'staged' && <p className="library-note">仅你可见，上传 24 小时后过期。清理前请检查正在编辑的草稿。</p>}
      {trash && <p className="library-note">文件保留 7 天，仍占用空间。永久删除原任务或评论时，对应附件一并删除。</p>}
      {notice && <div className="library-note" role={change.data === 202 ? 'alert' : 'status'}>
        {change.data === 202 ? <AlertCircle size={16} /> : <CheckCircle2 size={16} />}<span>{notice}</span>
        {change.variables?.action === 'trash' && <button onClick={() => switchView('trash')}>查看回收站</button>}
        <button aria-label="关闭提示" onClick={() => setNotice('')}><X size={15} /></button>
      </div>}
      {download.isError && !file && <p role="alert">下载失败，请刷新后重试。</p>}
      {list.isError && <p role="alert">{errorMessage(list.error)} <button onClick={() => list.refetch()}>重新加载</button></p>}
      {list.isPending && <p className="library-empty" role="status">正在读取文件…</p>}
      {page && !list.isPlaceholderData && !offset && !page.items.length && <div className="library-empty">
        <FolderOpen size={34} />
        <p>{filtered ? '没有符合条件的文件' : trash ? '回收站为空' : view === 'staged' ? '没有未提交的文件'
          : expenses ? '暂无可查看的报销凭证' : '暂无文件'}</p>
        {filtered && <button className="text-brand" onClick={() => switchView(view)}>清除筛选</button>}
      </div>}
      {!!page?.items.length && <div className="file-row file-heading">
        <span>文件名</span><span>{expenses ? '报销单' : '来源'}</span><span>{trash ? '移除人' : expenses ? '申请人' : '上传人'}</span>
        <span>{showExpiry ? '到期时间' : expenses ? '提交时间' : '上传时间'}</span><span>大小</span><span>操作</span>
      </div>}
      {page?.items.map(item => <div className="file-row" inert={list.isPlaceholderData}
        key={(item.legacy ? 'entry' : 'file') + item.id}>
        <button className="file-name" onClick={() => show(item, 'details')} title={item.filename}>
          <FileIcon kind={item.kind} /><span>{item.filename}</span>
        </button>
        {item.source === 'staged' ? <span className="file-origin">未提交 · 仅自己可见</span>
          : <button className="file-origin" title={item.title} aria-label={'查看来源 ' + item.filename}
            onClick={() => source(item)}>
            <span>{item.source === 'expense' ? item.group : item.title}</span><ArrowUpRight size={13} />
            <small>{item.source === 'expense' ? '报销 · ' + statuses[item.status] : sources[item.source]}</small>
          </button>}
        <span className="file-person">{item.removed_by ?? item.uploader}</span>
        <span className="file-date">{showExpiry && item.expires_at
          ? <>{date(item.expires_at)}<span> 到期</span></> : date(item.created_at)}</span>
        <span className="file-size">{bytes(item.size)}</span>
        <div className="file-actions">{actions(item)}</div>
      </div>)}
      {page && page.count > pageSize && <div className="library-pagination">
        <Button variant="ghost" disabled={list.isPlaceholderData || !offset}
          onClick={() => changePage(offset - pageSize)}>上一页</Button>
        {offset / pageSize + 1} / {Math.ceil(page.count / pageSize)}
        <Button variant="ghost" disabled={list.isPlaceholderData || offset + pageSize >= page.count}
          onClick={() => changePage(offset + pageSize)}>下一页</Button>
      </div>}
    </section>
    {outdated && <Modal title="需要重新确认" close={() => !change.isPending && setSelection(undefined)}>
      <div className="file-info">
        <p role="alert">{change.isError ? errorMessage(change.error) : list.isError
          ? '暂时无法核实文件状态，请返回列表重新加载。'
          : '文件列表或来源已更新，请返回列表重新选择文件。'}</p>
        <Button disabled={change.isPending} onClick={() => setSelection(undefined)}>返回列表</Button>
      </div>
    </Modal>}
    {file && action && !outdated && <Modal title={action === 'details' ? '文件详情' : changes[action] + '？'}
      close={() => !change.isPending && setSelection(undefined)}>
      <div className="file-info">
        <div className="file-identity">
          <FileIcon kind={file.kind} /><div><strong>{file.filename}</strong>
            <p>{bytes(file.size)} · {file.uploader} · {date(file.created_at)}{file.source === 'expense' && ' 提交'}</p>
          </div>
        </div>
        {action === 'details' && <FilePreview file={file} />}
        {file.source === 'staged' ? <p>未提交 · 仅自己可见</p> :
          <button className="file-link" disabled={change.isPending} onClick={() => source(file)}>
            {file.source === 'expense' ? '查看报销单' : sources[file.source]} · {file.title} <ArrowUpRight size={15} />
          </button>}
        {file.expires_at && <p>{trash ? '回收站保留至 ' : '上传有效至 '}{date(file.expires_at)}</p>}
        {action === 'details' ? <>
          {file.reason && <p className="file-protection"><LockKeyhole size={15} />{file.reason}</p>}
          {trash && !file.reason && !file.can_purge && <p>只有将文件移入回收站的成员可以提前彻底删除。</p>}
          {trash && file.size === null && <p role="alert">原件缺失，暂时无法恢复。请联系管理员检查存储。</p>}
          {download.isError && <p role="alert">下载失败，请刷新后重试。</p>}
          <div className="file-actions">{actions(file, true)}</div>
        </> : <>
          <p>{impact(action, file)}</p>
          {change.isError && <p role="alert">{errorMessage(change.error)}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" disabled={change.isPending} onClick={() => setSelection(undefined)}>取消</Button>
            <Button disabled={change.isPending || change.isError}
              className={action === 'restore' ? '' : 'bg-red-600 hover:bg-red-700'}
              onClick={() => change.mutate({ action, file })}>
              {change.isPending ? '处理中…' : action === 'restore' ? '确认恢复' : changes[action]}
            </Button>
          </div>
        </>}
      </div>
    </Modal>}
  </section>
}
