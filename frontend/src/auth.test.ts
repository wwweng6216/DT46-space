import { expect, test } from 'vitest'
import { authorizationUrl, callbackCode } from './auth'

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
