import { useEffect, useMemo, useRef, useState } from 'react'
import { isAxiosError } from 'axios'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { ChevronRight, Download, FileText, ReceiptText, Search } from 'lucide-react'
import { api, errorMessage, useAuth, type Profile } from './auth'
import {
  amountInCents, applyClaimResult, duplicateInvoices, evidence, expenseListKey, expenseTotals, invoiceEdit, matchesClaim,
  receiptPrices, statuses, useExpenseSummary,
  type Claim, type InvoiceFields, type useExpenses,
} from './expenses'
import { Button } from './components/ui/button'
import { Modal } from './components/ui/dialog'

const money = (cents: number) => '¥' + (cents / 100).toLocaleString('zh-CN', {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
})
const colors = { pending: 'color-2', approved: 'color-0', rejected: 'late', paid: 'color-1' }
const priceLabels = { payment: '支付价', purchase: '购买价' }
const sources = { pdf: '已从 PDF 识别', manual: '已手动填写', none: '未识别到发票字段' }
type InvoiceBody = ReturnType<typeof invoiceEdit>
const decimal = (value?: number | null) => value == null ? '' : (value / 100).toFixed(2)
const moneyPattern = '-?[0-9]{1,9}([.][0-9]{1,2})?'
const actions = { approve: '审核通过', reject: '驳回申请', pay: '标记已打款' }
type Decision = keyof typeof actions
type DetailMode = Decision | 'delete' | 'invoice'

function Evidence({ id, version, kind }: { id: string; version: number; kind: keyof typeof evidence }) {
  const token = useAuth(state => state.token)
  const [url, setUrl] = useState('')
  const file = useQuery({
    queryKey: ['evidence', id, kind, version],
    gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Blob>('/expenses/' + id + '/' + kind, {
      responseType: 'blob', params: { version }, signal, headers: { Authorization: 'Bearer ' + token },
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

function InvoiceInputs({ fields, busy }: { fields: InvoiceFields | null; busy: boolean }) {
  const [rowCount, setRowCount] = useState(fields?.items.length || 1)
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <label>发票号码<input name="number" maxLength={40} defaultValue={fields?.number ?? ''} /></label>
        <label>开票日期<input name="issued_on" type="date" max="9999-12-31" defaultValue={fields?.issued_on ?? ''} /></label>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <label>购买方<input name="buyer_name" maxLength={200} defaultValue={fields?.buyer_name ?? ''} /></label>
        <label>购买方税号<input name="buyer_tax_id" maxLength={40} defaultValue={fields?.buyer_tax_id ?? ''} /></label>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <label>销售方<input name="seller_name" maxLength={200} defaultValue={fields?.seller_name ?? ''} /></label>
        <label>销售方税号<input name="seller_tax_id" maxLength={40} defaultValue={fields?.seller_tax_id ?? ''} /></label>
      </div>
      {Array.from({ length: rowCount }, (_, index) => {
        const line = fields?.items[index]
        return (
          <fieldset key={index} className="grid min-w-0 grid-cols-2 gap-3 border-t border-slate-200 pt-3">
            <label>项目 {index + 1}<input name="item_name" maxLength={200} defaultValue={line?.name ?? ''} /></label>
            <label>数量<input name="quantity" inputMode="decimal" pattern="-?[0-9]{1,15}([.][0-9]{1,15})?"
              defaultValue={line?.quantity ?? ''} /></label>
            <label>单价（元）<input name="unit_price" inputMode="decimal" pattern={moneyPattern}
              defaultValue={line?.unit_price ?? ''} /></label>
            <label>金额（元）<input name="item_amount" inputMode="decimal" pattern={moneyPattern}
              defaultValue={line?.amount ?? ''} /></label>
          </fieldset>
        )
      })}
      {rowCount < 20 && <Button type="button" variant="outline" disabled={busy} onClick={() => setRowCount(rowCount + 1)}>
        添加项目
      </Button>}
      {rowCount > 1 && <p className="text-xs text-slate-500">清空一行的所有字段即可删除该项目。</p>}
      <div className="grid grid-cols-2 gap-3">
        <label>不含税合计（元）<input name="amount" inputMode="decimal" pattern={moneyPattern}
          defaultValue={decimal(fields?.amount_cents)} /></label>
        <label>税额（元）<input name="tax" inputMode="decimal" pattern={moneyPattern}
          defaultValue={decimal(fields?.tax_cents)} /></label>
        <label className="col-span-2">价税合计（元）<input name="total" inputMode="decimal" pattern="[0-9]{1,9}([.][0-9]{1,2})?"
          defaultValue={decimal(fields?.total_cents)} /></label>
      </div>
    </>
  )
}

function InvoiceForm({ fields, submit, busy, blocked, cancel }: {
  blocked: boolean
  fields: InvoiceFields | null; submit: (body: InvoiceBody) => void; busy: boolean; cancel: () => void
}) {
  return (
    <form className="grid gap-3" onSubmit={event => {
      event.preventDefault()
      if (busy || blocked) return
      submit(invoiceEdit(new FormData(event.currentTarget)))
    }}>
      <fieldset className="grid min-w-0 gap-3" disabled={busy}>
        <InvoiceInputs fields={fields} busy={busy} />
      </fieldset>
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" disabled={busy} onClick={cancel}>取消</Button>
        <Button disabled={busy || blocked}>{busy ? '正在保存…' : '保存发票信息'}</Button>
      </div>
    </form>
  )
}

function InvoicePanel({ item, canEdit, editing, setEditing, submit, recognize, busy, blocked }: {
  blocked: boolean
  recognize: () => void
  item: Claim; canEdit: boolean; editing: boolean; setEditing: (value: boolean) => void
  submit: (body: InvoiceBody) => void; busy: boolean
}) {
  const fields = item.invoice_fields
  const lines = fields?.items ?? []
  return (
    <section className="invoice-fields" aria-label="发票信息">
      <div className="flex items-center justify-between gap-2">
        <h4 className="font-medium">发票信息
          {fields && <span className="ml-2 text-xs font-normal text-slate-500">{sources[fields.source]}</span>}
        </h4>
        {canEdit && !editing && (
          <Button variant="ghost" className="h-8 shrink-0 px-2" disabled={busy}
            onClick={() => setEditing(true)}>
            {fields && fields.source !== 'none' ? '修正发票信息' : '填写发票信息'}
          </Button>
        )}
      </div>
      {canEdit && !editing && item.invoice && !fields && (
        <Button className="mt-2" variant="outline" disabled={busy || blocked} onClick={recognize}>识别原发票 PDF</Button>
      )}
      {editing ? (
        <div className="mt-3">
          <InvoiceForm fields={fields} submit={submit} busy={busy} blocked={blocked}
            cancel={() => setEditing(false)} />
        </div>
      ) : fields ? (
        <dl className="mt-2 grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
          <div><dt>发票号码</dt><dd>{fields.number ?? '—'}</dd></div>
          <div><dt>开票日期</dt><dd>{fields.issued_on ?? '—'}</dd></div>
          <div><dt>购买方</dt><dd>{fields.buyer_name ?? '—'}{fields.buyer_tax_id && ' · ' + fields.buyer_tax_id}</dd></div>
          <div><dt>销售方</dt><dd>{fields.seller_name ?? '—'}{fields.seller_tax_id && ' · ' + fields.seller_tax_id}</dd></div>
          <div><dt>价税合计</dt><dd>{fields.total_cents == null ? '—' : money(fields.total_cents)}</dd></div>
          {fields.amount_cents != null && <div><dt>不含税合计</dt><dd>{money(fields.amount_cents)}</dd></div>}
          {fields.tax_cents != null && <div><dt>税额</dt><dd>{money(fields.tax_cents)}</dd></div>}
        </dl>
      ) : (
        <p className="mt-2 text-sm text-slate-500">{item.invoice ? '原件已保存，暂无发票明细。' : '未上传发票 PDF。'}</p>
      )}
      {!editing && fields?.total_cents != null && fields.total_cents !== item.cents && (
        <p className="mt-2 text-sm font-medium text-amber-700" role="status">
          发票价税合计与申请金额相差 {money(Math.abs(fields.total_cents - item.cents))}，请核对。
        </p>
      )}
      {!editing && fields?.source === 'none' && (
        <p className="mt-2 text-sm text-slate-500">请核对 PDF 原件。{canEdit && '可手动补填发票信息。'}</p>
      )}
      {!editing && !!lines.length && (
        <table className="mt-3 w-full text-sm">
          <thead>
            <tr><th className="text-left font-normal text-slate-500">项目</th>
              <th className="text-left font-normal text-slate-500">数量</th>
              <th className="text-left font-normal text-slate-500">单价</th>
              <th className="text-left font-normal text-slate-500">金额</th></tr>
          </thead>
          <tbody>
            {lines.map((line, index) => (
              <tr key={index}>
                <td className="break-all">{line.name ?? '—'}</td>
                <td>{line.quantity ?? '—'}</td>
                <td>{line.unit_price ?? '—'}</td>
                <td>{line.amount ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

function ReceiptInput({ kind, claim }: { kind: keyof typeof priceLabels; claim?: Claim }) {
  const token = useAuth(state => state.token)
  const initial = decimal(claim?.[`${kind}_cents`])
  const [amount, setAmount] = useState(initial)
  const [options, setOptions] = useState<string[]>([])
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => () => URL.revokeObjectURL(preview), [preview])

  async function recognize(file?: File, original = false) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    setOptions([])
    setPreview('')
    setMessage('')
    if (!original) setAmount(file ? '' : initial)
    if (!file && !original) return
    setMessage('正在识别…')
    try {
      const image = file ? await compressImage(file) : (await api.get<Blob>(
        '/expenses/' + claim?.id + '/' + kind, {
          signal, headers: { Authorization: 'Bearer ' + token }, params: { version: claim?.version }, responseType: 'blob',
        })).data
      if (signal.aborted) return
      setPreview(URL.createObjectURL(image))
      const { readReceipt } = await import('./receiptOcr')
      const text = await readReceipt(image, signal)
      if (signal.aborted) return
      const prices = receiptPrices(text, kind)
      setOptions(prices)
      setMessage(prices.length ? '核对后点选金额' : '未识别到金额，请手填')
    } catch {
      if (!signal.aborted) setMessage('识别失败，请核对图片并手填')
    }
  }

  return (
    <div className="grid min-w-0 content-start gap-2">
      <label>{evidence[kind]}<input type="file" name={kind} accept="image/jpeg,image/png,image/webp"
        onChange={event => void recognize(event.target.files?.[0])} /></label>
      {claim?.[kind] && !preview && !message && <button type="button" className="text-left text-sm text-brand"
        onClick={() => void recognize(undefined, true)}>识别原{evidence[kind]}</button>}
      {preview && <a href={preview} target="_blank" rel="noreferrer">
        <img className="h-28 w-full rounded-lg bg-slate-50 object-contain" alt={evidence[kind]} src={preview} />
      </a>}
      <label>{priceLabels[kind]}（元）<input name={kind + '_cents'} value={amount} inputMode="decimal"
        placeholder="选填" onChange={event => setAmount(event.target.value)} /></label>
      {message && <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500" role="status">
        {message}
        {options.map(value => <button key={value} type="button" className="rounded border px-2 py-1 text-sm text-brand"
          onClick={() => setAmount(value)}>¥{value}</button>)}
      </div>}
    </div>
  )
}

function ClaimForm({ groups, initial, claim, submit, busy, blocked = false, canResubmit = false }: {
  blocked?: boolean
  groups: string[]; initial: string; claim?: Claim; busy: boolean; canResubmit?: boolean
  submit: (data: FormData, resubmit: boolean) => void
}) {
  const token = useAuth(state => state.token)
  const [id] = useState(() => crypto.randomUUID())
  const names = claim && !groups.includes(claim.group) ? [claim.group, ...groups] : groups
  const [amount, setAmount] = useState(decimal(claim?.cents))
  const autoAmount = useRef(!claim)
  const [fields, setFields] = useState(claim?.invoice_fields ?? null)
  const [showFields, setShowFields] = useState(!!fields)
  const [dirty, setDirty] = useState(false)
  const [reading, setReading] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function preview(file?: File) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setError('')
    setDirty(false)
    setFields(file ? null : claim?.invoice_fields ?? null)
    setShowFields(!!file || !!claim?.invoice_fields)
    if (autoAmount.current) setAmount('')
    setReading(!!file)
    if (!file) return
    try {
      await validateInvoice(file)
      const body = new FormData()
      body.set('invoice', file)
      const { data } = await api.post<InvoiceFields>('/expenses/invoice-preview', body, {
        headers: { Authorization: 'Bearer ' + token }, signal: controller.signal, timeout: 90000,
      })
      if (controller.signal.aborted) return
      setFields(data)
      if (autoAmount.current && data.total_cents && data.total_cents > 0 && data.total_cents <= 999999999) {
        setAmount(decimal(data.total_cents))
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(errorMessage(err))
    } finally {
      if (!controller.signal.aborted) setReading(false)
    }
  }

  return (
    <form className="grid gap-4" onSubmit={event => {
      event.preventDefault()
      if (reading || busy || blocked) return
      const form = new FormData(event.currentTarget)
      const data = new FormData()
      for (const key of ['title', 'group', 'payment', 'purchase', 'payment_cents', 'purchase_cents', 'invoice']) {
        const value = form.get(key)
        if (value !== null) data.set(key, value)
      }
      data.set('amount', amount)
      if (dirty) data.set('invoice_edit', JSON.stringify(invoiceEdit(form)))
      if (claim) data.set('version', String(claim.version))
      else data.set('id', id)
      const button = (event.nativeEvent as SubmitEvent).submitter
      submit(data, button?.getAttribute('value') === 'resubmit')
    }}>
      {claim?.reason && <p className="break-all rounded-lg bg-red-50 p-3 text-sm text-red-900">驳回原因　{claim.reason}</p>}
      <label>报销用途<input name="title" required disabled={busy} maxLength={120} defaultValue={claim?.title}
        placeholder="例如，步兵底盘加工费" /></label>
      <div className="grid grid-cols-2 gap-3">
        <label>报销金额（元）<input name="claim_amount" required disabled={busy} inputMode="decimal" placeholder="0.00"
          value={amount} onChange={e => { setAmount(e.target.value); autoAmount.current = !e.target.value }} /></label>
        <label>所属小组<select name="group" defaultValue={claim?.group ?? initial} required disabled={busy}>
          {names.map(name => <option key={name}>{name}</option>)}
        </select></label>
      </div>
      <fieldset className="grid min-w-0 gap-3" disabled={busy}>
        <legend className="mb-2 text-sm text-slate-500">
          {claim ? '不重新上传就沿用原有凭证' : '发票和付款截图至少上传一份'}
        </legend>
        <label>发票（仅 PDF，最大 8 MB）<input name="invoice" type="file" accept=".pdf,application/pdf"
          onChange={event => void preview(event.target.files?.[0])} /></label>
        <div className="grid gap-3 sm:grid-cols-2">
          <ReceiptInput kind="payment" claim={claim} />
          <ReceiptInput kind="purchase" claim={claim} />
        </div>
      </fieldset>
      <section className="invoice-fields grid min-w-0 gap-3" aria-label="发票信息">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="font-medium">发票信息</h4>
          {!showFields && <Button type="button" variant="outline" onClick={() => setShowFields(true)}>填写发票信息</Button>}
          {fields && <span className="text-xs text-slate-500">{sources[fields.source]}</span>}
        </div>
        {reading && <p role="status">正在识别 PDF 发票…</p>}
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        {!showFields && <p className="text-sm text-slate-500">选择 PDF 后自动识别，也可手动填写。</p>}
        {showFields && !reading && (
          <fieldset className="grid min-w-0 gap-3" disabled={busy} onChange={() => setDirty(true)}>
            <InvoiceInputs fields={fields} busy={busy} />
          </fieldset>
        )}
      </section>
      <div className="form-actions flex flex-wrap justify-end gap-2">
        <Button disabled={busy || reading || blocked} variant={canResubmit ? 'outline' : 'default'}>
          {busy ? '正在保存…' : claim ? '保存修改' : '提交申请'}
        </Button>
        {canResubmit && <Button value="resubmit" disabled={busy || reading || blocked}>重新提交</Button>}
      </div>
    </form>
  )
}

async function validateInvoice(invoice: File) {
  if (invoice.size > 8 * 1024 * 1024) throw new Error('发票 PDF 不能超过 8 MB。')
  if (!/\.pdf$/i.test(invoice.name) || await invoice.slice(0, 5).text() !== '%PDF-') {
    throw new Error('发票仅支持 PDF 文件，请重新选择。')
  }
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

async function submission(data: FormData, keepEvidence = false) {
  const cents = amountInCents(String(data.get('amount')).trim())
  if (!cents) throw new Error('请输入大于 0 的金额，最多 7 位整数、2 位小数。')
  if (!String(data.get('title')).trim()) throw new Error('请填写报销用途。')
  data.set('cents', String(cents))
  data.delete('amount')
  const invoice = data.get('invoice')
  if (invoice instanceof File && invoice.name) {
    await validateInvoice(invoice)
  } else {
    data.delete('invoice')
  }
  for (const kind of ['payment', 'purchase'] as const) {
    const key = kind + '_cents'
    const value = String(data.get(key) ?? '').trim()
    const price = amountInCents(value, true)
    if (value && price == null) throw new Error(priceLabels[kind] + '请填写非负金额，最多 7 位整数、2 位小数。')
    data.set(key, price == null ? '' : String(price))
    const photo = data.get(kind)
    if (photo instanceof File && photo.size) data.set(kind, await compressImage(photo), kind + '.jpg')
    else data.delete(kind)
  }
  if (!keepEvidence && !data.has('invoice') && !data.has('payment')) {
    throw new Error('请上传 PDF 发票或付款截图。')
  }
  return data
}

function ClaimDetail({ item, related, openClaim, review, canEdit, canRemove, mode, setMode, decide, editInvoice,
  recognize, remove, busy, blocked }: {
  recognize: () => void; remove: () => void
  related: Claim[]; openClaim: (id: string) => void
  item: Claim; review: boolean; canEdit: boolean; canRemove: boolean; blocked: boolean
  mode?: DetailMode; setMode: (mode?: DetailMode | 'revise') => void
  decide: (action: Decision, reason: string) => void; editInvoice: (body: InvoiceBody) => void; busy: boolean
}) {
  const editing = mode === 'invoice'
  const action = mode === 'invoice' ? undefined : mode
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
      {related.length > 0 && (
        <section className="rounded-xl bg-red-50 p-3 text-sm text-red-900" aria-label="同号发票">
          <p className="font-medium">另有 {related.length} 笔报销使用相同发票号码，请核对。</p>
          {related.map(other => (
            <button key={other.id} className="mt-2 flex w-full items-center gap-2 text-left"
              disabled={busy || !!mode} onClick={() => openClaim(other.id)}>
              <span className="min-w-0 flex-1 truncate">{other.applicant} · {other.title}</span>
              <span>{money(other.cents)} · {statuses[other.status]}</span>
              <ChevronRight size={14} />
            </button>
          ))}
        </section>
      )}
      <div className="grid grid-cols-3 gap-2 text-sm">
        <div>发票价<br />{item.invoice_fields?.total_cents == null ? '—' : money(item.invoice_fields.total_cents)}</div>
        <div>支付价<br />{item.payment_cents == null ? '—' : money(item.payment_cents)}</div>
        <div>购买价<br />{item.purchase_cents == null ? '—' : money(item.purchase_cents)}</div>
      </div>
      <div className="flex gap-3">
        {item.invoice && <Evidence id={item.id} version={item.version} kind="invoice" />}
        {item.payment && <Evidence id={item.id} version={item.version} kind="payment" />}
        {item.purchase && <Evidence id={item.id} version={item.version} kind="purchase" />}
      </div>
      <InvoicePanel item={item} canEdit={canEdit && !action} editing={editing} blocked={blocked}
        setEditing={value => setMode(value ? 'invoice' : undefined)} submit={editInvoice} recognize={recognize} busy={busy} />
      {item.reviewed_at && <div className="grid gap-2 rounded-xl bg-slate-50 p-3 text-sm">
        <p>{item.reviewer} {item.status === 'rejected' ? '驳回申请' : '审核通过'} · {item.reviewed_at}</p>
        {item.reason && <p className="break-all whitespace-pre-wrap text-red-700">{item.reason}</p>}
        {item.paid_at && <p>{item.payer} 登记打款 · {item.paid_at}</p>}
      </div>}
      {canEdit && !mode && (item.status === 'pending' || item.status === 'rejected') && (
        <div className="flex flex-wrap justify-end gap-2">
          {canRemove && <Button variant="ghost" className="text-red-700" disabled={busy}
            onClick={() => setMode('delete')}>删除报销</Button>}
          <Button variant={review ? 'outline' : 'default'} disabled={busy} onClick={() => setMode('revise')}>
            {canRemove ? '修改并重新提交' : '修改报销'}
          </Button>
        </div>
      )}
      {canRemove && action === 'delete' && (
        <div className="grid gap-3 rounded-xl bg-red-50 p-3 text-sm text-red-900">
          <p>确认删除这笔 {money(item.cents)} 的报销？全部凭证和相关站内通知将一并删除，无法恢复。</p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" disabled={busy} onClick={() => setMode()}>取消</Button>
            <Button className="bg-red-700 hover:bg-red-800" disabled={busy || blocked} onClick={remove}>确认删除</Button>
          </div>
        </div>
      )}
      {review && !mode && item.status === 'pending' && (
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={() => setMode('reject')}>驳回申请</Button>
          <Button disabled={busy} onClick={() => setMode('approve')}>审核通过</Button>
        </div>
      )}
      {review && !mode && item.status === 'approved' && (
        <Button disabled={busy} onClick={() => setMode('pay')}>标记已打款</Button>
      )}
      {review && action && action !== 'delete' && (
        <form className="grid gap-3" onSubmit={event => {
          event.preventDefault()
          if (!busy && !blocked) decide(action, reason)
        }}>
          {action === 'reject' && <label>驳回原因<input required disabled={busy} maxLength={500} value={reason}
            onChange={event => setReason(event.target.value)} placeholder="请说明需补充的材料" /></label>}
          {action === 'pay' && <p>请确认已向 {item.applicant} 线下支付 {money(item.cents)}。此操作仅登记打款结果。</p>}
          {action === 'approve' && <p>确认通过 {item.applicant} 的 {money(item.cents)} 报销申请？</p>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" disabled={busy} onClick={() => { setReason(''); setMode() }}>取消</Button>
            <Button disabled={busy || blocked || (action === 'reject' && !reason.trim())}>确认{actions[action]}</Button>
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
  const [query, setQuery] = useState('')
  const [onlyDuplicates, setOnlyDuplicates] = useState(false)
  const rows = list.data ?? []
  const duplicates = useMemo(() => duplicateInvoices(finance ? rows : []), [finance, rows])
  const latest = rows.find(item => item.id === id)
  // 编辑与确认始终绑定用户看到的版本，后台刷新只能提示冲突，不能替换提交版本。
  const [draft, setDraft] = useState<{ mode: DetailMode | 'revise'; item: Claim }>()
  const active = latest && draft?.item.id === latest.id ? draft : undefined
  const current = active?.item ?? latest
  const conflict = !!active && active.item.version !== latest?.version
  const blocked = list.isError || conflict
  const dateLabel = status === 'paid' ? '打款月份' : '提交月份'
  const dateOf = (item: Claim) => (status === 'paid' ? item.paid_at : item.created_at)?.slice(0, 7)
  const months = [...new Set(rows.map(dateOf).filter((value): value is string => !!value))].sort().reverse()
  const filtered = rows.filter(item => (!group || item.group === group) && (!status || item.status === status)
    && (!month || dateOf(item) === month) && (!finance || !onlyDuplicates || duplicates.has(item.id))
    && matchesClaim(item, query))
  const totals = expenseTotals(filtered)
  const sum = (state: string) => filtered.reduce((total, item) => total + (item.status === state ? item.cents : 0), 0)
  const [message, setMessage] = useState('')
  function setMode(mode?: DetailMode | 'revise') {
    save.reset()
    setDraft(mode && latest ? { mode, item: latest } : undefined)
  }
  function change(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (key === 'status' && (status === 'paid') !== (value === 'paid')) next.delete('month')
    if (value) next.set(key, value)
    else next.delete(key)
    setMessage('')
    setMode()
    setParams(next, { replace: true })
  }
  const save = useMutation({
    async mutationFn(input: FormData | { revise: string; data: FormData; resubmit: boolean }
      | { recognize: Claim } | { remove: Claim }
      | { action: Decision; reason: string; version: number } | { invoice: InvoiceBody; version: number }) {
      if ('remove' in input) {
        await api.delete('/expenses/' + input.remove.id, { headers, params: { version: input.remove.version } })
        return input.remove
      }
      if ('recognize' in input) {
        return (await api.post<Claim>('/expenses/' + input.recognize.id + '/recognize', null,
          { headers, params: { version: input.recognize.version }, timeout: 90000 })).data
      }
      if ('invoice' in input) {
        return (await api.put<Claim>('/expenses/' + id + '/invoice',
          { ...input.invoice, version: input.version }, { headers })).data
      }
      if (input instanceof FormData) {
        return (await api.post<Claim>('/expenses', await submission(input), { headers, timeout: 90000 })).data
      }
      if ('revise' in input) {
        const path = '/expenses/' + input.revise
        const data = await submission(input.data, true)
        const config = { headers, timeout: 90000 }
        if (input.resubmit) return (await api.post<Claim>(path + '/revise', data, config)).data
        return (await api.put<Claim>(path, data, config)).data
      }
      return (await api.post<Claim>('/expenses/' + id, input, { headers })).data
    },
    async onSuccess(item, input) {
      const queryKey = expenseListKey(user)
      const action = input instanceof FormData ? 'create' : 'remove' in input ? 'delete' : 'update'
      await client.cancelQueries({ queryKey })
      client.setQueryData<Claim[] | null>(queryKey, rows => rows ? applyClaimResult(rows, item, action) : undefined)
      setDraft(undefined)
      void list.refetch()
      if ('invoice' in input || 'recognize' in input) return
      if (item.status === 'paid') void client.invalidateQueries({ queryKey: ['expense-summary', user.id] })
      void client.invalidateQueries({ queryKey: ['feed', user.id] })
      setMessage(item.title + ' · ' + ('remove' in input ? '已删除' : statuses[item.status]))
      if (id === 'new') {
        setQuery('')
        setOnlyDuplicates(false)
      }
      const next = id === 'new' ? new URLSearchParams() : new URLSearchParams(params)
      next.delete('expense')
      setParams(next, { replace: true })
    },
    onError() { void list.refetch() },
  })
  const download = useMutation({
    async mutationFn() {
      const versions = Object.fromEntries(filtered.map(item => [item.id, item.version]))
      const result = await api.post('/expenses/export', versions, { headers, responseType: 'blob' })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(result.data)
      link.download = ['DT46报销', month, group].filter(Boolean).join('-') + '.xlsx'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    },
    onError(error) {
      if (isAxiosError(error) && error.response?.status === 409) void list.refetch()
    },
  })
  return (
    <section className="panel listing claims">
      {user.budget && <BudgetSummary user={user} />}
      <div className="flex flex-wrap items-center justify-between gap-2 py-5">
        <h2 className="text-lg font-semibold">{finance || user.role === 'captain' ? '战队报销' : '我的报销'}</h2>
        {finance && <Button variant="outline" disabled={download.isPending || list.isError || !filtered.length}
          onClick={() => download.mutate()}><Download size={15} />{download.isPending ? '正在导出…' : '导出 Excel'}</Button>}
      </div>
      <div className="claim-filters">
        <label className="claim-search">
          <Search size={16} />
          <input type="search" aria-label="搜索报销" placeholder="用途、申请人、票号、购销方或项目"
            value={query} onChange={event => setQuery(event.target.value)} />
        </label>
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
      {finance && (duplicates.size > 0 || onlyDuplicates) && (
        <label className="mb-4 flex w-fit cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" checked={onlyDuplicates} onChange={event => setOnlyDuplicates(event.target.checked)} />
          仅看同号发票（全队 {duplicates.size} 笔）
        </label>
      )}
      {list.isError && <p role="alert">{rows.length ? '刷新失败，当前显示上次加载的报销记录。' : errorMessage(list.error)} <button className="text-brand"
        onClick={() => list.refetch()}>重试</button></p>}
      {download.isError && <p role="alert">
        {isAxiosError(download.error) && download.error.response?.status === 409
          ? '报销记录已变化，请核对列表后重新导出。' : '导出失败，请刷新后重试。'}
      </p>}
      {message && <p className="mb-3 break-all text-emerald-700" role="status">{message}</p>}
      {list.isLoading && <p role="status">正在加载报销记录…</p>}
      {list.isSuccess && !filtered.length && (
        <div className="first-task"><ReceiptText />
          <p>{rows.length ? '没有符合筛选条件的单据' : '暂无报销记录'}</p>
          {rows.length ? <Button variant="outline" onClick={() => {
            setQuery('')
            setOnlyDuplicates(false)
            setParams({})
          }}>重置筛选</Button> :
            <Button variant="outline" onClick={() => change('expense', 'new')}>提交第一笔报销</Button>}
        </div>
      )}
      {!!filtered.length && <>
        <div className="claim-summary">
          {([['待审核', 'pending'], ['待打款', 'approved'], ['已打款', 'paid'], ['已驳回', 'rejected']]).map(([label, state]) => (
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
              <span className="flex items-center gap-2 font-medium">
                <span className="truncate">{item.title}</span>
                {duplicates.has(item.id) && <span className="shrink-0 text-xs text-red-700">同号发票</span>}
              </span>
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
      {id && <Modal title={id === 'new' ? '申请报销' : active?.mode === 'revise' ? '修改报销' : '报销详情'}
        close={() => { if (!save.isPending) change('expense', '') }}>
        {id !== 'new' && list.isError && (
          <div role="alert" className="sticky top-0 z-10 mb-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">
            {current ? '刷新失败，请重试后再提交。' : errorMessage(list.error)}
            <button className="ml-2 text-brand" disabled={list.isFetching} onClick={() => list.refetch()}>重试</button>
          </div>
        )}
        {latest && conflict && !save.isPending && (
          <div role="alert" className="sticky top-0 z-10 mb-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">
            <p>报销单已更新，请先复制需要保留的内容。</p>
            <p className="truncate">{latest.title} · {money(latest.cents)} · {statuses[latest.status]}</p>
            <button className="mt-1 text-brand" onClick={() => setMode()}>放弃草稿，查看新版</button>
          </div>
        )}
        {id === 'new' ? (
          <ClaimForm groups={groups} initial={user.departments?.[0] || groups[0]} busy={save.isPending}
            submit={data => save.mutate(data)} />
        ) : active?.mode === 'revise' ? (
          <ClaimForm claim={active.item} groups={groups} initial={user.departments?.[0] || groups[0]} blocked={blocked}
            canResubmit={active.item.status === 'rejected' && active.item.applicant_id === user.id}
            busy={save.isPending} submit={(data, resubmit) => save.mutate({ revise: active.item.id, data, resubmit })} />
        ) : current ? (
          <ClaimDetail key={id + ':' + current.version} item={current} busy={save.isPending}
            mode={active?.mode} setMode={setMode} blocked={blocked}
            related={conflict ? [] : duplicates.get(current.id)?.filter(item => item.id !== current.id) ?? []}
            openClaim={otherId => change('expense', otherId)}
            review={finance && current.applicant_id !== user.id}
            canEdit={finance || (current.applicant_id === user.id
              && (current.status === 'pending' || current.status === 'rejected'))}
            recognize={() => save.mutate({ recognize: current })}
            remove={() => save.mutate({ remove: current })}
            canRemove={current.status === 'rejected' && current.applicant_id === user.id}
            editInvoice={invoice => save.mutate({ invoice, version: current.version })}
            decide={(action, reason) => save.mutate({ action, reason, version: current.version })} />
        ) : !list.isError && <p>{list.isLoading ? '正在加载…' : '单据不存在或当前账号无权查看。'}</p>}
        {save.isError && !conflict && <p className="mt-3 text-red-700" role="alert">{errorMessage(save.error)}</p>}
      </Modal>}
    </section>
  )
}
