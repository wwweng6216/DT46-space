import { expect, test } from 'vitest'
import { authorizationUrl, callbackCode, cardTarget, taskDestination } from './auth'

test('卡片跳转保留附件表单和周报日期，仅允许已知路径', () => {
  for (const path of ['/tasks?task=1/e68ef947-8c55-40f6-a4c7-4297cb4508ff&action=submit',
    '/research?view=weekly&week=2026-12-07', '/research?view=risks', '/research?view=portfolio']) {
    const url = new URL(path, 'https://example.org')
    expect(taskDestination(cardTarget(url.pathname, url.searchParams))).toBe(path)
  }
  expect(taskDestination('research/weekly/2026-12-07&url=other')).toBe('/')
  expect(taskDestination('submit/expense/e68ef947-8c55-40f6-a4c7-4297cb4508ff')).toBe('/')
})

test('报销卡片登录后只允许打开对应的站内单据', () => {
  const id = 'e68ef947-8c55-40f6-a4c7-4297cb4508ff'
  expect(taskDestination('expense/' + id)).toBe('/expenses?expense=' + id)
  expect(taskDestination('expense/' + id + '&other=1')).toBe('/')
})

test('卡片登录后仅返回站内指定任务', () => {
  const id = 'e68ef947-8c55-40f6-a4c7-4297cb4508ff'
  for (const owner of ['me', '1']) {
    expect(taskDestination(owner + '/' + id)).toBe('/tasks?task=' + owner + '/' + id)
  }
  for (const invalid of [null, '//example.com', '1/' + id + '&other=1', 'me/invalid']) {
    expect(taskDestination(invalid)).toBe('/')
  }
})

test('飞书授权绑定发起登录的站点、应用和一次性 state', () => {
  const url = authorizationUrl('cli_demo', 'http://127.0.0.1:5173', 'secure-random')
  expect(url.origin).toBe('https://accounts.feishu.cn')
  expect(url.searchParams.get('client_id')).toBe('cli_demo')
  expect(url.searchParams.get('redirect_uri')).toBe('http://127.0.0.1:5173/login/callback')
  expect(url.searchParams.get('state')).toBe('secure-random')
})

test('仅接受匹配登录请求并带授权码的回调', () => {
  const params = new URLSearchParams('state=random&code=example')
  expect(callbackCode(params, 'random')).toBe('example')
  expect(() => callbackCode(params, 'different')).toThrow()
  expect(() => callbackCode(params, null)).toThrow()
  expect(() => callbackCode(new URLSearchParams('state=random&error=access_denied'), 'random')).toThrow()
})
