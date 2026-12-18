import { expect, test } from 'vitest'
import { resolveTheme } from './theme'

test('首次打开和无效外观设置都跟随系统', () => {
  expect(resolveTheme(null, true)).toBe('dark')
  expect(resolveTheme('system', false)).toBe('light')
  expect(resolveTheme('unknown', true)).toBe('dark')
})

test('手动选择优先于系统外观', () => {
  expect(resolveTheme('light', true)).toBe('light')
  expect(resolveTheme('dark', false)).toBe('dark')
})
