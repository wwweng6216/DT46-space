import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { ChevronRight, Download, FileText, ReceiptText } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import { amountInCents, expenseTotals, statuses, useExpenseSummary, type Claim, type useExpenses } from './expenses'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'

const money = (cents: number) => '¥' + (cents / 100).toLocaleString('zh-CN', {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
})
const colors = { pending: 'color-2', approved: 'color-0', rejected: 'late', paid: 'color-1' }
const evidence = { invoice: '发票', payment: '付款截图' }
const actions = { approve: '审核通过', reject: '驳回申请', pay: '标记已打款' }
type Decision = keyof typeof actions

function Evidence({ id, kind }: { id: string; kind: keyof typeof evidence }) {
  const token = useAuth(state => state.token)
  const [url, setUrl] = useState('')
  const file = useQuery({
    queryKey: ['evidence', id, kind],
    gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Blob>('/expenses/' + id + '/' + kind, {
      responseType: 'blob', signal, headers: { Authorization: 'Bearer ' + token },
    })).data,
  })
  useEffect(() => {
    if (!file.data) return
    const src = URL.createObjectURL(file.data)
    setUrl(src)
    return () => URL.revokeObjectURL(src)
  }, [file.data])
  return (
    <div className="min-w-0 flex-1">
      <p className="mb-2 text-sm text-slate-500">{evidence[kind]}</p>
      {file.isError && <p role="alert">无法读取凭证</p>}
      {file.isLoading && <p role="status">正在加载…</p>}
      {url && (file.data?.type === 'application/pdf' ? (
        <div className="flex h-32 flex-col items-center justify-center gap-3 rounded-lg bg-slate-50 text-sm">
          <a href={url} target="_blank" rel="noreferrer" className="text-brand flex items-center gap-1">
            <FileText size={16} />查看 PDF
          </a>
          <a href={url} download={'发票-' + id + '.pdf'} className="flex items-center gap-1 text-slate-600">
            <Download size={15} />下载原件
          </a>
        </div>
      ) : (
        <a href={url} target="_blank" rel="noreferrer" title="查看大图">
          <img className="h-32 w-full rounded-lg bg-slate-50 object-contain" src={url} alt={evidence[kind]} />
        </a>
      ))}
    </div>
  )
}

function ClaimForm({ groups, initial, submit, busy }: {
  groups: string[]; initial: string; submit: (data: FormData) => void; busy: boolean
}) {
  const [id] = useState(() => crypto.randomUUID())
  return (
    <form className="grid gap-4" onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      data.set('id', id)
      submit(data)
    }}>
      <label>报销用途<input name="title" required maxLength={120} placeholder="例如，步兵底盘加工费" /></label>
      <div className="grid grid-cols-2 gap-3">
        <label>金额（元）<input name="amount" required inputMode="decimal" placeholder="0.00" /></label>
        <label>所属小组<select name="group" defaultValue={initial} required>
          {groups.map(name => <option key={name}>{name}</option>)}
        </select></label>
      </div>
      <fieldset className="grid min-w-0 gap-3">
        <legend className="mb-2 text-sm text-slate-500">发票和付款截图至少上传一份</legend>
        <label>发票（仅 PDF，最大 8 MB）<input name="invoice" type="file" accept=".pdf,application/pdf" /></label>
        <label>付款截图<input name="payment" type="file" accept="image/jpeg,image/png,image/webp" /></label>
      </fieldset>
      <Button disabled={busy}>{busy ? '正在处理凭证…' : '提交申请'}</Button>
    </form>
  )
}

async function compressImage(file: File) {
  if (file.size > 25 * 1024 * 1024) throw new Error('单张图片请控制在 25 MB 以内。')
  const image = await createImageBitmap(file).catch(() => {
    throw new Error('图片读取失败，请选择 JPG、PNG 或 WebP 图片。')
  })
  try {
    const canvas = document.createElement('canvas')
    const context = canvas.getContext('2d', { alpha: false })
    if (!context) throw new Error('当前浏览器无法处理图片。')
    const longest = Math.max(image.width, image.height)
    for (const limit of [2560, 2000, 1600, 1280, 960]) {
      const scale = Math.min(1, limit / longest)
      canvas.width = Math.max(1, Math.round(image.width * scale))
      canvas.height = Math.max(1, Math.round(image.height * scale))
      context.fillStyle = 'white'
      context.fillRect(0, 0, canvas.width, canvas.height)
      context.drawImage(image, 0, 0, canvas.width, canvas.height)
      for (const quality of [0.92, 0.8, 0.65]) {
        const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/jpeg', quality))
        if (blob && blob.size <= 300 * 1024) return blob
      }
    }
    throw new Error('图片压缩后仍超过 300 KB，请裁剪后重试。')
  } finally {
    image.close()
  }
}

async function submission(data: FormData) {
  const cents = amountInCents(String(data.get('amount')).trim())
  if (!cents) throw new Error('请输入大于 0 的金额，最多 7 位整数、2 位小数。')
  if (!String(data.get('title')).trim()) throw new Error('请填写报销用途。')
  data.set('cents', String(cents))
  data.delete('amount')
  const invoice = data.get('invoice')
  if (invoice instanceof File && invoice.name) {
    if (invoice.size > 8 * 1024 * 1024) throw new Error('发票 PDF 不能超过 8 MB。')
    if (!/\.pdf$/i.test(invoice.name) || await invoice.slice(0, 5).text() !== '%PDF-') {
      throw new Error('发票仅支持 PDF 文件，请重新选择。')
    }
  } else {
    data.delete('invoice')
  }
  const payment = data.get('payment')
  if (payment instanceof File && payment.size) data.set('payment', await compressImage(payment), 'payment.jpg')
  else data.delete('payment')
  if (!data.has('invoice') && !data.has('payment')) throw new Error('请上传 PDF 发票或付款截图。')
  return data
}

function ClaimDetail({ item, review, decide, busy }: {
  item: Claim; review: boolean; decide: (action: Decision, reason: string) => void; busy: boolean
}) {
  const [action, setAction] = useState<Decision>()
  const [reason, setReason] = useState('')
  return (
    <div className="grid gap-4">
      <div>
        <div className="flex items-center justify-between">
          <strong className="text-2xl">{money(item.cents)}</strong>
          <span className={'tag ' + colors[item.status]}>{statuses[item.status]}</span>
        </div>
        <h3 className="mt-2 font-semibold break-all">{item.title}</h3>
        <p className="mt-1 text-sm text-slate-500">{item.applicant} · {item.group} · {item.created_at}</p>
      </div>
      <div className="flex gap-3">
        {item.invoice && <Evidence id={item.id} kind="invoice" />}
        {item.payment && <Evidence id={item.id} kind="payment" />}
      </div>
      {item.reviewed_at && <div className="grid gap-2 rounded-xl bg-slate-50 p-3 text-sm">
        <p>{item.reviewer} {item.status === 'rejected' ? '驳回申请' : '审核通过'} · {item.reviewed_at}</p>
        {item.reason && <p className="break-all whitespace-pre-wrap text-red-700">{item.reason}</p>}
        {item.paid_at && <p>{item.payer} 登记打款 · {item.paid_at}</p>}
      </div>}
      {review && !action && item.status === 'pending' && (
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => setAction('reject')}>驳回申请</Button>
          <Button onClick={() => setAction('approve')}>审核通过</Button>
        </div>
      )}
      {review && !action && item.status === 'approved' && (
        <Button onClick={() => setAction('pay')}>标记已打款</Button>
      )}
      {review && action && (
        <form className="grid gap-3" onSubmit={event => { event.preventDefault(); decide(action, reason) }}>
          {action === 'reject' && <label>驳回原因<input required maxLength={500} value={reason}
            onChange={event => setReason(event.target.value)} placeholder="请说明需补充的材料" /></label>}
          {action === 'pay' && <p>请确认已向 {item.applicant} 线下支付 {money(item.cents)}。此操作仅登记打款结果。</p>}
          {action === 'approve' && <p>确认通过 {item.applicant} 的 {money(item.cents)} 报销申请？</p>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" disabled={busy} onClick={() => setAction(undefined)}>取消</Button>
            <Button disabled={busy || (action === 'reject' && !reason.trim())}>确认{actions[action]}</Button>
          </div>
        </form>
      )}
    </div>
  )
}

function BudgetSummary({ user }: { user: Profile }) {
  const summary = useExpenseSummary(user)
  return (
    <details className="claim-totals mt-5 max-h-72 overflow-auto rounded-xl bg-slate-50 p-4" open>
      <summary className="font-medium">战队预算 · 按打款月份和小组汇总</summary>
      {summary.isLoading && <p className="mt-2" role="status">正在加载汇总…</p>}
      {summary.isError && <p className="mt-2" role="alert">{errorMessage(summary.error)} <button
        className="text-brand" onClick={() => summary.refetch()}>重试</button></p>}
      {summary.isSuccess && !summary.data.length && <p className="mt-2">暂无打款记录</p>}
      {summary.isSuccess && summary.data.map(row => (
        <div key={row.month + row.group}>
          <span className="break-all">{row.month}　{row.group}</span><strong>{money(row.cents)}</strong>
        </div>
      ))}
    </details>
  )
}

type Props = { user: Profile; groups: string[]; list: ReturnType<typeof useExpenses> }

export default function Expenses({ user, groups, list }: Props) {
  const [params, setParams] = useSearchParams()
  const client = useQueryClient()
  const token = useAuth(state => state.token)
  const headers = { Authorization: 'Bearer ' + token }
  const finance = !!user.finance
  const status = params.get('status') || ''
  const group = params.get('team') || ''
  const month = params.get('month') || ''
  const id = params.get('expense')
  const rows = list.isError ? [] : list.data ?? []
  const current = rows.find(item => item.id === id)
  const dateLabel = status === 'paid' ? '打款月份' : '提交月份'
  const dateOf = (item: Claim) => (status === 'paid' ? item.paid_at : item.created_at)?.slice(0, 7)
  const months = [...new Set(rows.map(dateOf).filter((value): value is string => !!value))].sort().reverse()
  const filtered = rows.filter(item => (!group || item.group === group) && (!status || item.status === status)
    && (!month || dateOf(item) === month))
  const totals = expenseTotals(filtered)
  const sum = (state: string) => filtered.reduce((total, item) => total + (item.status === state ? item.cents : 0), 0)
  const [message, setMessage] = useState('')
  function change(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (key === 'status' && (status === 'paid') !== (value === 'paid')) next.delete('month')
    if (value) next.set(key, value)
    else next.delete(key)
    setMessage('')
    save.reset()
    setParams(next, { replace: true })
  }
  const save = useMutation({
    async mutationFn(input: FormData | { action: Decision; reason: string }) {
      if (input instanceof FormData) {
        return (await api.post<Claim>('/expenses', await submission(input), { headers, timeout: 90000 })).data
      }
      return (await api.post<Claim>('/expenses/' + id, input, { headers })).data
    },
    async onSuccess(item) {
      await list.refetch()
      if (item.status === 'paid') void client.invalidateQueries({ queryKey: ['expense-summary', user.id] })
      void client.invalidateQueries({ queryKey: ['feed', user.id] })
      setMessage(item.title + ' · ' + statuses[item.status])
      const next = id === 'new' ? new URLSearchParams() : new URLSearchParams(params)
      next.delete('expense')
      setParams(next, { replace: true })
    },
    onError() { void list.refetch() },
  })
  const download = useMutation({
    async mutationFn() {
      const result = await api.get('/expenses/export', {
        headers, responseType: 'blob', params: { month, group, status },
      })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(result.data)
      link.download = ['DT46报销', month, group].filter(Boolean).join('-') + '.xlsx'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    },
  })
  return (
    <section className="panel listing claims">
      {user.budget && <BudgetSummary user={user} />}
      <div className="flex flex-wrap items-center justify-between gap-2 py-5">
        <h2 className="text-lg font-semibold">{finance ? '战队报销' : '我的报销'}</h2>
        {finance && <Button variant="outline" disabled={download.isPending || !filtered.length}
          onClick={() => download.mutate()}><Download size={15} />导出 Excel</Button>}
      </div>
      <div className="claim-filters">
        <select aria-label="审核状态" value={status} onChange={event => change('status', event.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(statuses).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <select aria-label="报销小组" value={group} onChange={event => change('team', event.target.value)}>
          <option value="">全部小组</option>
          {[...new Set([...groups, ...rows.map(item => item.group)])].map(name => <option key={name}>{name}</option>)}
        </select>
        <select aria-label={dateLabel} value={month} onChange={event => change('month', event.target.value)}>
          <option value="">{dateLabel}</option>
          {months.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
      </div>
      {list.isError && <p role="alert">{errorMessage(list.error)} <button className="text-brand"
        onClick={() => list.refetch()}>重试</button></p>}
      {download.isError && <p role="alert">导出失败，请刷新后重试。</p>}
      {message && <p className="mb-3 break-all text-emerald-700" role="status">{message}</p>}
      {list.isLoading && <p role="status">正在加载报销记录…</p>}
      {list.isSuccess && !filtered.length && (
        <div className="first-task"><ReceiptText />
          <p>{rows.length ? '没有符合筛选条件的单据' : '暂无报销记录'}</p>
          {rows.length ? <Button variant="outline" onClick={() => setParams({})}>重置筛选</Button> :
            <Button variant="outline" onClick={() => change('expense', 'new')}>提交第一笔报销</Button>}
        </div>
      )}
      {!!filtered.length && <>
        <div className="claim-summary">
          {([['待审核', 'pending'], ['待打款', 'approved'], ['已打款', 'paid']]).map(([label, state]) => (
            <div key={state}><span>{label}</span><strong>{money(sum(state))}</strong></div>
          ))}
        </div>
        {totals.length > 0 && <details className="claim-totals">
          <summary>筛选结果 · 按打款月份和小组汇总</summary>
          {totals.map(row => <div key={row.month + row.group}>
            <span>{row.month}　{row.group}</span><strong>{money(row.cents)}</strong>
          </div>)}
        </details>}
        <p className="my-3 text-sm text-slate-500">共 {filtered.length} 笔{month && ' · ' + dateLabel + ' ' + month}</p>
        {filtered.map(item => (
          <button className="expense claim-row" key={item.id} onClick={() => change('expense', item.id)}>
            <span className="min-w-0 flex-1">
              <span className="block truncate font-medium">{item.title}</span>
              <span className="mt-1 block truncate text-xs text-slate-500">
                {item.applicant} · {item.group} · {item.created_at.slice(0, 10)}
              </span>
            </span>
            <strong>{money(item.cents)}</strong>
            <span className={'tag ' + colors[item.status]}>{statuses[item.status]}</span>
            <ChevronRight size={15} className="shrink-0 text-slate-500" />
          </button>
        ))}
      </>}
      {id && <Modal title={id === 'new' ? '申请报销' : '报销详情'}
        close={() => { if (!save.isPending) change('expense', '') }}>
        {id === 'new' ? (
          <ClaimForm groups={groups} initial={user.departments?.[0] || groups[0]} busy={save.isPending}
            submit={data => save.mutate(data)} />
        ) : current ? (
          <ClaimDetail key={id + current.status} item={current} busy={save.isPending}
            review={finance && current.applicant_id !== user.id}
            decide={(action, reason) => save.mutate({ action, reason })} />
        ) : <p>{list.isLoading ? '正在加载…' : '单据不存在或当前账号无权查看。'}</p>}
        {save.isError && <p className="mt-3 text-red-700" role="alert">{errorMessage(save.error)}</p>}
      </Modal>}
    </section>
  )
}
