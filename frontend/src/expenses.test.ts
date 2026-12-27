import { expect, test } from 'vitest'
import { amountInCents, applyClaimResult, duplicateInvoices, expenseTotals, invoiceEdit, matchesClaim, receiptPrices, type Claim } from './expenses'

const claim: Claim = {
  id: 'first', version: 1, applicant_id: 1, applicant: '小林', title: '采购开发板', group: '算法组',
  cents: 10000, status: 'pending', created_at: '2026-12-18 10:20:30', reviewer: null, reviewed_at: null,
  reason: null, payer: null, paid_at: null, invoice: true, payment: false, purchase: false,
  purchase_cents: null, payment_cents: null,
  invoice_fields: {
    number: '00123456', issued_on: null, source: 'pdf', buyer_name: null, buyer_tax_id: null,
    seller_name: '测试电子', seller_tax_id: null, amount_cents: null, tax_cents: null, total_cents: 10000,
    items: [{ name: 'STM32', quantity: '1', unit_price: '100.00', amount: '100.00' }],
  },
}

test('组合查找申请人、用途、销售方、项目及带前导零的票号，兼容无发票单据', () => {
  expect(matchesClaim(claim, '  小林  开发板  测试电子 stm32 ００１２  ')).toBe(true)
  expect(matchesClaim(claim, '小林 电机')).toBe(false)
  expect(matchesClaim({ ...claim, invoice_fields: null }, '采购')).toBe(true)
  expect(matchesClaim({ ...claim, invoice_fields: null }, '0012')).toBe(false)
})

test('报销保存后按服务器版本更新列表，迟到的响应不能覆盖新版或恢复已删除的单据', () => {
  const revised = { ...claim, version: 2, cents: 12345 }
  const other = { ...claim, id: 'other' }
  const created = applyClaimResult([other], claim, 'create')
  expect(created).toEqual([claim, other])
  expect(applyClaimResult(created, claim, 'create')).toEqual(created)
  const updated = applyClaimResult(created, revised, 'update')
  expect(updated).toEqual([revised, other])
  expect(applyClaimResult(updated, claim, 'update')).toEqual(updated)
  const removed = applyClaimResult(updated, revised, 'delete')
  expect(removed).toEqual([other])
  expect(applyClaimResult(removed, revised, 'update')).toEqual(removed)
})

test('跨状态检查同号发票，排除已驳回、空票号，保留前导零', () => {
  const other: Claim = { ...claim, id: 'second', status: 'paid',
    invoice_fields: { ...claim.invoice_fields!, number: '００１２ ３４５６' } }
  const duplicates = duplicateInvoices([
    claim, other, { ...claim, id: 'rejected', status: 'rejected' },
    { ...claim, id: 'different', invoice_fields: { ...claim.invoice_fields!, number: '123456' } },
    { ...claim, id: 'blank', invoice_fields: null }, { ...claim, id: 'empty', invoice_fields: null },
  ])
  expect([...duplicates.keys()]).toEqual(['first', 'second'])
  expect(duplicates.get('first')).toEqual([claim, other])
  expect(duplicates.get('second')).toEqual([claim, other])
})

test('逐行提交发票明细，保留空列、零金额，清除空行和已删除的税号', () => {
  const data = new FormData()
  data.set('buyer_tax_id', ' ')
  data.set('total', '203.40')
  for (const [name, quantity, unit_price, amount] of [
    ['笔记本', '10', '', '120.00'], ['', '', '', ''], [' 中性笔 ', '20', '3', '0'],
  ]) {
    data.append('item_name', name)
    data.append('quantity', quantity)
    data.append('unit_price', unit_price)
    data.append('item_amount', amount)
  }
  expect(invoiceEdit(data)).toEqual({
    buyer_tax_id: null, total: '203.40',
    items: [
      { name: '笔记本', quantity: '10', unit_price: null, amount: '120.00' },
      { name: '中性笔', quantity: '20', unit_price: '3', amount: '0' },
    ],
  })
})

test('报销金额精确到分，拒绝负数、科学计数法与多余小数', () => {
  expect(amountInCents('0.29')).toBe(29)
  expect(amountInCents('123.4')).toBe(12340)
  for (const value of ['0', '-5', '1e5', '1.234', '10000000', '']) expect(amountInCents(value)).toBeNull()
})

test('截图按标签区分订单与实付，排除订单号、优惠、运费和不完整金额', () => {
  const text = '订单编号 1234567890123456\n商品总价 ￥1,200.00\n优惠 -¥20.00\n运费 6.00\n实 付 金 额 1 1 8 6 . 0 0 元'
  expect(receiptPrices(text, 'purchase')).toEqual(['1200.00'])
  expect(receiptPrices(text, 'payment')).toEqual(['1186.00'])
  expect(receiptPrices('微信支付\n-158.00\n2026.04.10 19:00', 'payment')).toEqual(['158.00'])
  expect(receiptPrices('订单号 20261219000000\n￥123.456\n13:59', 'purchase')).toEqual([])
  expect(receiptPrices('实付 ¥0.00\n支付金额 0元', 'payment')).toEqual(['0.00'])
})

test('跨月报销按实际打款月和小组汇总，排除尚未支付的金额', () => {
  const rows = [
    { group: '视觉组', cents: 29, paid_at: '2026-12-30 10:00:00' },
    { group: '视觉组', cents: 71, paid_at: '2026-12-31 16:00:00' },
    { group: '视觉组', cents: 20, paid_at: '2027-01-01 00:00:00' },
    { group: '机械组', cents: 45, paid_at: '2026-12-31 16:00:00' },
    { group: '机械组', cents: 5080, paid_at: null },
  ]
  expect(expenseTotals(rows)).toEqual([
    { month: '2027-01', group: '视觉组', cents: 20 },
    { month: '2026-12', group: '视觉组', cents: 100 },
    { month: '2026-12', group: '机械组', cents: 45 },
  ])
})
