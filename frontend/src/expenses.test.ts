import { expect, test } from 'vitest'
import { amountInCents, expenseTotals } from './expenses'

test('报销金额精确到分，拒绝负数、科学计数法与多余小数', () => {
  expect(amountInCents('0.29')).toBe(29)
  expect(amountInCents('123.4')).toBe(12340)
  for (const value of ['0', '-5', '1e5', '1.234', '10000000', '']) expect(amountInCents(value)).toBeNull()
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
