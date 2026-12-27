import { useQuery } from '@tanstack/react-query'
import { api, fetchVisible, useAuth, type Profile } from './auth'

export const statuses = { pending: '待审核', approved: '已通过', rejected: '已驳回', paid: '已打款' }
export const evidence = { invoice: '发票', payment: '付款截图', purchase: '订单截图' }
export type InvoiceItem = {
  name: string | null
  quantity: string | null
  unit_price: string | null
  amount: string | null
}
export type InvoiceFields = {
  source: 'pdf' | 'manual' | 'none'
  number: string | null
  issued_on: string | null
  buyer_name: string | null
  buyer_tax_id: string | null
  seller_name: string | null
  seller_tax_id: string | null
  items: InvoiceItem[]
  amount_cents: number | null
  tax_cents: number | null
  total_cents: number | null
}
export type Claim = {
  id: string
  version: number
  applicant_id: number
  applicant: string
  title: string
  group: string
  cents: number
  purchase_cents: number | null
  payment_cents: number | null
  status: keyof typeof statuses
  created_at: string
  reviewer: string | null
  reviewed_at: string | null
  reason: string | null
  payer: string | null
  paid_at: string | null
  invoice: boolean
  payment: boolean
  purchase: boolean
  invoice_fields: InvoiceFields | null
}

function invoiceNumber(item: Claim) {
  return item.invoice_fields?.number?.normalize('NFKC').replace(/\s/g, '').toLowerCase() ?? ''
}

export function matchesClaim(item: Claim, query: string) {
  const term = query.trim().normalize('NFKC').toLowerCase()
  if (!term) return true
  const fields = item.invoice_fields
  const names = fields?.items.map(line => line.name) ?? []
  const text = [
    item.applicant, item.title, item.group, invoiceNumber(item), fields?.buyer_name, fields?.seller_name, ...names,
  ].join(' ').normalize('NFKC').toLowerCase()
  return term.split(/\s+/).every(word => text.includes(word))
}

export function duplicateInvoices(rows: Claim[]) {
  const groups = new Map<string, Claim[]>()
  for (const item of rows) {
    const number = invoiceNumber(item)
    if (!number || item.status === 'rejected') continue
    const group = groups.get(number)
    if (group) group.push(item)
    else groups.set(number, [item])
  }
  const duplicates = new Map<string, Claim[]>()
  for (const group of groups.values()) {
    if (group.length < 2) continue
    for (const item of group) duplicates.set(item.id, group)
  }
  return duplicates
}

export function invoiceEdit(data: FormData) {
  const column = (key: string) => data.getAll(key).map(value => String(value).trim() || null)
  const quantities = column('quantity')
  const prices = column('unit_price')
  const amounts = column('item_amount')
  const items = column('item_name').map((name, index) => ({
    name, quantity: quantities[index], unit_price: prices[index], amount: amounts[index],
  })).filter(line => Object.values(line).some(Boolean))
  const fields: Record<string, string | null> = {}
  for (const key of ['number', 'issued_on', 'buyer_name', 'buyer_tax_id', 'seller_name', 'seller_tax_id',
    'amount', 'tax', 'total']) {
    if (data.has(key)) fields[key] = String(data.get(key)).trim() || null
  }
  return { ...fields, items }
}

export function expenseListKey(user: Profile) {
  return ['expenses', user.id, user.role, !!user.finance, user.access_version] as const
}

export function applyClaimResult(rows: Claim[], item: Claim, action: 'create' | 'update' | 'delete') {
  const current = rows.find(row => row.id === item.id)
  if (!current) return action === 'create' ? [item, ...rows] : rows
  if (current.version > item.version) return rows
  if (action === 'delete') return rows.filter(row => row.id !== item.id)
  return rows.map(row => row.id === item.id ? item : row)
}

export function useExpenses(user: Profile, enabled: boolean) {
  const token = useAuth(state => state.token)
  return useQuery({
    queryKey: expenseListKey(user),
    enabled: !!token && enabled,
    gcTime: 0,
    staleTime: 0,
    refetchInterval: 30000,
    queryFn: context => fetchVisible<Claim[]>('/expenses', token, context),
  })
}

type PaidTotal = { month: string; group: string; cents: number }

export function useExpenseSummary(user: Profile) {
  const token = useAuth(state => state.token)
  return useQuery({
    queryKey: ['expense-summary', user.id, user.access_version],
    enabled: !!token && !!user.budget,
    gcTime: 0,
    staleTime: 0,
    refetchInterval: 30000,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<PaidTotal[]>('/expenses/summary', {
        signal, headers: { Authorization: 'Bearer ' + token },
      })
      return data.sort((a, b) => b.month.localeCompare(a.month))
    },
  })
}

export function amountInCents(value: string, allowZero = false) {
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(value)) return null
  const [yuan, fraction = ''] = value.split('.')
  const cents = Number(yuan) * 100 + Number(fraction.padEnd(2, '0'))
  return cents === 0 && !allowZero ? null : cents
}

export function receiptPrices(text: string, kind: 'purchase' | 'payment') {
  const labelled = new Set<string>()
  const candidates = new Set<string>()
  for (const raw of text.normalize('NFKC').split('\n')) {
    const line = raw.replace(/\s/g, '').replace(/(?<=\d),(?=\d{3}(?:\D|$))/g, '')
    const payment = /实付|实际支付|支付金额|付款金额|实际付款|支付价/.test(line)
    const purchase = /订单金额|订单总价|商品总价|商品金额|购买价|商品合计/.test(line)
    if ((payment && kind === 'purchase') || (purchase && kind === 'payment')) continue
    if (!payment && !purchase && /优惠|红包|运费|折扣|立减|退款|订单号|编号|时间/.test(line)) continue
    for (const match of line.matchAll(/(?<![\d.,:])([¥]?)(\d{1,7}(?:\.\d{1,2})?)(元?)(?![\d.,:])/g)) {
      const [, currency, number, unit] = match
      if (!currency && !unit && !payment && !purchase && !/\.\d{2}$/.test(number)) continue
      const cents = amountInCents(number, true)
      if (cents != null) (payment || purchase ? labelled : candidates).add((cents / 100).toFixed(2))
    }
  }
  return [...(labelled.size ? labelled : candidates)].slice(0, 5)
}

export function expenseTotals(rows: Pick<Claim, 'paid_at' | 'group' | 'cents'>[]) {
  const totals = new Map<string, PaidTotal>()
  for (const { paid_at, group, cents } of rows) {
    if (!paid_at) continue
    const month = paid_at.slice(0, 7)
    const key = month + group
    const total = totals.get(key)
    if (total) total.cents += cents
    else totals.set(key, { month, group, cents })
  }
  return [...totals.values()].sort((a, b) => b.month.localeCompare(a.month))
}
