import { createRoot } from 'react-dom/client'
import axios from 'axios'
import { QueryClient, QueryClientProvider, queryOptions, useQuery } from '@tanstack/react-query'
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useEffect, useState, type ReactNode } from 'react'
import { ArrowRight, LoaderCircle } from 'lucide-react'
import '@fontsource-variable/inter/wght.css'
import './style.css'
import { appId, cardTarget, errorMessage, exchangeCode, getProfile, pendingTask, previewAvailable, signIn, taskDestination, useAuth } from './auth'
import { Button } from './components/ui/button'
import { Workspace } from './Workspace'
import { initialDailyLimit, todayOptions } from './tasks'
import { activityOptions, homeFeed } from './inbox'
import { ThemePicker } from './ThemePicker'

const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60000 } } })

function LoginFrame({ children }: { children: ReactNode }) {
  return (
    <main className="login-screen scenery">
      <div className="ridgeline" aria-hidden="true" />
      <ThemePicker />
      <section className="login-card panel text-center">
        <img className="team-logo mx-auto" width="96" height="96" src="/DT46-vision.webp" alt="District46 队徽" />
        <h1>DT46 Space</h1>
        <p className="login-subtitle">District46 战队协作空间</p>
        {children}
      </section>
    </main>
  )
}

function loginPath(task: string | null) {
  return taskDestination(task) === '/' ? '/login' : '/login?task=' + task
}

function Login() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const setSession = useAuth((state) => state.setSession)
  const [missing, setMissing] = useState(false)
  return (
    <LoginFrame>
      <Button className="login-button w-full" onClick={() => (appId ? signIn(params.get('task')) : setMissing(true))}>
        使用飞书登录 <ArrowRight size={17} />
      </Button>
      {missing && (
        <p role="alert" className="mt-4 text-sm text-slate-600">
          尚未配置飞书应用，请联系战队管理员。
        </p>
      )}
      {previewAvailable && (
        <Button
          className="mt-3 w-full"
          variant="ghost"
          onClick={() => {
            setSession(null, true)
            navigate('/', { replace: true })
          }}
        >
          进入本地预览
        </Button>
      )}
    </LoginFrame>
  )
}

function Callback() {
  const navigate = useNavigate()
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    exchangeCode()
      .then(({ token, destination }) => {
        if (!active) return
        useAuth.getState().setSession(token)
        navigate(destination, { replace: true })
      })
      .catch((err) => {
        if (active) setError(errorMessage(err))
      })
    return () => {
      active = false
    }
  }, [navigate])
  return (
    <LoginFrame>
      {error ? (
        <>
          <p role="alert">{error}</p>
          <Link to={loginPath(pendingTask())} className="mt-5 block text-brand">
            返回登录
          </Link>
        </>
      ) : (
        '正在验证飞书账号…'
      )}
    </LoginFrame>
  )
}

function profileOptions(token: string | null) {
  return queryOptions({
    queryKey: ['profile', token],
    async queryFn({ queryKey }) {
      const user = await getProfile(token!)
      const previous = client.getQueryData<typeof user>(queryKey)
      if (previous && accessKey(previous) !== accessKey(user)) {
        // 权限或部门变更后重新获取看板、需求、成员和报销数据。
        client.removeQueries({ predicate: query => query.queryKey[0] !== 'profile' })
      }
      return user
    },
    enabled: !!token,
    refetchInterval: 60000,
  })
}

function Home() {
  const { preview, token, setSession } = useAuth()
  const { pathname, search } = useLocation()
  const params = new URLSearchParams(search)
  const login = loginPath(cardTarget(pathname, params))
  const navigate = useNavigate()
  const profile = useQuery(profileOptions(token))
  function logout() {
    setSession(null)
    client.clear()
    navigate(login, { replace: true })
  }
  if (preview && pathname === '/files') return <Navigate to="/" replace />
  if (preview)
    return (
      <Workspace
        key="preview"
        preview
        user={{ id: 0, name: '林子墨', avatar_url: '/member-0.webp', role: 'member' }}
        logout={logout}
      />
    )
  if (!token) return <Navigate to={login} replace />
  const status = axios.isAxiosError(profile.error) && profile.error.response?.status
  if (profile.error && (!profile.data || status === 401 || status === 403))
    return (
      <LoginFrame>
        <p role="alert">{errorMessage(profile.error)}</p>
        <Button className="mt-5" onClick={() => profile.refetch()}>
          重试
        </Button>
        <Button className="ml-3" variant="outline" onClick={logout}>
          重新登录
        </Button>
      </LoginFrame>
    )
  if (!profile.data)
    return (
      <main className="grid min-h-dvh place-items-center" role="status" aria-label="读取个人信息">
        <LoaderCircle className="animate-spin text-brand" />
      </main>
    )
  return <Workspace key={accessKey(profile.data)} preview={false} user={profile.data} logout={logout} />
}

function accessKey(user: Awaited<ReturnType<typeof getProfile>>) {
  return JSON.stringify([user.id, user.role, user.access_version, user.scope, user.department_ids])
}

const session = useAuth.getState().token
if (session && !location.pathname.startsWith('/login')) {
  void client.fetchQuery(profileOptions(session)).then(user => {
    if (location.pathname !== '/' || useAuth.getState().token !== session) return
    void client.prefetchQuery(todayOptions(user.id, session, initialDailyLimit))
    void client.prefetchInfiniteQuery(activityOptions(user.id, session, homeFeed))
  }, () => {
    // Home 显示登录失效或网络错误，并提供重试入口。
  })
}

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}>
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/login/callback" element={<Callback />} />
        <Route path="*" element={<Home />} />
      </Routes>
    </BrowserRouter>
  </QueryClientProvider>,
)
