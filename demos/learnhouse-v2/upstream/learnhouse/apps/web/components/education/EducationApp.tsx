'use client'

import { BooksPanel, Textbook, TextbookGap } from './Textbook'

import React, { useEffect, useState, useCallback, useId } from 'react'
import Link from 'next/link'
import { usePathname, useRouter } from 'next/navigation'
import {
  GraduationCap,
  House,
  Books,
  ClipboardText,
  ChartLineUp,
  ShieldCheck,
  UsersThree,
  GearSix,
  SignOut,
  BookOpenText,
  CheckCircle,
  WarningCircle,
  Plus,
  Clock,
  Files,
  ListChecks,
  UserCircle,
  LockSimple,
  NotePencil,
  ChartBar,
  Info,
  ArrowClockwise,
} from '@phosphor-icons/react'
import {
  AIButton,
  DashPage,
  DashPageHeader,
  Panel,
  Button,
  StatCard,
  EmptyState,
  StatusPill,
  Skeleton,
  INPUT,
  TEXTAREA,
  buttonClass,
} from '@/design'
import { api, ApiError, RecordData as D, items, date, label } from './api'
import ResearchPreview from './ResearchPreview'
import { TeacherFocus, TeacherSubmissions, trendLabel } from './TeacherOverview'
import './education.css'

const base = '/education'
const roles: Record<string, string> = {
  student: '学生',
  teacher: '教师',
  admin: '管理员',
  administrator: '管理员',
}
const capabilityNames: Record<string, string> = {
  research_generator: '多智能体教学资源生成',
  ai_evaluation: '智能评价与反馈',
  research_profile: '动态学习画像',
  research_recommendation: '自适应学习推荐',
  course_qa: '课程智能问答',
  code_execution: '代码沙箱评测',
}
const operationNames: Record<string, string> = {
  generate: '课程备课',
  projection: '学习统计更新',
  evaluate: '作答评价',
  profile: '学习画像更新',
  recommend: '学习推荐更新',
}
const pathFor = (role: string, p = '') =>
  `${base}/${role === 'administrator' ? 'admin' : role}${p}`
function useRemote(path: string | null) {
  const [data, setData] = useState<D | null>(null),
    [error, setError] = useState(''),
    [loading, setLoading] = useState(!!path),
    [revision, setRevision] = useState(0)
  const reload = useCallback(() => setRevision((n) => n + 1), [])
  useEffect(() => {
    let active = true
    if (!path) {
      setLoading(false)
      return
    }
    setLoading(true)
    setError('')
    api(path)
      .then((d) => {
        if (active) setData(d)
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [path, revision])
  return { data, setData, error, loading, reload }
}
function Notice({
  children,
  error = false,
}: {
  children: React.ReactNode
  error?: boolean
}) {
  return (
    <div
      role={error ? 'alert' : 'status'}
      className={`edu-notice ${error ? 'edu-error' : ''}`}
    >
      <Info size={20} className="shrink-0 mt-0.5" />
      <span>{children}</span>
    </div>
  )
}
function Field({
  label: caption,
  children,
}: {
  label: string
  children: React.ReactNode
}) {
  const fieldId = useId()
  return (
    <label className="edu-field">
      <span id={fieldId}>{caption}</span>
      {React.isValidElement(children)
        ? React.cloneElement(
            children as React.ReactElement<{ 'aria-labelledby'?: string }>,
            { 'aria-labelledby': fieldId }
          )
        : children}
    </label>
  )
}
function Loading() {
  return (
    <div className="edu-loading">
      <Skeleton className="h-8 w-60" />
      <Skeleton className="h-32 w-full" />
      <Skeleton className="h-64 w-full" />
    </div>
  )
}
function Blank({
  title = '暂无内容',
  description = '内容准备好后会显示在这里。',
  action,
}: {
  title?: string
  description?: string
  action?: React.ReactNode
}) {
  return (
    <Panel>
      <EmptyState
        icon={<Files size={25} />}
        title={title}
        description={description}
        action={action}
      />
    </Panel>
  )
}
function Tag({ value }: { value: any }) {
  return (
    <StatusPill
      className="!text-sm"
      status={
        [
          'published',
          'publish',
          'pass',
          'approve',
          'succeeded',
          'effective',
          'ready',
          'scored',
        ].includes(value)
          ? 'success'
          : ['failed', 'reject', 'fail'].includes(value)
            ? 'danger'
            : ['needs_review', 'pending', 'queued', 'running', 'handoff_pending', 'open', 'stale'].includes(
                  value
                )
              ? 'warning'
              : 'neutral'
      }
    >
      {value === 'publish' ? '已发布' : label(value)}
    </StatusPill>
  )
}
function Page({
  title,
  subtitle,
  children,
  actions,
}: {
  title: string
  subtitle?: string
  children: React.ReactNode
  actions?: React.ReactNode
}) {
  return (
    <DashPage>
      <DashPageHeader
        atlas={false}
        title={title}
        subtitle={subtitle}
        breadcrumbs={[
          { label: '教育工作台', href: base },
          { label: title, href: '#' },
        ]}
        actions={actions}
      />
      {children}
    </DashPage>
  )
}
function AsyncContent({
  state,
  children,
}: {
  state: ReturnType<typeof useRemote>
  children: (d: D) => React.ReactNode
}) {
  if (state.loading && !state.data) return <Loading />
  if (state.error)
    return (
      <Blank
        title="暂时无法加载"
        description={state.error}
        action={
          <Button onClick={state.reload} icon={<ArrowClockwise />}>
            重新加载
          </Button>
        }
      />
    )
  if (!state.data) return <Loading />
  return <>{children(state.data)}</>
}
function Brand() {
  return (
    <div className="edu-brand">
      <div className="edu-brand-mark">
        <GraduationCap size={25} weight="bold" />
      </div>
      <div>
        <strong>知学</strong>
        <small>EDUCATION AGENT</small>
      </div>
    </div>
  )
}
function Login({ onLogin }: { onLogin: () => void }) {
  const [email, setEmail] = useState(''),
    [password, setPassword] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api('/api/v1/auth/login', {
        method: 'POST',
        form: true,
        body: { username: email, password, org_slug: 'default' },
      })
      setPassword('')
      onLogin()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="edu-app edu-login">
      <section className="edu-login-main">
        <Brand />
        <form className="edu-login-form edu-form" onSubmit={submit}>
          <div>
            <h1>开始今天的教与学</h1>
            <p className="edu-muted">登录你的账号，继续课程与学习任务。</p>
          </div>
          {error && <Notice error>{error}</Notice>}
          <Field label="账号邮箱">
            <input
              className={INPUT}
              type="email"
              value={email}
              autoComplete="username"
              onChange={(e) => setEmail(e.target.value)}
              placeholder="请输入账号邮箱"
              required
            />
          </Field>
          <Field label="密码">
            <input
              className={INPUT}
              type="password"
              value={password}
              autoComplete="current-password"
              onChange={(e) => setPassword(e.target.value)}
              placeholder="请输入密码"
              required
            />
          </Field>
          <Button
            type="submit"
            variant="primary"
            loading={busy}
            className="!h-12 !text-base"
          >
            登录
          </Button>
          <p className="edu-small edu-muted">
            演示账号与初始密码由本地初始化工具生成，请使用交付说明中的账号信息。
          </p>
        </form>
        <p className="edu-footer">学生 · 教师 · 管理员 / 本地演示版</p>
      </section>
      <aside className="edu-login-aside">
        <h2>
          让每一次学习，
          <br />
          都有清晰的下一步。
        </h2>
        <p>连接课程、作答与反馈，让教学过程可追溯，让学习计划更有依据。</p>
        <div className="edu-login-steps">
          <div className="edu-login-step">
            <Books size={28} />
            <span>组织课程，准备适合的学习内容</span>
          </div>
          <div className="edu-login-step">
            <NotePencil size={28} />
            <span>完成练习，保留每一次尝试</span>
          </div>
          <div className="edu-login-step">
            <ChartLineUp size={28} />
            <span>查看反馈，继续有目标的学习</span>
          </div>
        </div>
        <div className="edu-login-orbit" />
      </aside>
    </div>
  )
}

export default function EducationApp() {
  const pathname = usePathname(),
    router = useRouter(),
    [session, setSession] = useState<D | null>(null),
    [ready, setReady] = useState(false),
    [toast, setToast] = useState(''),
    [sessionRevision, setSessionRevision] = useState(0)
  const parts = pathname
      .replace(/^\/education\/?/, '')
      .split('/')
      .filter(Boolean),
    role = parts[0] || '',
    isLogin = role === 'login'
  const courses = useRemote(
    session && !session.principal.role_views.includes('administrator')
      ? '/courses'
      : null
  )
  useEffect(() => {
    let active = true
    api('/session')
      .then((s) => {
        if (!active) return
        setSession(s)
        if (isLogin || parts.length === 0)
          router.replace(pathFor(s.principal.role_views[0]))
      })
      .catch(() => {
        if (active) {
          setSession(null)
          router.replace(base + '/login')
        }
      })
      .finally(() => {
        if (active) setReady(true)
      })
    return () => {
      active = false
    }
  }, [sessionRevision]) // Session identity is always server-owned.
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(''), 4500)
      return () => clearTimeout(t)
    }
  }, [toast])
  useEffect(() => {
    const f = () => {
      setSession(null)
      router.replace(base + '/login')
    }
    window.addEventListener('education-session-expired', f)
    return () => window.removeEventListener('education-session-expired', f)
  }, [router])
  const refreshSession = () => {
    setReady(false)
    setSessionRevision((v) => v + 1)
  }
  if (!ready)
    return (
      <div className="edu-app">
        <Loading />
      </div>
    )
  if (isLogin || !session) return <Login onLogin={refreshSession} />
  const actualRole = session.principal.role_views.includes('administrator')
    ? 'admin'
    : session.principal.role_views[0]
  const allowed = role === actualRole || role === '' || role === 'account'
  const courseId = items(courses.data)[0]?.id,
    home = pathFor(actualRole)
  const nav =
    actualRole === 'admin'
      ? [
          ['', '管理概览', House],
          ['/accounts', '账号管理', UsersThree],
          ['/access', '权限范围', ShieldCheck],
          ['/policies', '教学策略', GearSix],
          ['/operations', '任务与能力', ListChecks],
          ['/audit', '操作记录', ClipboardText],
          ['/integration', '本版功能', Info],
        ]
      : actualRole === 'teacher'
        ? [
            ['', '教学首页', House],
            ['/courses', '我的课程', Books],
            [
              courseId ? `/courses/${courseId}/generate` : '/courses',
              '课程备课',
              NotePencil,
            ],
            [
              courseId ? `/courses/${courseId}/assignments` : '/courses',
              '作业与批阅',
              ClipboardText,
            ],
            [
              courseId ? `/courses/${courseId}/learners` : '/courses',
              '学生学习状态',
              ChartLineUp,
            ],
            ['/integration', '本版功能', Info],
          ]
        : [
            ['', '学习首页', House],
            ['/courses', '我的课程', Books],
            [
              courseId ? `/courses/${courseId}/assignments` : '/courses',
              '我的作业',
              ClipboardText,
            ],
            [
              courseId ? `/courses/${courseId}/state` : '/courses',
              '学习状态',
              ChartLineUp,
            ],
          ]
  async function logout() {
    try {
      await api('/api/v1/auth/logout', { method: 'DELETE' })
      setSession(null)
      router.replace(base + '/login')
    } catch (e) {
      setToast((e as Error).message)
    }
  }
  return (
    <div className="edu-app">
      <aside className="edu-sidebar">
        <Link href={home}>
          <Brand />
        </Link>
        <p className="edu-nav-label">
          {actualRole === 'student'
            ? '学习空间'
            : actualRole === 'teacher'
              ? '教学空间'
              : '系统管理'}
        </p>
        <nav>
          {nav.map(([p, name, Icon]: any) => (
            <Link
              key={name}
              className={`edu-nav-link ${pathname === home + p ? 'active' : ''}`}
              href={home + p}
            >
              <Icon size={21} />
              {name}
            </Link>
          ))}
        </nav>
        <div className="edu-sidebar-end">
          <Link className="edu-nav-link" href={home + '/account'}>
            <UserCircle size={21} />
            我的账号
          </Link>
          <div className="edu-user">
            <div className="edu-avatar">
              {String(session.principal.display_name).slice(0, 1)}
            </div>
            <div>
              <p className="edu-small font-semibold">
                {session.principal.display_name}
              </p>
              <p className="edu-small edu-muted">{roles[actualRole]}账号</p>
            </div>
          </div>
          <Button
            variant="ghost"
            onClick={logout}
            icon={<SignOut size={18} />}
            className="w-full"
          >
            退出登录
          </Button>
        </div>
      </aside>
      <main className="edu-main">
        <header className="edu-topbar">
          <p>
            {roles[actualRole]}工作台 <span className="mx-3">/</span>{' '}
            <span>有依据的教与学</span>
          </p>
          <div className="edu-inline">
            <StatusPill status="neutral">V2.1 阶段集成</StatusPill>
            <Button variant="ghost" size="sm" onClick={logout}>
              退出
            </Button>
          </div>
        </header>
        <div className="edu-body">
          {!allowed ? (
            <Page title="无权访问">
              <Notice error>当前账号没有这个角色的权限。</Notice>
              <Link className={buttonClass('secondary')} href={home}>
                返回工作台
              </Link>
            </Page>
          ) : (
            <Workspace
              key={pathname}
              parts={parts}
              role={actualRole}
              session={session}
              courses={courses}
              notify={setToast}
            />
          )}
        </div>
        <footer className="edu-footer">
          知学 · 教育智能体 V2.1 / 课程数据按账号授权展示
        </footer>
      </main>
      {toast && (
        <div role="status" className="edu-toast">
          {toast}
        </div>
      )}
    </div>
  )
}

type WorkspaceProps = {
  parts: string[]
  role: string
  session: D
  courses: ReturnType<typeof useRemote>
  notify: (s: string) => void
}
function Workspace(props: WorkspaceProps) {
  const { parts, role, session, courses, notify } = props,
    sub = parts[1],
    id = parts[2],
    tab = parts[3] || 'overview'
  if (sub === 'account') return <Account session={session} />
  if (sub === 'integration')
    return role === 'teacher' || role === 'admin'
      ? <ResearchPreview role={role} courseId={items(courses.data)[0]?.id} />
      : <Notice error>当前账号没有访问此演示页面的权限。</Notice>
  if (role === 'admin')
    return (
      <Admin section={sub || 'overview'} notify={notify} session={session} />
    )
  if (role === 'student' && sub === 'recommended') {
    const [, , course, student, decision, binding, rank] = parts
    if (![6, 7].includes(parts.length) || (rank && !/^[1-9]\d*$/.test(rank)) || !/^\d+$/.test(course) ||
        student !== String(session.principal.user_id) ||
        ![decision, binding].every(value => /^[0-9a-f-]{36}$/i.test(value)))
      return <Notice error>推荐入口无效，请返回课程重新查看建议。</Notice>
    const source = `/courses/${course}/students/${student}/recommendations/${decision}/exercises/${binding}` +
      (rank ? `?rank=${rank}` : '')
    return <Binding key={source} recommendationId={decision} rank={rank ? Number(rank) : undefined} role={role} id={binding} notify={notify} source={source} />
  }
  if (role === 'teacher' && sub === 'courses' && id && tab === 'textbooks' && parts[4])
    return <Textbook key={parts.join('/')} id={id} task={parts[4]} quiz={parts[5] === 'quiz'} />
  if (sub === 'courses' && id)
    return (
      <Course role={role} id={id} tab={tab} session={session} notify={notify}
        learner={tab === 'learners' ? parts[4] : undefined} />
    )
  if (sub === 'resources' && id)
    return <Resource role={role} id={id} notify={notify} />
  if (sub === 'bindings' && id)
    return <Binding role={role} id={id} notify={notify} />
  if (sub === 'attempts' && id)
    return <Attempt key={id} id={id} notify={notify} focusPosition={Number(parts[3]) || undefined} />
  if (sub === 'submissions' && id)
    return <Submission key={id} role={role} id={id} notify={notify} />
  if (sub === 'tasks' && id) return <Task key={id} id={id} />
  return (
    <Home
      role={role}
      session={session}
      courses={courses}
      onlyCourses={sub === 'courses'}
      notify={notify}
    />
  )
}
function Account({ session }: { session: D }) {
  return (
    <Page title="我的账号" subtitle="身份和授权范围由服务端管理。">
      <Panel padded className="edu-stack">
        <div className="edu-inline">
          <div className="edu-avatar">
            {session.principal.display_name.slice(0, 1)}
          </div>
          <div>
            <h2>{session.principal.display_name}</h2>
            <p className="edu-muted">
              {session.principal.role_views
                .map((v: string) => roles[v])
                .join('、')}
            </p>
          </div>
        </div>
        <div className="edu-meta">
          <span>组织编号 {session.principal.org_id}</span>
          <span>账号编号 {session.principal.user_id}</span>
        </div>
        <Notice>角色和课程范围由管理员授予。页面切换不会增加账号权限。</Notice>
      </Panel>
      <Panel padded>
        <h2 className="mb-4">当前授权</h2>
        {session.scopes?.length ? (
          session.scopes.map((s: D, i: number) => (
            <div key={i} className="edu-list-row">
              <span>{s.action || s.actions?.join('、') || '课程范围'}</span>
              <span className="edu-muted edu-small">
                课程 {s.course_id ?? '组织范围'}
                {s.usergroup_id ? ` · 班级 ${s.usergroup_id}` : ''}
              </span>
            </div>
          ))
        ) : (
          <p className="edu-muted">按当前组织和班级成员关系读取本人内容。</p>
        )}
      </Panel>
    </Page>
  )
}
function Home({
  role,
  session,
  courses,
  onlyCourses,
  notify,
}: {
  role: string
  session: D
  courses: ReturnType<typeof useRemote>
  onlyCourses: boolean
  notify: (s: string) => void
}) {
  return (
    <Page
      title={
        onlyCourses
          ? '我的课程'
          : role === 'teacher'
            ? `你好，${session.principal.display_name}`
            : '今天，从一个小目标开始'
      }
      subtitle={
        onlyCourses
          ? '在这里查看当前有权访问的课程。'
          : role === 'teacher'
            ? '准备教学内容，查看作答，给出有依据的反馈。'
            : '继续你的课程，完成练习，把反馈变成下一步。'
      }
      actions={
        role === 'teacher' ? (
          <Button
            icon={<Plus />}
            disabled
            title="本版课程由初始化工具准备，暂未开放新建"
          >
            新建课程
          </Button>
        ) : undefined
      }
    >
      <AsyncContent state={courses}>
        {(data) => (
          <>
            {!onlyCourses && (
              <Panel className="edu-hero">
                <div>
                  <p className="edu-small">
                    {role === 'teacher' ? '课程工作台' : '学习计划'}
                  </p>
                  <h2>
                    {role === 'teacher'
                      ? '从课程内容到学习反馈'
                      : '每一步，都有记录'}
                  </h2>
                  <p>
                    {role === 'teacher'
                      ? '为班级准备课程资源，检查内容后发布。学生提交后，可以查看评分、处理复核，并跟进学习状态。'
                      : '课程资料、待办作业和反馈保存在同一个学习空间。你可以随时回到自己的提交记录。'}
                  </p>
                  {items(data).length > 0 && (
                    <Link className={buttonClass('primary')}
                      href={role === 'teacher'
                        ? pathFor(role, `/courses/${items(data)[0].id}`)
                        : data.resume_attempt_id
                          ? pathFor(role, `/attempts/${data.resume_attempt_id}`)
                          : pathFor(role, items(data).length === 1 ? `/courses/${items(data)[0].id}/state` : '/courses')}>
                      {role === 'teacher' ? '进入课程工作台' : data.resume_attempt_id ? '继续上次作答' :
                        items(data).length === 1 ? '继续学习' : '选择课程继续学习'}
                    </Link>
                  )}
                </div>
                <div className="edu-hero-icon">
                  <BookOpenText size={48} />
                </div>
              </Panel>
            )}
            <div className="edu-inline justify-between">
              <h2>{onlyCourses ? '课程列表' : '正在进行的课程'}</h2>
              <span className="edu-small edu-muted">
                {items(data).length} 门可访问课程
              </span>
            </div>
            {items(data).length ? (
              <div className="edu-grid">
                {items(data).map((c: D) => (
                  <Panel key={c.id} className="edu-course">
                    <div className="edu-course-top">
                      <div className="edu-course-icon">
                        <Books size={24} />
                      </div>
                      <Tag value={c.status || 'ready'} />
                    </div>
                    <h3>{c.name || c.title}</h3>
                    <p>{c.description || '查看课程资料、练习与学习反馈。'}</p>
                    <div className="edu-inline justify-between">
                      <span className="edu-small edu-muted">
                        {c.class_names?.join('、') || '课程空间'}
                      </span>
                      <Link
                        className={buttonClass('secondary', 'sm')}
                        href={pathFor(role, role === 'student' && onlyCourses ? `/courses/${c.id}/state` : `/courses/${c.id}`)}
                      >
                        {role === 'student' && onlyCourses ? '查看学习建议' : '进入课程'}
                      </Link>
                    </div>
                  </Panel>
                ))}
              </div>
            ) : (
              <Blank
                title="还没有可访问的课程"
                description={
                  role === 'teacher'
                    ? '本版课程由初始化工具准备，并由管理员授予课程范围。'
                    : '加入班级后，课程会显示在这里。'
                }
              />
            )}
            <Notice>
              {role === 'teacher'
                ? 'V2.1 已接入练习生成入口与合成时序预览，具体生成方式按课程配置开放。可在“本版功能”查看接入范围。'
                : '在课程里查看学习资料和作业。完成练习后，可以到“学习状态与建议”查看下一步安排。'}
            </Notice>
          </>
        )}
      </AsyncContent>
    </Page>
  )
}

function Course({
  learner,
  role,
  id,
  tab,
  session,
  notify,
}: {
  role: string
  id: string
  tab: string
  learner?: string
  session: D
  notify: (s: string) => void
}) {
  const state = useRemote('/courses/' + id)
  const tabs =
    role === 'teacher'
      ? [
          ['overview', '课程概览'],
          ['resources', '内容资料'],
          ['generate', '课程备课'],
          ['assignments', '作业与批阅'],
          ['learners', '学习状态'],
          ['settings', '课程设置'],
        ]
      : [
          ['overview', '课程概览'],
          ['resources', '学习资料'],
          ['assignments', '课程作业'],
          ['state', '学习状态与建议'],
        ]
  return (
    <AsyncContent state={state}>
      {(d) => (
        <Page
          title={d.course?.name || '课程'}
          subtitle={d.description || '课程内容、学习任务与反馈集中管理。'}
          actions={
            <Button onClick={state.reload} icon={<ArrowClockwise />}>
              刷新
            </Button>
          }
        >
          <nav className="edu-tabs" aria-label="课程页面">
            {tabs.map(([t, n]) => (
              <Link
                key={t}
                href={pathFor(role, `/courses/${id}/${t}`)}
                aria-current={tab === t ? 'page' : undefined}
                className={tab === t ? 'active' : ''}
              >
                {n}
              </Link>
            ))}
          </nav>
          {role === 'teacher' && tab === 'generate' && <BooksPanel id={id} generator />}
          {tab === 'generate' && <Generator key={d.course.id} course={d} notify={notify} />}
          {tab === 'state' && (
            <LearningState
              course={d}
              studentId={session.principal.user_id}
              role={role}
            />
          )}
          {tab === 'learners' && <Learners course={d} role={role} learner={learner} />}
          {tab === 'settings' && (
            <CourseSettings course={d} reload={state.reload} notify={notify} />
          )}
          {tab === 'overview' && (
            <>
              <div className="grid grid-cols-2 lg:grid-cols-3 gap-4">
                <StatCard
                  icon={<Files size={22} />}
                  iconClass="bg-neutral-100 text-neutral-600"
                  label="课程内容"
                  value={d.resources?.length || 0}
                />
                <StatCard
                  icon={<ClipboardText size={22} />}
                  iconClass="bg-neutral-100 text-neutral-600"
                  label="班级作业"
                  value={d.bindings?.filter((b: D) => !b.personal_practice).length || 0}
                />
                <StatCard
                  icon={<UsersThree size={22} />}
                  iconClass="bg-neutral-100 text-neutral-600"
                  label="关联班级"
                  value={d.classes?.length || 0}
                />
              </div>
              <Panel padded>
                <h2 className="mb-3">学习目标</h2>
                <p className="edu-content">
                  {d.learnings || '根据课程资料与练习逐步巩固知识点。'}
                </p>
                <div className="edu-inline mt-4">
                  {d.knowledge_points?.map((k: D) => (
                    <StatusPill key={k.id} status="neutral">
                      {k.label}
                    </StatusPill>
                  ))}
                </div>
              </Panel>
            </>
          )}
          {role === 'teacher' && tab === 'resources' && <BooksPanel id={id} />}
          {['overview', 'resources'].includes(tab) && (
            <>
              <div className="edu-inline justify-between">
                <h2>{role === 'teacher' ? '课程内容' : '学习资料与练习'}</h2>
                {role === 'teacher' && (
                  <Link
                    className={buttonClass('secondary', 'sm')}
                    href={pathFor(role, `/courses/${id}/generate`)}
                  >
                    准备课程资源
                  </Link>
                )}
              </div>
              {d.resources?.length ? (
                <Panel divided>
                  {d.resources.map((r: D) => (
                    <div className="edu-list-row" key={r.id}>
                      <div className="edu-inline">
                        <BookOpenText size={23} />
                        <div>
                          <h3>{r.title || '课程资源'}</h3>
                          <p>
                            {label(r.kind)}
                            {r.kind === 'exercise' && <> · 编号 {r.id.slice(0, 8)}</>}
                            {role === 'teacher' && (
                              <> · 第 {r.version} 版{r.forced_review && ' · 需要教师复核'}</>
                            )}
                          </p>
                        </div>
                      </div>
                      <div className="actions">
                        <Tag
                          value={
                            r.publication_action === 'publish'
                              ? 'published'
                              : r.processing_state
                          }
                        />
                        <Link
                          className={buttonClass('secondary', 'sm')}
                          href={pathFor(role, `/resources/${r.resource_id}`)}
                        >
                          {role === 'teacher' ? '查看与发布' : '开始阅读'}
                        </Link>
                      </div>
                    </div>
                  ))}
                </Panel>
              ) : (
                <Blank title="课程内容还在准备" />
              )}
              {role === 'teacher' && tab === 'resources' && (
                <SourceForm course={d} notify={notify} onDone={state.reload} />
              )}
              {role === 'student' && tab === 'resources' && (
                <Notes courseId={Number(id)} />
              )}
            </>
          )}
          {['overview', 'assignments'].includes(tab) && (
            <>
              {d.bindings?.length ? (
                [false, true].map((personal) => {
                  const rows = d.bindings.filter((b: D) => !!b.personal_practice === personal)
                  if (!rows.length) return null
                  return (
                    <Panel divided key={personal ? 'personal' : 'class'}>
                      <div className="edu-list-row">
                        <div>
                          <h2>{personal ? '个人补练' : '班级作业'} · {rows.length}</h2>
                          {personal && <p>根据学习建议单独练习，每题独立计分。班级作业仍需按要求提交。</p>}
                        </div>
                      </div>
                      {rows.map((b: D) => (
                        <div key={b.id || b.binding_id} className="edu-list-row">
                          <div>
                            <h3>{personal && role === 'teacher' && b.recipients?.[0]?.display_name
                              ? b.recipients[0].display_name + ' · ' : ''}{b.title}</h3>
                            <p><Clock className="inline me-1" /> 截止 {date(b.due_at)}</p>
                          </div>
                          <div className="actions">
                            {role === 'student' && personal && b.own_submission_ids?.length
                              ? <StatusPill status="success">已提交</StatusPill>
                              : <Tag value={b.status} />}
                            <Link className={buttonClass('secondary', 'sm')}
                              href={pathFor(role, '/bindings/' + (b.id || b.binding_id))}>
                              {role === 'teacher' ? '查看提交' : personal ? '查看补练' : '查看作业'}
                            </Link>
                          </div>
                        </div>
                      ))}
                    </Panel>
                  )
                })
              ) : (
                <Blank
                  title="还没有布置作业"
                  description={
                    role === 'teacher'
                      ? '先准备并发布练习，再在练习详情中布置给班级。'
                      : '教师布置后，作业会显示在这里。'
                  }
                />
              )}
            </>
          )}
        </Page>
      )}
    </AsyncContent>
  )
}
function CourseSettings({
  course: d,
  reload,
  notify,
}: {
  course: D
  reload: () => void
  notify: (s: string) => void
}) {
  const [name, setName] = useState(d.course.name),
    [description, setDescription] = useState(d.description || ''),
    [learnings, setLearnings] = useState(d.learnings || ''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      await api('/courses/' + d.course.id, {
        method: 'PATCH',
        etag: d.etag,
        body: {
          name,
          description,
          learnings,
        },
      })
      notify('课程设置已保存')
      reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded>
      <form className="edu-form" onSubmit={save}>
        <h2>课程设置</h2>
        <Field label="课程名称">
          <input
            className={INPUT}
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
        </Field>
        <Field label="课程简介">
          <textarea
            className={TEXTAREA}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <Field label="学习目标">
          <textarea
            className={TEXTAREA}
            value={learnings}
            onChange={(e) => setLearnings(e.target.value)}
          />
        </Field>
        {error && <Notice error>{error}</Notice>}
        <div>
          <Button type="submit" variant="primary" loading={busy}>
            保存设置
          </Button>
        </div>
      </form>
    </Panel>
  )
}
function SourceForm({
  course: d,
  notify,
  onDone,
}: {
  course: D
  notify: (s: string) => void
  onDone: () => void
}) {
  const [ids, select] = useState<string[]>([])
  const [title, setTitle] = useState(''),
    [body, setBody] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      await api(`/courses/${d.course.id}/resources`, {
        method: 'POST',
        etag: d.etag,
        body: {
          kind: 'source_text',
          title,
          text: body,
          policy_version_id: d.policy_version_id,
          knowledge_point_ids: ids,
        },
      })
      setTitle('')
      setBody('')
      select([])
      notify('资料已保存为新版本')
      onDone()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded>
      <form className="edu-form" onSubmit={save}>
        <h2>添加文本资料</h2>
        <Field label="资料标题">
          <input
            className={INPUT}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            required
          />
        </Field>
        <Field label="资料正文">
          <textarea
            className={TEXTAREA}
            rows={7}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            required
            placeholder="粘贴课程讲义或知识点说明"
          />
        </Field>
        <fieldset><legend>关联知识点（请勾选）</legend>
          {(d.knowledge_points || []).map((p: D) => <label key={p.id}>
            <input type="checkbox" checked={ids.includes(p.id)} onChange={ev =>
              select(ev.target.checked ? [...ids, p.id] : ids.filter(x => x !== p.id))} /> {p.label}
          </label>)}
        </fieldset>
        {error && <Notice error>{error}</Notice>}
        <div>
          <Button type="submit" loading={busy} disabled={!ids.length} variant="primary">
            保存资料
          </Button>
        </div>
      </form>
    </Panel>
  )
}
const questionTypes: Record<string, string> = {
  single_choice: '单选题',
  boolean: '判断题',
  short_answer: '简答题',
  code_text: '编程题',
}
const levels: Record<string, string> = { foundation: '基础', standard: '中等', challenge: '困难' }

function initialSections(exam: boolean) {
  return Object.keys(questionTypes).map((type, i) => ({
    type,
    enabled: true,
    count: String(exam ? [4, 2, 2, 2][i] : 1),
    points: String(exam ? [5, 5, 10, 25][i] : [2, 2, 6, 10][i]),
  }))
}

function Generator({
  course: d,
  notify,
  gap,
}: {
  course: D
  gap?: D
  notify: (s: string) => void
}) {
  const courses = useRemote('/courses')
  const executeCapability = d.capabilities?.find((value: D) => value.key === 'generation_execute')
  const fixtureCapability = d.capabilities?.some((value: D) => value.key === 'generation_fixture')
  const points = d.knowledge_points || []
  const point = gap && points.filter((k: D) => k.code === gap.concept_id &&
      (!gap.knowledge_point_id || gap.knowledge_point_id === k.id))
    .sort((a: D, b: D) => b.version - a.version)[0]
  const canExecute = executeCapability?.concept_codes?.includes(gap?.concept_id)
  const basicGap = gap?.strategy === 'foundation' || gap?.difficulty === 'basic'
  const extension = gap?.strategy === 'extension'
  const javaPair = ['java.condition', 'java.boolean']
  // 模板只决定题目内容，提交时始终使用课程正式编号。
  const template = (k: D) => k && ('practice_template_code' in k ? k.practice_template_code : k.code)
  const partners = extension && javaPair.includes(template(point)) ? points
    .filter((k: D) => k.code !== point.code && template(k) !== template(point) && javaPair.includes(template(k)))
    .sort((a: D, b: D) => b.version - a.version) : []
  const partner = partners.length === 1 ? partners[0] : undefined
  const focus = ['boundary_condition', 'boundary_omission', 'syntax_error', 'output_format_error']
    .includes(gap?.error_type) ? gap?.error_type : undefined
  const offlineGap = extension ? partners.length > 0 : gap && (template(point) === 'java.condition' ||
    (basicGap && template(point) === 'java.boolean'))
  const prefillMode = offlineGap ? 'rule_template'
    : canExecute ? 'execute' : !extension && fixtureCapability ? 'fixture' : 'rule_template'
  const router = useRouter(),
    sources = (d.resources || []).filter(
      (r: D) => r.kind === 'source_text' || r.kind === 'lesson'
    ),
    [source, setSource] = useState(sources[0]?.id || ''),
    [requirement, setRequirement] = useState(gap?.requirement ?? ''),
    [selected, setSelected] = useState<string[]>(
      gap ? (point ? [point.id, ...(partner ? [partner.id] : [])] : []) : []
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [generationMode, setGenerationMode] = useState(gap ? prefillMode : executeCapability ? 'execute' : 'rule_template'),
    [resourceKind, setResourceKind] = useState('exercise'),
    [layout, setLayout] = useState(gap ? 'default' : 'exercise'),
    [target, setTarget] = useState(''),
    [duration, setDuration] = useState('0'),
    [ratios, setRatios] = useState<Record<string, string>>({ foundation: '40', standard: '40', challenge: '20' }),
    [rows, setRows] = useState(() => initialSections(false)),
    [difficulty, setDifficulty] = useState(gap?.difficulty === 'medium' ? 'standard' : gap?.difficulty === 'basic' ? 'foundation' : gap?.difficulty === 'hard' ? 'challenge' : gap?.difficulty || 'standard'),
    [confirmed, setConfirmed] = useState(false),
    [budgetLimit, setBudgetLimit] = useState(''),
    [maxCalls, setMaxCalls] = useState(4)
  const fixtureMode = generationMode === 'fixture'
  const executeMode = generationMode === 'execute'
  const configured = !gap && !fixtureMode && (!executeMode || resourceKind === 'exercise') && layout !== 'default'
  const offline = configured && !executeMode
  const distribution = Object.fromEntries(Object.entries(ratios).map(([key, value]) => [key, Number(value)]))
  const percent = Object.values(distribution).reduce((a,b) => a+b, 0)
  const exam = layout === 'exam'
  const sections = rows.filter((row) => row.enabled).map(({ type, count, points }) => ({
    type, count: Number(count), points: Number(points),
  }))
  const count = sections.reduce((sum, row) => sum + row.count, 0)
  const total = sections.reduce((sum, row) => sum + row.count * row.points, 0)
  const kindLabel = layout === 'exam' ? '试卷' : '练习'
  if (gap && point?.code.startsWith('textbook.'))
    return <TextbookGap course={d} gap={gap} />
  if (gap && (!point || (!executeMode && !offlineGap && (!fixtureMode || point.code !== 'java.condition'))))
    return <Notice>{extension
      ? '进阶练习需要两个知识点。离线模板需要课程中同时有条件分支和布尔表达式，请补齐知识点或选用已审核的综合题。'
      : '当前课程没有适配该目标的生成方式，请检查现有题库或联系课程管理员。'}</Notice>
  const eligibleTargets = points.filter((k: D) => {
    if (gap && k.code === point.code) return k.id === point.id
    if (executeMode) return executeCapability?.concept_codes?.includes(k.code)
    if (extension) return partners.some((other: D) => other.id === k.id)
    return fixtureMode ? k.code === 'java.condition' : !offline || javaPair.includes(k.code)
  })
  const targets = selected.filter((id) => eligibleTargets.some((point: D) => point.id === id))
  const issue = !targets.length ? '请至少选择一个目标知识点。'
    : extension && new Set(eligibleTargets.filter((k: D) => targets.includes(k.id)).map((k: D) => k.code)).size < 2
      ? '请选择另一个知识点，与原目标共同组成一道编程题。'
    : !configured ? ''
    : !sections.length ? '请至少勾选一种题型。'
    : target && Number(target) !== total ? `当前合计 ${total} 分，请调整至目标总分 ${target} 分。`
    : percent !== 100 ? '难度占比之和应为 100%。'
    : count > 20 ? '总题数不能超过 20 题。'
    : count < targets.length ? '题数不能少于选中的知识点数。' : ''
  async function generate(e: React.FormEvent) {
    e.preventDefault()
    if (issue || busy || !source || (executeMode && (!confirmed || !budgetLimit))) return
    setBusy(true)
    setError('')
    try {
      const task = await api(`/courses/${d.course.id}/generation-runs`, {
        method: 'POST',
        etag: d.etag,
        body: {
          ...((fixtureMode || executeMode)
            ? { mode: 'course_generator', run_mode: generationMode, resource_kind: resourceKind, difficulty,
                ...(focus ? { practice_focus: focus } : {}),
                max_calls: fixtureMode ? 4 : maxCalls, ...(executeMode ? { confirm_paid: confirmed, ...(configured ? { itemwise: true } : {}) } : {}) }
            : { mode: 'rule_template', ...(extension ? { extension_practice: true }
                : focus ? { practice_focus: focus } : basicGap ? { foundation_practice: true } : {}) }),
          source_version_id: source,
          policy_version_id: d.policy_version_id,
          knowledge_point_ids: targets,
          ...(configured ? { assessment: { kind: layout, difficulty, sections, distribution,
            duration_minutes: Number(duration), ...(target ? { total_points: Number(target) } : {}) } } : {}),
          requirement: requirement.trim() || '按所选教材、知识点与组题设置生成。',
          budget_limit: executeMode ? Number(budgetLimit) : 0,
          max_attempts: 1,
        },
      })
      notify(executeMode ? '已提交课程资源生成任务' : fixtureMode ? '合成候选已生成，请审核后发布' : '规则' + (configured ? kindLabel : '练习') + '已生成，请检查后发布')
      if (task.result_refs?.resource_id)
        router.push(
          pathFor('teacher', `/resources/${task.result_refs.resource_id}`)
        )
      else router.push(pathFor('teacher', `/tasks/${task.id}`))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="edu-split">
      <Panel padded className="min-w-0">
        <form className="edu-form grid-cols-1" onSubmit={generate}
          onChange={(event) => {
            if (!(event.target instanceof HTMLInputElement) || event.target.name !== 'confirm_paid') setConfirmed(false)
          }}>
          <h2>{gap ? '按缺题目标备课' : '按课程资料备课'}</h2>
          {gap && !executeMode && <Notice>当前使用固定题目。若学生已做过相同题目，再次生成也不会重复推荐。</Notice>}
          {extension && <Notice>进阶题需在同一道编程题中考查两个知识点。请在目标知识点中确认另一项，审核时核对实际题意。</Notice>}
          {gap && offlineGap && canExecute && (extension || focus) && (
            <Field label="补题方式">
              <select className={INPUT} value={generationMode} onChange={(event) => {
                setGenerationMode(event.target.value)
                setSelected([point.id, ...(partner ? [partner.id] : [])])
                setConfirmed(false)
                setBudgetLimit('')
              }}>
                <option value="rule_template">固定练习 · 免费</option>
                <option value="execute">按教材调用模型 · 需确认预算</option>
              </select>
            </Field>
          )}
          <p className="edu-muted">
            选择教材和目标知识点，生成练习、试卷或讲义，审核后可发布给班级。
          </p>
          {!gap && (fixtureCapability || executeCapability) && (
            <Field label="生成方式">
              <select className={INPUT} value={generationMode} onChange={(e) => {
                const mode = e.target.value
                setGenerationMode(mode)
                if (mode === 'rule_template') setResourceKind('exercise')
                if (mode === 'fixture') setLayout('default')
                else if (fixtureMode) { setLayout('exercise'); setRows(initialSections(false)); setTarget(''); setDuration('0') }
                setConfirmed(false)
                setSelected([])
              }}>
                <option value="rule_template">规则模板</option>
                {fixtureCapability && <option value="fixture">研究生成联调（合成样例）</option>}
                {executeCapability && <option value="execute">模型生成课程资源</option>}
              </select>
            </Field>
          )}
          <Field label="课程">
            <select className={INPUT} value={d.course.id}
              onChange={(e) => router.push(pathFor('teacher', `/courses/${e.target.value}/generate`))}>
              <option value={d.course.id}>{d.course.name}</option>
              {items(courses.data).filter((c: D) => c.id !== d.course.id).map((c: D) =>
                <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </Field>
          <Field label="来源资料">
            <select
              className={INPUT}
              value={source}
              onChange={(e) => setSource(e.target.value)}
              required
            >
              <option value="">请选择已准备好的资料</option>
              {sources.map((s: D) => (
                <option key={s.id} value={s.id}>
                  {s.title} · 第{s.version}版
                </option>
              ))}
            </select>
          </Field>
          <details className="rounded-lh-control border border-lh-border p-3">
            <summary className="cursor-pointer text-lh-ui">
              <strong>目标知识点（多选）</strong> · {eligibleTargets.filter((k: D) => targets.includes(k.id)).map((k: D) => k.label).join('、') || '请选择'}
            </summary>
            <div className="edu-stack mt-3 max-h-48 overflow-auto">
              {eligibleTargets.map((k: D) => (
                <label key={k.id} className="edu-inline">
                  <input
                    type="checkbox"
                    disabled={!!gap && (!extension || k.id === point.id)}
                    checked={selected.includes(k.id)}
                    onChange={(e) =>
                      setSelected(
                        extension && !executeMode ? [point.id, ...(e.target.checked ? [k.id] : [])]
                        : e.target.checked
                          ? [...selected, k.id]
                          : selected.filter((x) => x !== k.id)
                      )
                    }
                    className="!h-4 !w-4"
                  />
                  {k.label}
                </label>
              ))}
            </div>
          </details>
          <fieldset>
            <legend className="font-semibold mb-2">资源类型</legend>
            <div className="edu-inline">
              {['讲义', '练习', '试卷'].map((name, i) => (
                <label key={name} className="edu-inline cursor-pointer rounded-lh-control border border-lh-border px-3 py-2 has-checked:bg-lh-surface-muted has-checked:font-semibold has-disabled:opacity-50">
                  <input type="radio" name="resource" disabled={!!gap || (i === 0 ? generationMode === 'rule_template' : i === 2 && fixtureMode)}
                    checked={resourceKind === 'lesson' ? i === 0 : exam ? i === 2 : i === 1}
                    onChange={() => {
                      setResourceKind(i === 0 ? 'lesson' : 'exercise')
                      setLayout(i === 2 ? 'exam' : fixtureMode ? 'default' : 'exercise')
                      setRows(initialSections(i === 2))
                      setTarget(i === 2 ? '100' : '')
                      setDuration(i === 2 ? '90' : '0')
                    }} />
                  {name}
                </label>
              ))}
            </div>
          </fieldset>
          {!gap && !exam && resourceKind === 'exercise' && !fixtureMode && (
            <label className="edu-inline">
              <input type="checkbox" checked={layout === 'default'}
                onChange={(e) => setLayout(e.target.checked ? 'default' : 'exercise')} />
              {executeMode ? '使用默认配套练习' : '使用固定练习（两道判断题）'}
            </label>
          )}
          {!configured && (fixtureMode || executeMode) && (
              <Field label="难度">
                <select className={INPUT} disabled={!!gap} value={difficulty} onChange={(e) => setDifficulty(e.target.value)}>
                  <option value="foundation">基础</option>
                  <option value="standard">中等</option>
                  <option value="challenge">困难</option>
                </select>
              </Field>
          )}
          {configured && (
            <fieldset className="min-w-0">
              <legend className="font-semibold mb-2">题型与分值</legend>
              <p className="edu-small edu-muted mb-3">勾选需要的题型。总计最多 20 题，每题 1 至 100 整分。</p>
              <div className="grid grid-cols-[auto_minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-lh-inline text-lh-ui tabular-nums">
                <span>题型</span><span>题数</span><span>每题分值</span><span>小计</span>
                {rows.map((row) => (
                  <React.Fragment key={row.type}>
                    <label className="edu-inline">
                      <input type="checkbox" checked={row.enabled} onChange={() =>
                        setRows(rows.map((r) => r.type === row.type ? { ...r, enabled: !r.enabled } : r))} />
                      {questionTypes[row.type]}
                    </label>
                    {(['count', 'points'] as const).map((field) => (
                      <input key={field} className={INPUT + ' min-w-0'} type="number" required
                        aria-label={questionTypes[row.type] + (field === 'count' ? '题数' : '每题分值')}
                        min={1} max={field === 'count' ? 20 : 100}
                        disabled={!row.enabled}
                        value={row[field]} onChange={(e) => {
                          const value = e.target.value
                          setRows(rows.map((r) => r.type === row.type ? { ...r, [field]: value } : r))
                        }} />
                    ))}
                    <span className="text-end">{row.enabled ? Number(row.count) * Number(row.points) : '—'}</span>
                  </React.Fragment>
                ))}
              </div>
              <output className="block text-end font-semibold mt-3">{count} 题 · 共 {total} 分</output>
              <div className="edu-form-row my-4">
                <Field label={exam ? '目标总分（必填）' : '目标总分（选填）'}>
                  <input className={INPUT} type="number" min={1} max={2000} required={exam}
                    value={target} placeholder="按题型合计" onChange={(e) => setTarget(e.target.value)} />
                </Field>
                <Field label={exam ? '考试时长（分钟）' : '限时（分钟，0 不限时）'}>
                  <input className={INPUT} type="number" min={exam ? 1 : 0} max={600} required
                    value={duration} onChange={(e) => setDuration(e.target.value)} />
                </Field>
              </div>
              <div className="edu-inline justify-between mb-2">
                <strong>难度占比</strong>
                <output>合计 {percent}%</output>
              </div>
              <div className="grid grid-cols-3 gap-lh-inline">
                {Object.entries(levels).map(([key, name]) => (
                  <Field key={key} label={name + '（%）'}>
                    <input className={INPUT} type="number" min={0} max={100} required
                      value={ratios[key]} onChange={(e) => setRatios({ ...ratios, [key]: e.target.value })} />
                  </Field>
                ))}
              </div>
            </fieldset>
          )}
          {offline && <Notice>请选择 Java 条件与逻辑课程教材。离线组题仅支持布尔表达式与条件分支。</Notice>}
          {issue && <Notice error>{issue}</Notice>}
          <Field label={offline ? '附加要求（作为卷首说明，不影响离线模板）' : '附加要求'}>
            <textarea
              className={TEXTAREA}
              readOnly={!!gap && !executeMode} value={requirement}
              maxLength={4000}
              onChange={(e) => setRequirement(e.target.value)}
            />
          </Field>
          {executeMode && (
            <>
              <Field label={configured ? '本次组题总预算（元）' : '本次生成总预算（元）'}>
                <input className={INPUT} type="number" min="0.000001" step="any"
                  max={executeCapability.maximum_task_budget} required value={budgetLimit}
                  onChange={(e) => { setBudgetLimit(e.target.value); setConfirmed(false) }} />
              </Field>
              <p className="edu-small edu-muted">
                {configured ? '全部题目共用这笔预算，包含生成、审核和修订。' : '生成、审核和修订共用这笔预算。'}
                系统按配置单价预留额度，余额不足或费用无法确认时停止请求。
              </p>
              <Field label={configured ? `每题请求上限（共 ${count} 题，最多 ${count * maxCalls} 次请求，共用课程审批额度）` : '模型请求次数上限'}>
                <input className={INPUT} type="number" min={2} max={8} required value={maxCalls}
                  onChange={(e) => { setMaxCalls(Number(e.target.value)); setConfirmed(false) }} />
              </Field>
              <label className="edu-inline">
                <input type="checkbox" name="confirm_paid" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} required />
                我确认本次备课会发送所选资料和教学要求给模型，供应商可能计费。
              </label>
            </>
          )}
          {error && <Notice error>{error}</Notice>}
          <div>
            {executeMode ? (
              <AIButton type="submit" disabled={busy || !source || !!issue || !confirmed || !budgetLimit}>
                {busy ? '正在提交…' : '开始生成'}
              </AIButton>
            ) : (
              <Button variant="primary" type="submit" loading={busy}
                disabled={!source || !!issue || (fixtureMode && targets.length !== 1)}>
                开始生成
              </Button>
            )}
          </div>
        </form>
      </Panel>
      <Panel padded className="edu-stack min-[1101px]:sticky min-[1101px]:top-20">
        <div className="edu-inline">
          <ListChecks size={25} />
          <h3>生成预览</h3>
        </div>
        <p>{configured ? (executeMode ? '模型生成' : '离线模板') + ' · ' + kindLabel + ` · ${count} 题 / ${total} 分` : executeMode ? '按教材和教学目标生成' : fixtureMode ? '固定响应的课程样例' : extension ? '跨知识点进阶编程题 · 1 题 / 10 分' : focus ? '专项编程题 · 1 题 / 10 分' : '固定 Java 判断题模板'}</p>
        {configured && (
          <dl className="grid grid-cols-[1fr_auto] gap-2 text-lh-ui tabular-nums">
            {sections.map((row) => (
              <React.Fragment key={row.type}>
                <dt>{questionTypes[row.type]} · {row.count} 题</dt>
                <dd className="text-end">{row.count * row.points} 分</dd>
              </React.Fragment>
            ))}
            <dt>作答时长</dt>
            <dd className="text-end">{Number(duration) ? duration + ' 分钟' : '不限时'}</dd>
            {executeMode && <>
              <dt>模型请求上限</dt>
              <dd className="text-end">{count * maxCalls} 次</dd>
            </>}
          </dl>
        )}
        <p className="edu-small edu-muted">
          {configured ? '发布前请逐题核对教材出处、答案和分值。试卷按作业布置，简答题和编程题由教师批阅，平台不运行代码。' : executeMode || fixtureMode ? '讲义发布后可阅读。练习发布并布置后，推荐系统可按画像匹配给学生。' : extension || focus ? '教师按评分标准批阅，系统不运行学生代码。' : '规则模板生成两道布尔判断题。'}
        </p>
        <Notice>
          {executeCapability || fixtureCapability
            ? '生成的内容先保存为候选，需要教师复核后发布；合成样例会单独标注。'
            : '当前课程提供规则模板；模型生成未配置，规则练习不标记为 AI 生成。'}
        </Notice>
      </Panel>
    </div>
  )
}

function Questions({
  content,
  teacherPoints,
  focusPosition,
  answers,
  onChange,
  readOnly = false,
}: {
  content: D
  teacherPoints?: D[]
  focusPosition?: number
  answers?: D[]
  onChange?: (id: string, value: any) => void
  readOnly?: boolean
}) {
  const anchor = useId()
  // 仅在进入页面时定位，编辑答案时不抢焦点。
  useEffect(() => {
    if (!focusPosition || !onChange) return
    const frame = requestAnimationFrame(() => {
      const target = document.getElementById(anchor)
      target?.focus({ preventScroll: true })
      target?.scrollIntoView({ block: 'center' })
    })
    return () => cancelAnimationFrame(frame)
  }, [anchor, focusPosition, Boolean(onChange), content?.questions?.length])
  return (
    <div className="edu-stack">
      {content?.assessment && (
        <div className="edu-inline">
          <StatusPill status="neutral">
            {!content.assessment.distribution && levels[content.assessment.difficulty]}{content.assessment.kind === 'exam' ? '试卷' : '练习'}
          </StatusPill>
          {content.assessment.duration_minutes > 0 && <span>{content.assessment.duration_minutes} 分钟</span>}
          {content.assessment.sections.map((row: D) => (
            <span key={row.type} className="edu-small">{questionTypes[row.type]} {row.count} × {row.points} 分</span>
          ))}
        </div>
      )}
      {content?.body_text && (
        <Panel padded>
          <p className="edu-content">{content.body_text}</p>
        </Panel>
      )}
      {content?.questions?.map((q: D, i: number) => {
        const value = answers?.find((a) => a.item_id === q.item_id)?.value
        return (
          <Panel className="edu-question" key={q.item_id}>
            <div className="edu-inline justify-between">
              <h3 id={focusPosition === i + 1 ? anchor : undefined} tabIndex={-1} className="edu-inline">
                题目 {i + 1} · {questionTypes[q.type] || '题目'}{q.difficulty && ` · ${levels[q.difficulty] || q.difficulty}`}
                {focusPosition === i + 1 && <StatusPill status="neutral">本次推荐</StatusPill>}
              </h3>
              <span className="edu-small edu-muted">{q.maximum_score} 分</span>
            </div>
            <p className="edu-content my-4">{q.prompt}</p>
            {(!onChange || readOnly) && q.choices?.map((c: D) => (
              <p className="edu-content mb-2" key={c.key}>{c.key}. {c.label}</p>
            ))}
            {q.rubric && <p className="edu-small edu-muted mb-3">评分标准 · {q.rubric}</p>}
            {teacherPoints && q.source_locator && (
              <div className="edu-small edu-muted">
                <p>知识点：{q.knowledge_point_ids?.map((id: string) =>
                  teacherPoints.find((point) => point.id === id)?.label || id).join('、')}</p>
                <p className="edu-content">教材出处：{q.source_locator}</p>
              </div>
            )}
            {onChange && !readOnly ? (
              q.type === 'boolean' ? (
                <div className="edu-choices">
                  {[true, false].map((v) => (
                    <label className="edu-choice" key={String(v)}>
                      <input
                        type="radio"
                        name={q.item_id}
                        checked={value === v}
                        onChange={() => onChange(q.item_id, v)}
                      />
                      {v ? '正确（true）' : '错误（false）'}
                    </label>
                  ))}
                </div>
              ) : q.type === 'single_choice' ? (
                <div className="edu-choices">
                  {q.choices?.map((c: D) => (
                    <label className="edu-choice" key={c.key ?? c.id ?? c.value}>
                      <input
                        type="radio"
                        name={q.item_id}
                        checked={value === (c.key ?? c.id ?? c.value)}
                        onChange={() => onChange(q.item_id, c.key ?? c.id ?? c.value)}
                      />
                      {c.key}. {c.label}
                    </label>
                  ))}
                </div>
              ) : (
                <textarea
                  className={q.type === 'code_text' ? TEXTAREA + ' font-mono' : TEXTAREA}
                  aria-label={`第 ${i + 1} 题作答`}
                  maxLength={20000}
                  rows={q.type === 'code_text' ? 9 : 4}
                  value={value ?? ''}
                  onChange={(e) => onChange(q.item_id, e.target.value)}
                  placeholder={
                    q.type === 'code_text'
                      ? '在此保存 Java 代码文本，本版不执行代码'
                      : '写下你的回答'
                  }
                />
              )
            ) : (
              answers && (
                <div className="edu-notice">
                  <span className="edu-content">
                    作答：
                    {value === true
                      ? 'true'
                      : value === false
                        ? 'false'
                        : String(value ?? '未作答')}
                  </span>
                </div>
              )
            )}
          </Panel>
        )
      })}
    </div>
  )
}
function PracticeTags({ resource, policyId, onSaved }: {
  resource: D
  policyId: string
  onSaved: () => void
}) {
  const questions: D[] = resource.content.questions
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  async function save(e: React.FormEvent) {
    e.preventDefault()
    if (saving || !Object.keys(edits).length) return
    setSaving(true)
    setError('')
    try {
      const updated = questions.map((q) => {
        if (!Object.prototype.hasOwnProperty.call(edits, q.item_id)) return q
        const tag = edits[q.item_id]
        return { ...q, error_tags: tag ? [tag] : [] }
      })
      await api('/resources/' + resource.resource_id + '/versions', {
        method: 'POST', etag: resource.etag,
        body: {
          expected_version: resource.version.version, policy_version_id: policyId,
          content: { ...resource.content, questions: updated },
          restricted_content: resource.restricted_content, reason: '教师核对并修订逐题专项标签',
        },
      })
      onSaved()
    } catch (ex) {
      setError((ex as Error).message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Panel padded>
      <details>
        <summary>设置每道题的练习重点</summary>
        <form className="edu-form mt-3" onSubmit={save}>
          <p className="edu-small edu-muted">
            请按题目实际考查的内容选择。修改后生成新版本，需重新检查、审核、发布和布置。已布置的作业保持原样。
          </p>
          {questions.map((q, index) => (
            <Field key={q.item_id} label={`第 ${index + 1} 题 · ${q.prompt.slice(0, 42)}`}>
              <select className={INPUT} disabled={saving}
                value={edits[q.item_id] ?? '__keep'}
                onChange={(e) => {
                  const next = { ...edits }
                  if (e.target.value === '__keep') delete next[q.item_id]
                  else next[q.item_id] = e.target.value
                  setEdits(next)
                }}>
                <option value="__keep">保留当前设置（{q.error_tags?.map((t: string) => errorLabels[t] || t).join('、') || '通用练习'}）</option>
                <option value="">通用练习</option>
                {Object.entries(errorLabels).filter(([tag]) => !['insufficient_evidence', 'boundary_condition'].includes(tag))
                  .map(([tag, name]) => <option key={tag} value={tag}>{name}</option>)}
              </select>
            </Field>
          ))}
          {error && <Notice error>{error}</Notice>}
          <Button type="submit" loading={saving} disabled={!Object.keys(edits).length}>保存为新版本</Button>
        </form>
      </details>
    </Panel>
  )
}

function Resource({
  role,
  id,
  notify,
}: {
  role: string
  id: string
  notify: (s: string) => void
}) {
  const state = useRemote('/resources/' + id),
    course = useRemote(state.data ? '/courses/' + state.data.course_id : null),
    [classId, setClassId] = useState(''),
    [reason, setReason] = useState('已核对题目、答案与课程目标。'),
    [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  useEffect(() => {
    if (course.data?.classes?.[0] && !classId)
      setClassId(String(course.data.classes[0].id))
  }, [course.data])
  async function command(kind: string, body: D) {
    if (!state.data) return
    setBusy(kind)
    setError('')
    try {
      await api(`/resource-versions/${state.data.version.id}/${kind}`, {
        method: 'POST',
        etag: state.data.etag,
        body,
      })
      notify(kind === 'checks' ? '检查记录已保存' : '发布状态已更新')
      state.reload()
      course.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  return (
    <AsyncContent state={state}>
      {(d) => {
        const validation =
            d.checks?.findLast(
              (c: D) => c.check_kind === 'deterministic' && c.verdict === 'pass'
            ) ||
            d.checks?.find(
              (c: D) => c.check_kind === 'deterministic' && c.verdict === 'pass'
            ),
          review = d.checks?.findLast(
            (c: D) => c.check_kind === 'human_review' && c.verdict === 'approve'
          ),
          events = (d.publication_events || [])
            .filter((p: D) => String(p.usergroup_id) === classId)
            .sort((a: D, b: D) => b.event_no - a.event_no),
          event = events[0]
        return (
          <Page
            title={d.title}
            subtitle={role === 'teacher' ? `课程内容 · 第 ${d.version.version} 版` : '学习资料'}
            actions={
              <Link
                className={buttonClass('secondary')}
                href={pathFor(role, `/courses/${d.course_id}/resources`)}
              >
                返回课程
              </Link>
            }
          >
            <div className="edu-meta">
              <Tag
                value={
                  d.version.publication_action === 'publish'
                    ? 'published'
                    : d.version.processing_state
                }
              />
              {role === 'teacher' && (
                <span>
                  {d.version.generation_mode === 'rule_template'
                    ? '离线组题'
                    : d.version.generation_mode === 'research_generator'
                      ? '研究生成候选'
                      : '课程资料'}
                </span>
              )}
              <span>{label(d.version.provenance)}</span>
              {d.kind === 'exercise' && <span>编号 {d.version.id.slice(0, 8)}</span>}
            </div>
            <div className="edu-split">
              <Questions content={d.content} teacherPoints={role === 'teacher' ? course.data?.knowledge_points || [] : undefined} />
              <div className="edu-stack">
                {role === 'teacher' && d.source_materials?.length > 0 && (
                  <Panel padded className="edu-stack">
                    <h2>教材依据</h2>
                    {d.source_materials.map((source: D) => (
                      <details key={source.resource_version_id}>
                        <summary>{source.title} · 第 {source.version} 版</summary>
                        <p className="edu-small edu-muted">{source.locator}</p>
                        <pre className="edu-content whitespace-pre-wrap">{source.body_text}</pre>
                      </details>
                    ))}
                  </Panel>
                )}
                {role === 'teacher' && d.kind === 'exercise' && d.content.assessment?.kind === 'exercise'
                  && d.content.questions?.length > 0 && d.restricted_content && (
                  <PracticeTags key={d.version.id} resource={d}
                    policyId={course.data?.policy_version_id || d.version.policy_version_id}
                    onSaved={() => {
                      notify('练习重点已保存，请检查并审核新版本')
                      state.reload()
                      course.reload()
                    }} />
                )}
                {role === 'teacher' ? (
                  <Panel padded className="edu-stack">
                    <h2>内容检查与发布</h2>
                    <div className="edu-inline">
                      <Tag value={d.version.validation_verdict || 'pending'} />
                      {d.version.forced_review && (
                        <Tag
                          value={d.version.review_verdict || 'needs_review'}
                        />
                      )}
                    </div>
                    <Button
                      loading={busy === 'checks'}
                      onClick={() =>
                        command('checks', {
                          check_kind: 'deterministic',
                          policy_version_id:
                            course.data?.policy_version_id ||
                            d.version.policy_version_id,
                        })
                      }
                      icon={<ListChecks />}
                    >
                      运行内容检查
                    </Button>
                    <Field label="处理说明">
                      <textarea
                        className={TEXTAREA}
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        maxLength={4000}
                      />
                    </Field>
                    {validation && (
                      <div className="edu-inline">
                        <Button
                          disabled={!!busy || !reason.trim()}
                          onClick={() =>
                            command('checks', {
                              check_kind: 'human_review',
                              policy_version_id:
                                course.data?.policy_version_id ||
                                d.version.policy_version_id,
                              validation_id: validation.id,
                              verdict: 'approve',
                              reason,
                            })
                          }
                        >
                          确认审核通过
                        </Button>
                      </div>
                    )}
                    <Field label="发布班级">
                      <select
                        className={INPUT}
                        value={classId}
                        onChange={(e) => setClassId(e.target.value)}
                      >
                        {course.data?.classes?.map((c: D) => (
                          <option key={c.id} value={c.id}>
                            {c.name}
                          </option>
                        ))}
                      </select>
                    </Field>
                    <Button
                      variant="primary"
                      loading={busy === 'publication-events'}
                      disabled={
                        !validation ||
                        !classId ||
                        !reason.trim() ||
                        (d.version.forced_review && !review)
                      }
                      onClick={() =>
                        command('publication-events', {
                          action:
                            event?.action === 'publish'
                              ? 'withdraw'
                              : 'publish',
                          usergroup_id: Number(classId),
                          expected_event_no: event?.event_no || 0,
                          previous_event_id: event?.id || null,
                          validation_id: validation?.id || null,
                          review_id: review?.id || null,
                          policy_version_id:
                            course.data?.policy_version_id ||
                            d.version.policy_version_id,
                          reason,
                        })
                      }
                    >
                      {event?.action === 'publish'
                        ? '撤回该班发布'
                        : '发布给班级'}
                    </Button>
                    {d.version.forced_review && !review && (
                      <p className="edu-small edu-muted">
                        此版本必须完成教师复核后才能发布。
                      </p>
                    )}
                    {error && <Notice error>{error}</Notice>}
                  </Panel>
                ) : (
                  <Panel padded className="edu-stack">
                    <h2>阅读与练习</h2>
                    <p className="edu-small edu-muted">
                      阅读完成后，回到课程作业开始你的练习。
                    </p>
                    <Link
                      className={buttonClass('primary')}
                      href={pathFor(
                        role,
                        `/courses/${d.course_id}/assignments`
                      )}
                    >
                      查看课程作业
                    </Link>
                    <Notice>
                      课程问答尚未接通，当前支持资料阅读与作业反馈。
                    </Notice>
                  </Panel>
                )}
                {role === 'teacher' && d.restricted_content && (
                  <Panel padded>
                    <h3>教师参考答案</h3>
                    {d.content.questions?.some((q: D) => q.error_tags?.length) &&
                      <Notice>专项标签为 {d.content.questions.flatMap((q: D) => q.error_tags || []).map((tag: string) => errorLabels[tag] || tag).join("、")}。请核对题干与答案，不相符请驳回。</Notice>}
                    {(d.version.generation_mode === 'research_generator' || d.candidate_history) && (
                      <>
                        <p>{d.version.provenance === 'simulated' ? '合成样例' : '模型生成'} · 第 {d.version.version} 版</p>
                        <pre className="edu-content whitespace-pre-wrap">{d.restricted_content.grading_notes}</pre>
                        {d.candidate_history?.map((version: D) => (
                          <details key={version.version}>
                            <summary>第 {version.version} 版候选</summary>
                            {version.content.questions.map((question: D) => (
                              <pre key={question.item_id} className="edu-content whitespace-pre-wrap">{question.prompt}</pre>
                            ))}
                            <pre className="edu-content whitespace-pre-wrap">{version.grading_notes}</pre>
                          </details>
                        ))}
                      </>
                    )}
                    <div className="edu-stack mt-3">
                      {(
                        d.restricted_content.answer_keys ||
                        d.restricted_content.answers ||
                        []
                      ).map((a: D, i: number) => (
                        <p key={i} className="edu-small edu-content">
                          {a.item_id}：{String(a.value ?? a.answer)}{' '}
                          {a.rationale || a.explanation}
                        </p>
                      ))}
                    </div>
                  </Panel>
                )}
              </div>
            </div>
            {role === 'teacher' &&
              d.kind === 'exercise' &&
              event?.action === 'publish' &&
              course.data && (
                <BindingForm
                  resource={d}
                  course={course.data}
                  publication={event}
                  notify={notify}
                />
              )}
            {role === 'teacher' && <Panel padded>
              <h3 className="mb-3">版本与处理记录</h3>
              <div className="edu-timeline">
                {d.checks?.length ? (
                  d.checks.map((c: D) => (
                    <div key={c.id}>
                      <div className="edu-inline">
                        <Tag value={c.verdict} />
                        <span className="edu-small">
                          {c.check_kind === 'human_review'
                            ? '教师审核'
                            : '规则检查'}
                        </span>
                      </div>
                      <p>{date(c.created_at)}</p>
                    </div>
                  ))
                ) : (
                  <p className="edu-muted">当前显示你有权阅读的内容版本。</p>
                )}
              </div>
            </Panel>}
            {role === 'student' && <Notes courseId={d.course_id} />}
          </Page>
        )
      }}
    </AsyncContent>
  )
}
function BindingForm({
  resource: r,
  course: c,
  publication: p,
  notify,
}: {
  resource: D
  course: D
  publication: D
  notify: (s: string) => void
}) {
  const router = useRouter(),
    [title, setTitle] = useState(r.content.assessment ? `${r.title} · ${r.version.id.slice(0, 8)}` : r.title),
    [due, setDue] = useState(
      new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 16)
    ),
    exam = r.content.assessment?.kind === 'exam',
    [release, setRelease] = useState(exam ? 'after_due' : 'after_effective'),
    [attempts, setAttempts] = useState(exam ? '1' : '2'),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      const questions = r.content.questions || [],
        criteria = questions.map((q: D) => ({
          criterion_id: q.item_id,
          item_id: q.item_id,
          description: q.rubric || '按题目答案与要求评分',
          maximum_score: q.maximum_score,
          knowledge_point_ids: q.knowledge_point_ids || [],
        }))
      const b = await api(`/courses/${c.course.id}/bindings`, {
        method: 'POST',
        etag: c.etag,
        body: {
          assignment_id: null,
          title,
          description: exam ? '请独立完成试卷，截止后查看答案。' : '请独立完成练习，提交后查看反馈。',
          resource_version_id: r.version.id,
          rubric_version_id: null,
          new_rubric: {
            criteria,
            maximum_score: questions.reduce(
              (s: number, q: D) => s + q.maximum_score,
              0
            ),
          },
          policy_version_id: c.policy_version_id,
          publication_event_id: p.id,
          usergroup_id: p.usergroup_id,
          opens_at: new Date().toISOString(),
          due_at: new Date(due).toISOString(),
          max_attempts: Number(attempts),
          answer_release: release,
          allow_review: c.allow_review !== false,
        },
      })
      notify('作业已布置给班级')
      router.push(pathFor('teacher', `/bindings/${b.id || b.binding_id}`))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded>
      <form className="edu-form" onSubmit={submit}>
        <h2>{r.content.assessment?.kind === 'exam' ? '将试卷布置为作业' : '将此版本布置为作业'}</h2>
        <p className="edu-small edu-muted">
          题目和评分规则将在布置时冻结。班级：
          {c.classes?.find((x: D) => x.id === p.usergroup_id)?.name ||
            p.usergroup_id}
        </p>
        {c.allow_review === false && <Notice>当前课程未开放学生成绩复核申请。</Notice>}
        <Field label="作业标题">
          <input
            className={INPUT}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            required
          />
        </Field>
        <div className="edu-form-row">
          <Field label="截止时间">
            <input
              type="datetime-local"
              className={INPUT}
              value={due}
              onChange={(e) => setDue(e.target.value)}
              required
            />
          </Field>
          <Field label="允许尝试次数">
            <input
              type="number"
              min={1}
              max={10}
              className={INPUT}
              disabled={exam}
              value={attempts}
              onChange={(e) => setAttempts(e.target.value)}
              required
            />
          </Field>
        </div>
        <Field label="答案开放时间">
          <select className={INPUT} value={release} onChange={(e) => setRelease(e.target.value)} disabled={exam}>
            <option value="after_due">截止后</option>
            {!exam && <>
              <option value="after_effective">成绩生效后</option>
              <option value="after_submit">提交后</option>
              <option value="never">不开放</option>
            </>}
          </select>
        </Field>
        {release === 'after_submit' && <Notice>首次提交后即可查看答案，可能影响后续尝试。</Notice>}
        {error && <Notice error>{error}</Notice>}
        <div>
          <Button type="submit" variant="primary" loading={busy}>
            布置作业
          </Button>
        </div>
      </form>
    </Panel>
  )
}
// A ranked recommendation may offer one standalone question. The full class
// assignment stays available at its own URL with its original submission rules.
function practicePreview(source: D): D {
  if (!source.personal_available) return source
  const target = source.question_content?.questions?.[source.recommended_position - 1]
  if (!target) return source
  return {
    ...source,
    title: '个人补练',
    description: source.title,
    question_content: { questions: [target] },
    maximum_score: target.maximum_score,
    max_attempts: 1,
    own_submission_ids: [],
    answer_key: undefined,
  }
}

function Binding({
  role,
  id,
  notify,
  source,
  recommendationId,
  rank,
}: {
  role: string
  id: string
  source?: string
  recommendationId?: string
  rank?: number
  notify: (s: string) => void
}) {
  const router = useRouter(),
    state = useRemote(source || '/bindings/' + id),
    submissions = useRemote(
      role === 'teacher' ? `/bindings/${id}/submissions` : null
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  async function start(displayed: D) {
    setBusy(true)
    setError('')
    try {
      const d = source ? await api(source) : displayed
      const option = source ? d.start_option : null
      if (source && (!option || !['normal', 'grant', 'resume'].includes(option.kind)))
        throw new Error('推荐练习的作答资格已变化，请返回课程刷新。')
      const selected = displayed.personal_available ? displayed.question_content.questions[0] : null
      if (Boolean(selected) !== Boolean(d.personal_available) ||
          (selected && selected.item_id !== d.question_content.questions[d.recommended_position - 1]?.item_id))
        throw new Error('练习已更新，请返回学习建议，重新选择题目。')
      const focus = selected ? '/1' : source && d.recommended_position ? `/${d.recommended_position}` : ''
      const draft = d.recipient?.attempts?.find((a: D) =>
        a.status === 'draft' && (!source || (option.kind === 'resume' && a.id === option.attempt_id)))
      if (source && option.kind === 'resume' && !draft)
        throw new Error('草稿状态已变化，请返回课程刷新。')
      if (draft) {
        router.push(pathFor('student', `/attempts/${draft.id}${focus}`))
        return
      }
      const a = await api(`/bindings/${id}/attempts`, {
        method: 'POST',
        etag: d.etag,
        body: {
          recipient_id: d.recipient.id,
          ...(recommendationId ? { recommendation_id: recommendationId, recommendation_rank: rank } : {}),
          ...(selected ? { personal_practice: true, recommended_item_id: selected.item_id } : {}),
          resubmission_grant_id: source
            ? option.resubmission_grant_id
            : d.recipient.active_grants?.[0]?.id || null,
        },
      })
      router.push(pathFor('student', `/attempts/${a.id}${focus}`))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (source && state.error) {
    const course = source.split('/')[2]
    return <Notice error>
      <p>{state.error}</p>
      <Link className={buttonClass('secondary', 'sm')} href={pathFor('student', `/courses/${course}/state`)}>
        查看当前学习建议
      </Link>
    </Notice>
  }
  return (
    <AsyncContent state={state}>
      {(data) => {
        const d = practicePreview(data)
        const finished = d.personal_practice && d.own_submission_ids?.length > 0
        return (
        <Page
          title={d.title}
          subtitle={d.description}
          actions={
            <Link
              className={buttonClass('secondary')}
              href={pathFor(role, `/courses/${d.course_id}/assignments`)}
            >
              返回课程
            </Link>
          }
        >
          <div className="edu-meta">
            <Tag value={d.status} />
            <span>截止 {date(d.due_at)}</span>
            <span>最多 {d.max_attempts} 次尝试</span>
            <span>
              满分{' '}
              {d.maximum_score ||
                d.grading_criteria?.reduce(
                  (s: number, x: D) => s + x.maximum_score,
                  0
                )}{' '}
              分
            </span>
          </div>
          {error && <Notice error>{error}</Notice>}
          {role === 'student' ? (
            <>
              <Panel padded className="edu-stack">
                <h2>{d.recommended_position ? `本次推荐第 ${d.recommended_position} 题` : '完成这次练习'}</h2>
                {d.personal_available ? (
                  <div className="edu-stack">
                    <p>只需提交这一题，单独计分，不占用班级作业的作答次数。</p>
                    <Link className={buttonClass('secondary', 'sm')} href={pathFor('student', `/bindings/${d.id}`)}>
                      查看原班级作业
                    </Link>
                  </div>
                ) : d.recommended_position && <p>本次继续原作业，提交时需完成整份作业。</p>}
                {d.duration_minutes > 0 && <Notice>每次限时 {d.duration_minutes} 分钟，开始后持续计时。请在限时和作业截止时间内正式提交。</Notice>}
                <p>每次提交都会保留记录。请先保存草稿，再确认提交。</p>
                <div>
                  <Button
                    variant="primary"
                    loading={busy}
                    disabled={d.status !== 'assigned' || !d.recipient || finished}
                    onClick={() => start(d)}
                  >
                    {finished ? '已提交补练' : d.personal_available ? '进入个人补练'
                      : d.recipient?.attempts?.some((a: D) => a.status === 'draft')
                      ? '继续作答'
                      : '开始新的尝试'}
                  </Button>
                </div>
              </Panel>
              {d.own_submission_ids?.length > 0 && (
                <Panel padded>
                  <h2 className="mb-2">我的提交记录</h2>
                  {d.own_submission_ids.map((s: string, i: number) => (
                    <div className="edu-list-row" key={s}>
                      <span>提交记录 {i + 1}</span>
                      <Link
                        href={pathFor(role, `/submissions/${s}`)}
                        className={buttonClass('secondary', 'sm')}
                      >
                        查看结果
                      </Link>
                    </div>
                  ))}
                </Panel>
              )}
              <Questions focusPosition={d.personal_available ? 1 : d.recommended_position} content={d.question_content || { questions: [] }} />
              {!!d.answer_key?.answers?.length && (
                <Panel padded className="edu-stack">
                  <h3>参考答案与解析</h3>
                  {d.answer_key.answers.map((a: D, i: number) => (
                    <p key={a.item_id} className="edu-content">
                      第 {i + 1} 题 · {String(a.value ?? a.answer)} {a.rationale || a.explanation}
                    </p>
                  ))}
                </Panel>
              )}
            </>
          ) : (
            <AsyncContent state={submissions}>
              {(s) => (
                <TeacherSubmissions key={id} binding={d} rows={items(s)}
                  learnerHref={(uid) => pathFor(role, '/courses/' + d.course_id + '/learners/' + uid)}
                  submissionHref={(sid) => pathFor(role, '/submissions/' + sid)} />
              )}
            </AsyncContent>
          )}
        </Page>
        )
      }}
    </AsyncContent>
  )
}
function useCountdown(expiresAt?: string) {
  const [now, setNow] = useState(Date.now)
  const deadline = Date.parse(expiresAt || '')
  const remaining = Math.max(0, Math.ceil((deadline - now) / 1000))
  const running = remaining > 0
  useEffect(() => {
    if (!expiresAt) return
    setNow(Date.now())
    if (!running) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [expiresAt, running])
  return {
    expired: remaining === 0,
    label: running ? `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, '0')}` : '',
    isLate: () => Date.now() >= deadline,
  }
}

function Attempt({ id, notify, focusPosition }: { id: string; notify: (s: string) => void; focusPosition?: number }) {
  const router = useRouter(),
    state = useRemote('/attempts/' + id),
    [answers, setAnswers] = useState<D[]>([]),
    [dirty, setDirty] = useState(false),
    [busy, setBusy] = useState(''),
    [error, setError] = useState(''),
    [confirm, setConfirm] = useState(false)
  const clock = useCountdown(state.data?.expires_at)
  useEffect(() => {
    if (state.data) {
      setAnswers(state.data.draft?.answers || [])
      setDirty(false)
    }
  }, [state.data])
  useEffect(() => {
    if (!dirty) return
    const f = (e: BeforeUnloadEvent) => {
      e.preventDefault()
    }
    window.addEventListener('beforeunload', f)
    return () => window.removeEventListener('beforeunload', f)
  }, [dirty])
  async function save() {
    if (clock.isLate()) return
    const d = state.data!
    setBusy('save')
    setError('')
    try {
      const a = await api(`/attempts/${id}/draft`, {
        method: 'PUT',
        etag: d.etag,
        body: { expected_version: d.draft_revision, draft: { answers } },
      })
      const updated = a.id ? a : await api('/attempts/' + id)
      state.setData(updated)
      setDirty(false)
      notify('草稿已保存')
      return updated
    } catch (e) {
      setError((e as Error).message)
      return null
    } finally {
      setBusy('')
    }
  }
  async function submit() {
    if (clock.isLate()) return
    setBusy('submit')
    setError('')
    try {
      const d = state.data!
      const receipt = await api(`/attempts/${id}/submissions`, {
        method: 'POST',
        etag: d.etag,
        body: { expected_version: d.draft_revision, answer_hash: d.draft_hash },
      })
      notify('提交成功，回执已保存')
      router.replace(
        pathFor(
          'student',
          `/submissions/${receipt.submission_id || receipt.receipt?.submission_id}`
        )
      )
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  return (
    <AsyncContent state={state}>
      {(d) => (
        <Page
          title={d.personal_practice ? '个人补练 · 1 题' : `作答工作区 · 第 ${d.attempt_no} 次尝试`}
          subtitle={d.personal_practice ? '本题单独记录成绩。班级作业请从课程作业页另行提交。' : '先保存草稿，再提交你的正式作答。'}
          actions={
            <Link
              className={buttonClass('secondary')}
              href={pathFor('student', `/bindings/${d.binding_id}`)}
            >
              返回作业
            </Link>
          }
        >
          <div className="edu-inline sticky top-2 z-10 bg-lh-surface p-3 rounded-lh-control">
            <Tag value={d.status} />
            {d.status === 'draft' && clock.label && (
              <strong role="timer" className="tabular-nums">剩余 {clock.label}</strong>
            )}
            {clock.expired && d.status === 'draft' && <strong role="alert">已到作答截止时间，无法继续保存或提交。</strong>}
            {d.question_content?.assessment && (
              <span className="edu-small" aria-live="polite">
                已答 {answers.filter((a) => String(a.value ?? '').trim()).length} / {d.question_content.questions.length} 题
              </span>
            )}
            <StatusPill status={dirty ? 'warning' : 'neutral'}>
              {dirty ? '有未保存内容' : '已保存'}
            </StatusPill>
          </div>
          {error && <Notice error>{error}</Notice>}
          <Questions
            content={d.question_content}
            focusPosition={focusPosition}
            answers={answers}
            readOnly={clock.expired || d.status !== 'draft'}
            onChange={(item_id, value) => {
              if (clock.isLate() || busy) return
              setAnswers((a) => [
                ...a.filter((x) => x.item_id !== item_id),
                { item_id, value },
              ])
              setDirty(true)
              setConfirm(false)
            }}
          />
          {!clock.expired && d.status === 'draft' && (
            <Panel padded className="edu-stack">
              <div className="edu-inline">
                <Button
                  loading={busy === 'save'}
                  disabled={!!busy}
                  onClick={save}
                >
                  保存草稿
                </Button>
                <Button
                  variant="primary"
                  disabled={dirty || !!busy || !answers.length}
                  onClick={() => setConfirm(true)}
                >
                  确认提交
                </Button>
                <span className="edu-small edu-muted">
                  {dirty
                    ? '请先保存最新作答。'
                    : '正式提交后，本次作答将不可修改。'}
                </span>
              </div>
              {confirm && (
                <div className="edu-stack">
                  <Notice>
                    确认将当前已保存的作答正式提交？提交后可以查看结果，也可以按作业规则开启新的尝试。
                  </Notice>
                  <div className="edu-inline">
                    <Button
                      variant="primary"
                      loading={busy === 'submit'}
                      onClick={submit}
                    >
                      正式提交作答
                    </Button>
                    <Button disabled={!!busy} onClick={() => setConfirm(false)}>
                      继续检查
                    </Button>
                  </div>
                </div>
              )}
            </Panel>
          )}
        </Page>
      )}
    </AsyncContent>
  )
}
function Submission({
  role,
  id,
  notify,
}: {
  role: string
  id: string
  notify: (s: string) => void
}) {
  const state = useRemote('/submissions/' + id),
    [notes, setNotes] = useState<Record<string, Record<string, string>>>({}),
    [itemScores, setItemScores] = useState<Record<string, string>>({}),
    [feedback, setFeedback] = useState(''),
    [reason, setReason] = useState(''),
    [reviewText, setReviewText] = useState(''),
    [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  async function grade(d: D) {
    setBusy('grade')
    setError('')
    try {
      const maximum =
          d.question_content?.questions?.reduce(
            (s: number, q: D) => s + q.maximum_score,
            0
          ) ||
          d.effective_grade?.maximum_score ||
          100,
        ev = await api(`/submissions/${id}/evaluations`, {
          method: 'POST',
          etag: d.etag,
          body: {
            source: 'teacher',
            score: (d.question_content?.questions || []).reduce(
              (sum: number, question: D) =>
                sum + Number(itemScores[question.item_id] || 0),
              0
            ),
            maximum_score: maximum,
            item_scores: (d.question_content?.questions || []).map(
              (question: D) => ({
                item_id: question.item_id,
                score: Number(itemScores[question.item_id] || 0),
                ...notes[question.item_id],
                feedback: notes[question.item_id]?.feedback || feedback,
              })
            ),
            feedback,
            reason,
            based_on_ai_evaluation_id: null,
          },
        }),
        fresh = await api('/submissions/' + id)
      const openReview = fresh.reviews?.find(
        (review: D) => review.status === 'open'
      )
      if (openReview) {
        await api(`/reviews/${openReview.id}/resolution`, {
          method: 'POST',
          etag: openReview.etag,
          body: {
            decision: 'revise',
            reason,
            evaluation_id: ev.id,
            expected_grade_revision: fresh.effective_grade.revision,
          },
        })
        notify('成绩已修订，复核已完成')
      } else {
        await api(`/submissions/${id}/grade-revisions`, {
          method: 'POST',
          etag: fresh.etag,
          body: {
            evaluation_id: ev.id,
            expected_version: fresh.effective_grade?.revision || 0,
            supersedes_id: fresh.effective_grade?.id || null,
            reason,
          },
        })
        notify('教师评分已生效，原记录保留')
      }
      state.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  async function review(d: D) {
    setBusy('review')
    setError('')
    try {
      await api(`/submissions/${id}/reviews`, {
        method: 'POST',
        etag: d.etag,
        body: {
          grade_revision_id: d.effective_grade.id,
          request_text: reviewText,
        },
      })
      setReviewText('')
      notify('复核申请已提交')
      state.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  async function resolve(d: D, r: D) {
    setBusy(r.id)
    try {
      await api(`/reviews/${r.id}/resolution`, {
        method: 'POST',
        etag: r.etag,
        body: {
          decision: 'retain',
          reason: reason || '核对评分与题目要求后，维持本次结果。',
          evaluation_id: null,
          expected_grade_revision: d.effective_grade.revision,
        },
      })
      notify('复核已处理')
      state.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  return (
    <AsyncContent state={state}>
      {(d) => (
        <Page
          title={d.personal_practice ? '个人补练 · 作答与反馈' : role === 'teacher' ? '作答批阅与反馈' : '作答结果与反馈'}
          subtitle={`提交于 ${date(d.receipt.accepted_at)} · 回执已保存`}
          actions={
            <Link
              className={buttonClass('secondary')}
              href={pathFor(role, `/bindings/${d.binding_id}`)}
            >
              返回作业
            </Link>
          }
        >
          {error && <Notice error>{error}</Notice>}
          <div className="edu-split">
            <div className="edu-stack">
              <Panel padded>
                <div className="edu-inline justify-between">
                  <div>
                    <p className="edu-small edu-muted">当前生效成绩</p>
                    <div className="edu-result-number my-3">
                      {d.effective_grade ? d.effective_grade.score : '待批阅'}
                      {d.effective_grade && (
                        <span className="text-xl edu-muted ms-2">
                          / {d.effective_grade.maximum_score}
                        </span>
                      )}
                    </div>
                  </div>
                  <Tag value={d.pipeline.evaluation} />
                </div>
                {d.effective_grade && (
                  <p className="edu-muted">
                    {label(d.effective_grade.judgment_source)} · 第{' '}
                    {d.effective_grade.revision} 次生效结果
                  </p>
                )}
                {d.effective_grade?.feedback?.text && (
                  <p className="edu-content mt-4">
                    {d.effective_grade.feedback.text}
                  </p>
                )}
              </Panel>
              {role === 'teacher' && d.teacher_evidence && (
                <Panel padded className="edu-stack">
                  <h3>第 {d.teacher_evidence.attempt_no} 次作答 · {date(d.teacher_evidence.submitted_at)} 提交</h3>
                  {d.teacher_evidence.items.map((item: D, i: number) => (
                    <p key={item.item_id} className="edu-small">
                      第 {i + 1} 题 · {item.selected == null ? '未作答' : item.correct === undefined ? '主观题' : item.correct ? '正确' : '错误'}
                      {item.wrong_option && ` · 误选 ${item.wrong_option}`}
                    </p>
                  ))}
                  {d.candidate_evaluations?.filter((ev: D) => ev.source === 'teacher').map((ev: D) => (
                    <details key={ev.id}>
                      <summary className="cursor-pointer">{date(ev.created_at)} · 教师逐题记录</summary>
                      {ev.item_scores?.map((row: D, i: number) => (
                        <p key={row.item_id} className="edu-content">
                          第 {i + 1} 题 · {row.score} 分 · {row.feedback}
                          {row.misconception && ` · 概念误区 ${row.misconception}`}
                          {row.missing_points && ` · 遗漏要点 ${row.missing_points}`}
                          {row.logic_issue && ` · 逻辑问题 ${row.logic_issue}`}
                          {row.boundary_issue && ` · 边界问题 ${row.boundary_issue}`}
                        </p>
                      ))}
                    </details>
                  ))}
                  <details>
                    <summary className="cursor-pointer">草稿保存记录（{d.teacher_evidence.edits.length}）</summary>
                    {d.teacher_evidence.edits.map((edit: D) => (
                      <p key={edit.revision}>第 {edit.revision} 版 · {date(edit.at)} · 变更题目 {Array.isArray(edit.changed_items) ? edit.changed_items.join('、') : edit.changed_items}</p>
                    ))}
                  </details>
                </Panel>
              )}
              <Questions
                content={d.question_content || { questions: [] }}
                answers={d.answer_snapshot.answers}
                readOnly
              />
              {role === 'student' && d.personal_practice && (
                <Panel padded className="edu-stack">
                  <h2>{d.effective_grade ? '补练已评分' : '补练已提交，等待老师批阅'}</h2>
                  <p>本次补练单独计分，不代替原班级作业。</p>
                  <div><Link className={buttonClass('secondary', 'sm')} href={pathFor('student', `/courses/${d.course_id}/state`)}>
                    {d.effective_grade ? '查看补练后的变化' : '查看学习建议'}
                  </Link></div>
                </Panel>
              )}
              {role === 'student' && d.effective_grade && (
                <Panel padded>
                  <form
                    className="edu-form"
                    onSubmit={(e) => {
                      e.preventDefault()
                      review(d)
                    }}
                  >
                    <h2>对结果有疑问？</h2>
                    <Field label="复核说明">
                      <textarea
                        className={TEXTAREA}
                        value={reviewText}
                        onChange={(e) => setReviewText(e.target.value)}
                        required
                        maxLength={4000}
                        placeholder="说明你希望教师重新查看的题目和原因"
                      />
                    </Field>
                    <div>
                      <Button
                        type="submit"
                        loading={busy === 'review'}
                        disabled={d.reviews.some((r: D) => r.status === 'open')}
                      >
                        申请复核
                      </Button>
                    </div>
                  </form>
                </Panel>
              )}
              {d.reviews.length > 0 && (
                <Panel padded>
                  <h2 className="mb-4">复核记录</h2>
                  {d.reviews.map((r: D) => (
                    <div key={r.id} className="edu-list-row">
                      <div>
                        <Tag value={r.status} />
                        <p className="!text-base">{r.request_text}</p>
                        {r.resolution && <p>处理说明：{r.resolution}</p>}
                      </div>
                      {role === 'teacher' && r.status === 'open' && (
                        <Button
                          loading={busy === r.id}
                          onClick={() => resolve(d, r)}
                        >
                          核对后维持结果
                        </Button>
                      )}
                    </div>
                  ))}
                </Panel>
              )}
            </div>
            <div className="edu-stack">
              {role === 'teacher' && (
                <Panel padded>
                  <form
                    className="edu-form"
                    onSubmit={(e) => {
                      e.preventDefault()
                      grade(d)
                    }}
                  >
                    <h2>教师评分</h2>
                    {(d.question_content?.questions || []).map(
                      (question: D, index: number) => (
                        <fieldset className="edu-stack min-w-0" key={question.item_id}>
                        <Field
                          label={`第 ${index + 1} 题得分（满分 ${question.maximum_score}）`}
                        >
                          <input
                            type="number"
                            className={INPUT}
                            value={itemScores[question.item_id] ?? ''}
                            onChange={(e) =>
                              setItemScores((current) => ({
                                ...current,
                                [question.item_id]: e.target.value,
                              }))
                            }
                            min={0}
                            max={question.maximum_score}
                            step="0.5"
                            required
                          />
                        </Field>
                        {question.rubric && <p className="edu-small">{question.rubric}</p>}
                        {d.teacher_evidence?.items?.map((item: D) => item.item_id === question.item_id && item.wrong_option
                          ? <p key={item.item_id}>误选项 · {item.wrong_option}</p> : null)}
                        {[
                          ['feedback', '单题反馈'],
                          ...(question.type === 'boolean' ? [['misconception', '概念误区']]
                            : question.type === 'short_answer' ? [['missing_points', '遗漏要点']]
                            : question.type === 'code_text' ? [['logic_issue', '逻辑问题'], ['boundary_issue', '边界问题']] : []),
                        ].map(([field, caption]) => (
                          <Field key={field} label={caption + '（选填）'}>
                            <input className={INPUT} maxLength={2000} value={notes[question.item_id]?.[field] || ''}
                              onChange={(e) => setNotes({ ...notes, [question.item_id]: {
                                ...notes[question.item_id], [field]: e.target.value,
                              } })} />
                          </Field>
                        ))}
                        </fieldset>
                      )
                    )}
                    <p className="edu-small">
                      合计：
                      {(d.question_content?.questions || []).reduce(
                        (sum: number, question: D) =>
                          sum + Number(itemScores[question.item_id] || 0),
                        0
                      )}{' '}
                      分
                    </p>
                    <Field label="给学生的反馈">
                      <textarea
                        className={TEXTAREA}
                        value={feedback}
                        onChange={(e) => setFeedback(e.target.value)}
                        required
                      />
                    </Field>
                    <Field label="评分或改分理由">
                      <textarea
                        className={TEXTAREA}
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        required
                      />
                    </Field>
                    <Button
                      type="submit"
                      variant="primary"
                      loading={busy === 'grade'}
                    >
                      {d.reviews.some((r: D) => r.status === 'open')
                        ? '修订成绩并完成复核'
                        : '确认评分并生效'}
                    </Button>
                    <p className="edu-small edu-muted">
                      这将新增一条教师评分，保留此前的评分历史。
                    </p>
                  </form>
                </Panel>
              )}
              <Panel padded className="edu-stack">
                <h3>后续学习状态</h3>
                <div className="edu-inline">
                  <span>课程统计</span>
                  <Tag value={d.pipeline.profile} />
                </div>
                <Notice>
                  成绩生效后会更新学习状态。已启用自动推荐的课程，可在学习建议中查看后台生成的结果。
                </Notice>
                <Link
                  className={buttonClass('secondary')}
                  href={pathFor(
                    role,
                    `/courses/${d.course_id}/${role === 'teacher' ? 'learners' : 'state'}`
                  )}
                >
                  查看学习状态
                </Link>
              </Panel>
              <Panel padded>
                <h3 className="mb-4">评分历史</h3>
                <div className="edu-timeline">
                  {d.grade_history.map((g: D) => (
                    <div key={g.id}>
                      <strong className="edu-small">
                        第 {g.revision} 版 · {g.score} / {g.maximum_score}
                      </strong>
                      <p>
                        {label(g.judgment_source)} · {date(g.effective_at)}
                      </p>
                      <p>{g.reason}</p>
                    </div>
                  ))}
                </div>
              </Panel>
            </div>
          </div>
        </Page>
      )}
    </AsyncContent>
  )
}

const progressMessages: Record<string, string> = {
  queued: '已收到请求，请稍候。',
  running: '正在为你选择练习。',
  handoff_pending: '练习已选好，正在更新学习建议。',
  cancelled: '本次推荐已取消。',
  succeeded: '已更新，请查看下方的学习建议。',
}

// 展示学生本人当前研究任务，并只开放服务端明确允许的取消或恢复操作。
function ResearchRunStatus({
  status,
  busy,
  onCommand,
  onRefresh,
}: {
  status: D
  busy: string
  onCommand: (command: 'cancel' | 'recover') => void
  onRefresh: () => void
}) {
  return (
    <Panel padded className="edu-stack">
      <div className="edu-inline justify-between">
        <h2>练习推荐进度</h2>
        {status.state === 'handoff_pending' ? (
          <StatusPill status="neutral">正在更新</StatusPill>
        ) : (
          <Tag value={status.state} />
        )}
      </div>
      <p>{progressMessages[status.state] || '本次推荐暂时没有完成，可以先做课程作业。'}</p>
      <div className="edu-inline">
        {status.can_cancel && (
          <Button disabled={!!busy} loading={busy === 'cancel'} onClick={() => onCommand('cancel')}>
            取消本次推荐
          </Button>
        )}
        {status.can_recover && (
          <Button variant="primary" disabled={!!busy} loading={busy === 'recover'}
            onClick={() => onCommand('recover')}>
            恢复已有推荐
          </Button>
        )}
        <Button disabled={!!busy} onClick={onRefresh} icon={<ArrowClockwise />}>刷新状态</Button>
      </div>
      {status.state === 'running' && (
        <p className="edu-small edu-muted">页面会自动刷新；离开本页不会中断后台任务。</p>
      )}
    </Panel>
  )
}

const practiceLabels = new Map([
  ['graded-item-practice-v1', '按最新评分选出的练习'],
  ['profile-observation-practice-v1', '根据最近作答匹配的同知识点练习'],
])

const typeNames: Record<string, string> = {
  boolean: '判断题', single_choice: '单选题', short_answer: '简答题', code_text: '编程题',
}
const levelNames: Record<string, string> = {
  foundation: '基础', standard: '标准', challenge: '挑战',
  basic: '基础', medium: '中等', hard: '困难', unspecified: '未标注',
}

const errorLabels: Record<string, string> = {
  boundary_condition: '边界条件', boundary_omission: '边界条件遗漏', branch_logic_error: '分支逻辑错误',
  concept_misconception: '基础概念偏差', incomplete_key_point: '答题要点缺失', misread_prompt: '审题错误',
  output_format_error: '输出格式错误', syntax_error: '语法错误', insufficient_evidence: '证据不足',
}

function PracticeDetail({ item, points }: { item: D; points: D[] }) {
  const p = item.practice
  const concept = points.find((point) => point.code === p.concept_id)?.label || p.concept_id
  return (
    <div className="min-w-0 break-words">
      <div className="edu-inline">
        <h3>{p.rank}. {item.title} · 第 {p.position} 题</h3>
        {p.primary && <StatusPill status="neutral">重点练习</StatusPill>}
      </div>
      <p className="edu-small edu-muted">{[concept, typeNames[p.type], levelNames[p.difficulty]].filter(Boolean).join(' · ')}</p>
      <p className="my-2">{p.learning_goal}</p>
      <details>
        <summary className="cursor-pointer">为什么推荐这道题</summary>
        <p className="mt-2">{p.reason}</p>
      </details>
    </div>
  )
}

// 展示正式 B 推荐与同知识点练习，区分失效和部分可用状态。
function ResearchSuggestion({
  decision,
  teacher,
  knowledgePoints,
  onRefresh,
}: {
  decision: D
  teacher: boolean
  knowledgePoints: D[]
  onRefresh: () => void
}) {
  if (decision.state === 'stale')
    return (
      <Notice>
        <div className="edu-stack">
          <strong>这组练习暂不可用</strong>
          <span>{teacher && decision.reason ? decision.reason : '请刷新建议，查看现在可以做的练习。'}</span>
          <div>
            <Button onClick={onRefresh}>读取最新建议</Button>
          </div>
        </div>
      </Notice>
    )
  const prefix = `/courses/${decision.course_id}/students/${decision.student_id}/recommendations/${decision.id}/exercises/`
  return (
    <div className="edu-stack">
      <p className="edu-small edu-muted">
        {practiceLabels.get(decision.method_version) ||
          '个性化推荐'}
        {decision.strategy === 'research_B' && (teacher || decision.provenance === 'simulated') && (
          <> · {label(decision.provenance)}</>
        )}
      </p>
      {!['insufficient_evidence', 'no_content'].includes(decision.state) && <p>{decision.reason}</p>}
      {decision.concept_ids?.length > 0 && <p>目标知识点：{decision.concept_ids.map((code: string) =>
        knowledgePoints.find((point) => point.code === code)?.label || (teacher ? code : '课程知识点')).join('、')}</p>}
      {decision.state === 'insufficient_evidence' && <Notice>目前还无法判断适合练习哪些内容，请先完成课程作业。</Notice>}
      {decision.state === 'no_content' && <Notice>已选定知识目标，暂时没有可访问的练习。</Notice>}
      {decision.availability?.status === 'partial' && (
        <Notice>
          原推荐中的 {decision.availability.unavailable_count} 项练习已完成或暂不可用，
          当前仅显示仍然有效的练习。
        </Notice>
      )}
      {decision.state === 'ready' && (decision.items || []).filter((item: D) =>
        item.open_api_path === prefix + item.binding_id + (item.practice ? `?rank=${item.practice.rank}` : '')
      ).map((item: D) => (
        <div key={`${item.binding_id}-${item.practice?.rank ?? 0}`} className="edu-list-row">
          {item.practice
            ? <PracticeDetail item={item} points={knowledgePoints} />
            : <span>{item.title}</span>}
          {teacher ? (
            <Link className={buttonClass('secondary', 'sm')} href={pathFor('teacher', `/bindings/${item.binding_id}`)}>
              查看作业
            </Link>
          ) : (
            <Link className={buttonClass('secondary', 'sm')} href={pathFor('student',
              `/recommended/${decision.course_id}/${decision.student_id}/${decision.id}/${item.binding_id}` +
              (item.practice ? `/${item.practice.rank}` : ''))}>
              打开推荐练习
            </Link>
          )}
        </div>
      ))}
    </div>
  )
}

function PracticeOutcome({ outcomes, teacher, pointLabel, onEvidence }: {
  outcomes: D[]
  teacher: boolean
  pointLabel: (id: string) => string
  onEvidence: (id: string) => void
}) {
  const labels: Record<string, string> = {
    improved: '本次有改善',
    recurring: '同类问题仍在',
    inconclusive: '还需验证',
    not_comparable: '暂不可比',
    no_baseline: '首次观察',
  }
  return (
    <Panel padded>
      <h2>补练后有什么变化</h2>
      <p className="edu-small edu-muted mt-2">按练习重点查看最近一次已评分的补练。改分后按最新评分更新。</p>
      {outcomes.map((row) => (
        <section key={row.knowledge_point_id + '/' + row.label}
          className="edu-stack border-b border-lh-border py-lh-stack last:border-0">
          <div className="edu-inline justify-between">
            <h3>{pointLabel(row.knowledge_point_id)} · {row.label}</h3>
            <StatusPill status="neutral">{labels[row.status]}</StatusPill>
          </div>
          <p>{row.summary}</p>
          {teacher && (row.before || row.after) && (
            <div className="edu-inline">
              {(['before', 'after'] as const).map((key) => {
                const mark = row[key]
                if (!mark) return null
                const name = key === 'before' ? '原题' : '补练'
                return (
                  <Button key={key} variant="secondary" size="sm"
                    onClick={() => onEvidence(mark.evidence_id)}>
                    查看{name} {mark.item_id} · {mark.score}/{mark.maximum_score} 分
                  </Button>
                )
              })}
            </div>
          )}
          <p className="edu-small"><strong>下一步 </strong>{row.suggestion}</p>
        </section>
      ))}
    </Panel>
  )
}

function TeacherProgress({
  points,
  onEvidence,
}: {
  points: D[]
  onEvidence: (_id: string) => void
}) {
  return (
    <Panel padded>
      <h2>最近两次班级作业</h2>
      <p className="edu-small edu-muted mt-2">
        按知识点比较班级作业中的相关题目，只取每次作答的最新评分。个人补练单独分析。
      </p>
      {points.map((point) => (
        <section className="edu-stack border-b border-lh-border py-lh-stack last:border-0" key={point.knowledge_point_id}>
          <div className="edu-inline justify-between">
            <h3>{point.label}</h3>
            <StatusPill status="neutral">
              {point.status === 'comparable'
                ? '可比较'
                : point.status === 'insufficient' ? '仅一次作答' : '暂不比较'}
            </StatusPill>
          </div>
          <p>{point.summary}</p>
          <ol className="grid gap-lh-grid md:grid-cols-2">
            {point.rounds.map((round: D, index: number) => (
              <li className="min-w-0 break-words" key={round.submission_id}>
                <h4>
                  {index === point.rounds.length - 1 ? '本次' : '上次'} · {round.title}
                </h4>
                <p className="edu-small edu-muted">
                  {date(round.submitted_at)} 提交 · 作业总分 {round.score} / {round.maximum_score}
                </p>
                {round.feedback && <p className="whitespace-pre-wrap my-2">教师反馈 {round.feedback}</p>}
                <Button className="mt-2" onClick={() => onEvidence(round.evidence_id)}>
                  查看原题和作答
                </Button>
              </li>
            ))}
          </ol>
          <p><strong>教学建议 </strong>{point.suggestion}</p>
        </section>
      ))}
    </Panel>
  )
}

function BankGap({ gap, course, studentId, reload }: {
  gap: D; course: D; studentId: number; reload: () => void
}) {
  const [selected, setSelected] = useState<D | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const label = (code: string) => {
    const id = gap.details?.find((detail: D) => detail.concept_id === code)?.knowledge_point_id
    return course.knowledge_points?.find((p: D) => p.code === code && (!id || p.id === id))?.label || code
  }
  async function rematch() {
    setBusy(true)
    setMessage('')
    try {
      const result = await api(
        `/courses/${course.course.id}/students/${studentId}/recommendations/${gap.recommendation_id}/rematch`,
        { method: 'POST' }
      )
      if (result.updated) reload()
      else setMessage('仍未找到新练习。请核对知识点、题型、难度和布置对象，已完成的相同题目不会再次推荐。')
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="edu-stack">
      <h3>需要补充的练习</h3>
      <Notice>「{gap.concept_ids.map(label).join('、')}」暂无符合要求的可用练习。若已有合适题目，请先核对审核、发布班级与作业时间，再重新匹配。</Notice>
      {gap.details?.map((detail: D) => (
        <div key={detail.concept_id} className="edu-stack">
          <strong>{[label(detail.concept_id), detail.strategy === 'extension' ? '跨知识点进阶' : levelNames[detail.difficulty],
            detail.question_types.map((kind: string) => typeNames[kind]).join('或')].filter(Boolean).join(' · ')}</strong>
          <p>{detail.requirement}</p>
          <div><Button onClick={() => setSelected(selected === detail ? null : detail)}>
            {selected === detail ? '收起备课' : '预填出题要求'}
          </Button></div>
        </div>
      ))}
      {selected && <Generator key={selected.concept_id} course={course} gap={selected} notify={setMessage} />}
      {gap.recommendation_id ? (
        <div className="edu-stack">
          <p>审核通过、发布并布置给学生后，回到这里重新匹配。只查找题库，不会再次调用模型。</p>
          <div><Button loading={busy} onClick={rematch}>重新匹配练习</Button></div>
        </div>
      ) : <Notice>历史推荐未保存练习需求，补题后需重新生成推荐。</Notice>}
      {message && <Notice>{message}</Notice>}
    </div>
  )
}

function LearningState({
  course,
  studentId,
  role,
}: {
  course: D
  studentId: number
  role: string
}) {
  const state = useRemote(
      `/courses/${course.course.id}/students/${studentId}/learning-state`
    ),
    rec = useRemote(
      `/courses/${course.course.id}/students/${studentId}/recommendations`
    ),
    research = useRemote(role === 'student'
      ? `/courses/${course.course.id}/students/${studentId}/recommendations/research-status`
      : null),
    [evidence, setEvidence] = useState<D | null>(null),
    [error, setError] = useState(''),
    [support, setSupport] = useState(''),
    [busy, setBusy] = useState(false),
    [researchBusy, setResearchBusy] = useState(''),
    [saved, setSaved] = useState(false),
    [emotionState, setEmotionState] = useState('calm'),
    [learningGoal, setLearningGoal] = useState('master_concept'),
    [perceivedDiff, setPerceivedDiff] = useState('moderate'),
    [selfNote, setSelfNote] = useState(''),
    [selfBusy, setSelfBusy] = useState(false),
    [selfSaved, setSelfSaved] = useState(false)
  const teacher = role === 'teacher'
  const evidencePanel = useId()
  const visibleEvidence: D[] = teacher
    ? (state.data?.evidence || []).filter((e: D) => e.content_access === 'allowed')
    : []
  const allowed = new Set(visibleEvidence.map((e) => e.id))
  const observations = new Map<string, D[]>()
  for (const observation of state.data?.observations || []) {
    const id = observation.evidence_id
    if (!allowed.has(id)) continue
    if (!observations.has(id)) observations.set(id, [])
    observations.get(id)?.push(observation)
  }
  const trace = teacher ? state.data?.recommendation_trace : null
  const showTrace = trace && trace.profile_version === state.data?.version &&
    trace.evidence_ids?.length > 0 && trace.evidence_ids.every((id: string) => allowed.has(id))
  const kpCatalog: D[] = state.data?.knowledge_point_catalog || course.knowledge_points || []
  const pointLabel = (code: string) =>
    kpCatalog.find((point: D) => point.code === code || point.id === code)?.label ||
    course.knowledge_points?.find((point: D) => point.code === code || point.id === code)?.label ||
    code
  const progress = teacher
    ? (state.data?.learning_progress || []).filter((point: D) =>
        point.rounds?.length && point.rounds.every((round: D) => allowed.has(round.evidence_id))
      )
    : []
  const issues = teacher
    ? (state.data?.exposed_issues || []).filter((issue: D) => allowed.has(issue.evidence_id))
    : []

  useEffect(() => {
    if (evidence) document.getElementById(evidencePanel)?.focus()
  }, [evidence, evidencePanel])

  // 任务仍在活动或等待交回时定时刷新，终态到达后自动停止轮询。
  useEffect(() => {
    if (research.loading || !['queued', 'running', 'handoff_pending'].includes(research.data?.state))
      return
    const timer = window.setTimeout(research.reload, 3000)
    return () => window.clearTimeout(timer)
  }, [research.data?.state, research.data?.updated_at, research.loading, research.reload])

  // 研究任务成功后同步刷新画像与建议，避免状态已完成但仍显示旧推荐。
  useEffect(() => {
    if (research.data?.state === 'succeeded') {
      state.reload()
      rec.reload()
    }
  }, [research.data?.state, research.data?.task_id, state.reload, rec.reload])

  // 使用状态投影中的执行代次和ETag提交取消或恢复，完成后重新读取服务端事实。
  async function commandResearch(command: 'cancel' | 'recover') {
    const current = research.data
    if (!current?.task_id) return
    setResearchBusy(command)
    setError('')
    try {
      await api(`/tasks/${current.task_id}/commands`, {
        method: 'POST',
        etag: current.etag,
        body: {
          command,
          expected_execution_epoch: current.execution_epoch,
          reason: command === 'cancel' ? '学生从学习状态页取消本次研究推荐' : '学生交回已封存的推荐结果',
        },
      })
      research.reload()
      state.reload()
      rec.reload()
    } catch (e) {
      setError((e as Error).message)
      research.reload()
    } finally {
      setResearchBusy('')
    }
  }
  async function seeEvidence(id: string) {
    if (!teacher || !allowed.has(id)) return
    setEvidence(null)
    setError('')
    try {
      setEvidence(await api('/evidence/' + id + '/content'))
    } catch (e) {
      setError((e as Error).message)
    }
  }
  async function intervene(d: D) {
    setBusy(true)
    try {
      await api(
        `/courses/${course.course.id}/students/${studentId}/interventions`,
        {
          method: 'POST',
          etag: d.etag,
          body: {
            profile_version_id: d.profile_version_id,
            recommendation_version_id: rec.data?.id || null,
            target_binding_id: null,
            action: 'record_support',
            reason: support,
            details: { support_note: support },
          },
        }
      )
      setSaved(true)
      setSupport('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  // 学生主动提交情绪与学习动机反馈（写入 observation 证据，不从成绩推断）。
  async function submitSelfReport() {
    setSelfBusy(true)
    setError('')
    setSelfSaved(false)
    try {
      await api(`/courses/${course.course.id}/self-reports`, {
        method: 'POST',
        body: {
          emotion_state: emotionState,
          learning_goal: learningGoal,
          self_perceived_difficulty: perceivedDiff,
          note_text: selfNote.trim() || undefined,
        },
      })
      setSelfNote('')
      setSelfSaved(true)
      refreshLearningData()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSelfBusy(false)
    }
  }
  // 同时刷新画像与推荐，避免用新画像继续展示旧推荐。
  function refreshLearningData() {
    setEvidence(null)
    state.reload()
    rec.reload()
    if (role === 'student') research.reload()
  }
  return (
    <AsyncContent state={state}>
      {(d) => (
        <div className="edu-stack">
          <Notice>
            {d.profiling_mode === 'fixture'
              ? '离线演示使用预设示例展示学习画像，结果仅供演示。'
              : d.profiling_mode === 'model'
                ? '以下分析来自模型对作答的观察，单次表现不能代表长期掌握情况。'
                : '这里汇总已生效的作业成绩。暂时无法判断的知识点，后续可通过练习继续观察。'}
          </Notice>
          {error && <Notice error>{error}</Notice>}
          {teacher && d.student_id === studentId && d.course_id === course.course.id && (
            <TeacherFocus state={d} issues={issues} progress={progress} allowed={allowed}
              pointName={pointLabel} onEvidence={seeEvidence} />
          )}
          {!!d.practice_outcomes?.length && (
            <PracticeOutcome outcomes={d.practice_outcomes} teacher={teacher}
              pointLabel={pointLabel} onEvidence={seeEvidence} />
          )}
          {!!d.pending_submissions?.length && (
            <Panel padded>
              <div className="edu-inline justify-between mb-3">
                <h2>待批阅作答（不按零分计入）</h2>
                <StatusPill status="warning">待批阅 {d.pending_submissions.length} 份</StatusPill>
              </div>
              <p className="edu-small edu-muted mb-3">
                以下作答已提交，等待教师批阅。系统会在评分生效后更新学习情况。
              </p>
              {d.pending_submissions.map((sub: D) => (
                <div className="edu-list-row" key={sub.submission_id}>
                  <div>
                    <div className="edu-inline gap-2">
                      <h3>{sub.title || '课程作业'}</h3>
                      {sub.personal_practice && <StatusPill status="neutral">个人补练</StatusPill>}
                    </div>
                    <p className="edu-small edu-muted">提交时间：{date(sub.submitted_at)}</p>
                  </div>
                  {teacher ? (
                    <Link
                      className={buttonClass('primary', 'sm')}
                      href={pathFor(role, `/submissions/${sub.submission_id}`)}
                    >
                      去批阅
                    </Link>
                  ) : (
                    <StatusPill status="warning">待批阅</StatusPill>
                  )}
                </div>
              ))}
            </Panel>
          )}
          {role === 'student' && research.data?.state !== 'not_started' && (
            <AsyncContent state={research}>
              {(status) => <ResearchRunStatus status={status} busy={researchBusy}
                onCommand={commandResearch} onRefresh={research.reload} />}
            </AsyncContent>
          )}
          <Panel padded>
            <div className="edu-inline justify-between mb-4">
              <h2>知识点记录</h2>
              {teacher && d.version > 0 && (
                <span className="edu-small edu-muted">
                  {d.profiling_mode === 'model' || d.profiling_mode === 'fixture' ? '学习画像' : '课程记录'}
                  第 {d.version} 版{d.trigger_type === 'grade_corrected' && ' · 已按最新评分更新'}
                </span>
              )}
            </div>
            {Object.keys(d.states || {}).length ? (
              Object.entries(d.states).map(([key, value]: [string, any]) => {
                const kpMeta = kpCatalog.find(
                  (k: D) => k.id === key || k.code === key
                ) || course.knowledge_points?.find(
                  (k: D) => k.id === key || k.code === key
                )
                const kpSummary =
                  teacher && ((kpMeta && d.concept_summaries?.[kpMeta.code]) || d.concept_summaries?.[key])
                const ungraded = teacher && value.state === 'unknown' && value.evidence_ids?.length === 0
                return (
                  <div className="edu-list-row" key={key}>
                    <div>
                      <div className="edu-inline gap-2">
                        <h3>{kpMeta?.label || value.label || (teacher ? key : '课程知识点')}</h3>
                        {teacher && kpMeta?.aliases?.length > 0 && (
                          <StatusPill status="neutral">已合并别名：{kpMeta.aliases.join('、')}</StatusPill>
                        )}
                        {ungraded && (
                          <StatusPill status="neutral">暂无有效评分</StatusPill>
                        )}
                      </div>
                      {teacher && (
                        <p>{kpSummary?.evaluation || value.reason || value.summary || '还没有足够的作答记录。'}</p>
                      )}
                      {kpSummary?.counts && (
                        <p className="edu-small edu-muted">
                          观察记录 表现良好 {kpSummary.counts.Good || 0} · 需要巩固{' '}
                          {kpSummary.counts.Bad || 0} · 尚难判断{' '}
                          {kpSummary.counts.Unknown || 0}
                        </p>
                      )}
                    </div>
                    {teacher ? (
                      <Tag value={value.state || value.value || 'unknown'} />
                    ) : (
                      <StatusPill status="neutral">
                        {value.state === 'good' ? '已有良好表现' : value.state === 'bad' ? '建议巩固'
                          : value.state === 'conflict' ? '表现有波动' : '暂无法判断'}
                      </StatusPill>
                    )}
                  </div>
                )
              })
            ) : (
              <Blank
                title="还没有足够的学习记录"
                description="完成练习并形成生效评分后，在这里查看课程统计。"
              />
            )}
          </Panel>
          {teacher && d.profile_dimensions?.knowledge_mastery && (
            <Panel padded>
              <div className="edu-inline justify-between mb-4">
                <h2>动态学生画像（五维分析）</h2>
                <div className="edu-inline gap-2">
                  {d.profile_dimensions.knowledge_mastery?.mastery_tier && (
                    <StatusPill status="neutral">
                      {d.profile_dimensions.knowledge_mastery.mastery_tier === 'weak_foundation'
                        ? '基础薄弱'
                        : d.profile_dimensions.knowledge_mastery.mastery_tier === 'needs_consolidation'
                          ? '待巩固'
                          : d.profile_dimensions.knowledge_mastery.mastery_tier === 'stable_basic'
                            ? '基础稳定'
                            : '待继续观察'}
                    </StatusPill>
                  )}
                  {d.profile_dimensions.long_term_performance?.overall_trend && (
                    <StatusPill status="neutral">
                      {trendLabel(d.profile_dimensions.long_term_performance.overall_trend)}
                    </StatusPill>
                  )}
                </div>
              </div>
              <div className="edu-stack">
                <div className="edu-list-row">
                  <div>
                    <h3>1. 知识点掌握情况</h3>
                    <p>{d.profile_dimensions.knowledge_mastery.summary_text}</p>
                  </div>
                </div>
                <div className="edu-list-row">
                  <div>
                    <h3>2. 具体错误类型分析</h3>
                    <p>{d.profile_dimensions.error_patterns?.summary_text || '暂无错误模式记录。'}</p>
                    {d.profile_dimensions.error_patterns?.by_category && (
                      <p className="edu-small edu-muted">
                        知识理解错误 {d.profile_dimensions.error_patterns.by_category.knowledge_misunderstanding || 0} 次 ·
                        边界与审题待复核 {d.profile_dimensions.error_patterns.by_category.careless_mistake || 0} 次 ·
                        格式与语法错误 {d.profile_dimensions.error_patterns.by_category.format_or_syntax || 0} 次
                        {(d.profile_dimensions.error_patterns.by_category.insufficient_evidence || 0) > 0
                          ? ` · 错因待确认 ${d.profile_dimensions.error_patterns.by_category.insufficient_evidence} 次`
                          : ''}
                      </p>
                    )}
                  </div>
                </div>
                <div className="edu-list-row">
                  <div>
                    <h3>3. 学习行为特征</h3>
                    <p>{d.profile_dimensions.learning_behavior?.summary_text || '暂无学习行为统计。'}</p>
                  </div>
                </div>
                <div className="edu-list-row">
                  <div>
                    <h3>4. 近期表现</h3>
                    <p>{d.profile_dimensions.short_term_state?.summary_text || '暂无近期作答记录。'}</p>
                  </div>
                </div>
                <div className="edu-list-row">
                  <div>
                    <div className="edu-inline gap-2">
                      <h3>5. 历史变化与长期表现</h3>
                      {d.profile_dimensions.long_term_performance?.long_term_status === 'pending_observation' && (
                        <StatusPill status="neutral">长期掌握待观察</StatusPill>
                      )}
                    </div>
                    <p>{d.profile_dimensions.long_term_performance?.summary_text || '暂无多轮变化记录。'}</p>
                    {d.profile_dimensions.long_term_performance?.version_diff_summary && (
                      <p className="edu-small edu-muted">
                        版本对比：{d.profile_dimensions.long_term_performance.version_diff_summary}
                      </p>
                    )}
                  </div>
                </div>
                {d.profile_dimensions.affect_and_motivation && (
                  <div className="edu-list-row">
                    <div>
                      <h3>独立维度 · 情绪与学习动机（学生自愿填写）</h3>
                      <p>{d.profile_dimensions.affect_and_motivation.summary_text}</p>
                      <p className="edu-small edu-muted">
                        未填写保持未知，不从失分推断情绪，也不因学生自报直接改变知识掌握结论。
                      </p>
                      {d.profile_dimensions.affect_and_motivation.latest_self_report?.note_text && (
                        <p className="edu-small edu-muted">
                          学生备注：{d.profile_dimensions.affect_and_motivation.latest_self_report.note_text}
                        </p>
                      )}
                    </div>
                    <div className="edu-inline gap-2">
                      <StatusPill status="neutral">
                        {d.profile_dimensions.affect_and_motivation.status === 'observed' ? '已采集自报' : '暂未采集'}
                      </StatusPill>
                      {d.profile_dimensions.affect_and_motivation.latest_self_report?.evidence_id &&
                        allowed.has(d.profile_dimensions.affect_and_motivation.latest_self_report.evidence_id) && (
                          <Button
                            onClick={() =>
                              seeEvidence(d.profile_dimensions.affect_and_motivation.latest_self_report.evidence_id)
                            }
                          >
                            查看依据
                          </Button>
                        )}
                    </div>
                  </div>
                )}
              </div>
            </Panel>
          )}
          {role === 'student' && d.student_profile_overview && Object.keys(d.student_profile_overview).length > 0 && (
            <Panel padded>
              <h2 className="mb-3">我的动态学习概览</h2>
              <div className="edu-stack">
                {d.student_profile_overview.knowledge_mastery_summary && (
                  <p><strong>掌握情况：</strong>{d.student_profile_overview.knowledge_mastery_summary}</p>
                )}
                {d.student_profile_overview.error_patterns_summary && (
                  <p><strong>错因提醒：</strong>{d.student_profile_overview.error_patterns_summary}</p>
                )}
                {d.student_profile_overview.short_term_summary && (
                  <p><strong>近期表现：</strong>{d.student_profile_overview.short_term_summary}</p>
                )}
                {d.student_profile_overview.long_term_summary && (
                  <p><strong>历史变化：</strong>{d.student_profile_overview.long_term_summary}</p>
                )}
                {d.student_profile_overview.affect_and_motivation?.summary_text && (
                  <p className="edu-small edu-muted">
                    <strong>情绪与动机记录：</strong>{d.student_profile_overview.affect_and_motivation.summary_text}
                  </p>
                )}
              </div>
            </Panel>
          )}
          {progress.length > 0 && (
            <TeacherProgress points={progress} onEvidence={seeEvidence} />
          )}
          {issues.length > 0 && (
            <Panel padded>
              <h2 className="mb-4">历次作答中发现的问题</h2>
              <p className="edu-small edu-muted">这里保留以往的记录。请结合最近一次作答判断是否仍需补练。</p>
              {issues.map((iss: D, idx: number) => (
                <div
                  className="edu-list-row"
                  key={`${iss.evidence_id || idx}-${iss.item_id || ''}-${iss.concept_code || ''}`}
                >
                  <div>
                    <div className="edu-inline gap-2">
                      <h3>
                        {iss.problem_title || '课程练习'}
                        {iss.item_id ? ` · ${iss.item_id}` : ''} ·{' '}
                        {course.knowledge_points?.find(
                          (k: D) =>
                            k.id === iss.knowledge_point_id ||
                            k.code === iss.concept_code
                        )?.label ||
                          iss.concept_code ||
                          ''}
                      </h3>
                      {iss.question_type && (
                        <StatusPill status="neutral">
                          {iss.question_type === 'single_choice'
                            ? '单选题'
                            : iss.question_type === 'multiple_choice'
                              ? '多选题'
                              : iss.question_type === 'boolean'
                                ? '判断题'
                                : iss.question_type === 'fill_in_blank'
                                  ? '填空题'
                                  : iss.question_type === 'short_answer'
                                    ? '简答题'
                                    : iss.question_type === 'code_text'
                                      ? '代码题'
                                      : iss.question_type}
                        </StatusPill>
                      )}
                      {iss.error_category_label && iss.error_category !== 'none' && (
                        <StatusPill status="neutral">{iss.error_category_label}</StatusPill>
                      )}
                      {iss.error_subtype_label && iss.error_subtype && iss.error_subtype !== 'none' && (
                        <StatusPill status="neutral">{iss.error_subtype_label}</StatusPill>
                      )}
                    </div>
                    <p>{iss.issue_description}</p>
                    {iss.evidence_quote && (
                      <p className="edu-small edu-muted">依据摘录：{iss.evidence_quote}</p>
                    )}
                    {iss.item_grade && (
                      <p className="edu-small edu-muted">
                        本题得分 {iss.item_grade.score} / {iss.item_grade.max_score}
                        {iss.item_grade.feedback ? ` · 教师评语：${iss.item_grade.feedback}` : ''}
                      </p>
                    )}
                    {!iss.item_grade && iss.effective_grade && (
                      <p className="edu-small edu-muted">
                        作业总分 {iss.effective_grade.score} / {iss.effective_grade.max_score}
                      </p>
                    )}
                  </div>
                  <div className="edu-inline gap-2">
                    <Tag value={iss.status === 'Bad' ? 'bad' : 'unknown'} />
                    <Button onClick={() => seeEvidence(iss.evidence_id)}>查看依据</Button>
                  </div>
                </div>
              ))}
            </Panel>
          )}
          <Panel padded>
            <div className="edu-inline justify-between mb-4">
              <h2>下一步学习建议</h2>
              <Button onClick={refreshLearningData}>刷新建议</Button>
            </div>
            {rec.loading || state.loading ? (
              <Notice>正在读取学习建议…</Notice>
            ) : (
              <AsyncContent state={rec}>
                {(decision) => {
                  // Superseded decisions refer to their old profile and separately identify the new one.
                  const superseded = decision.strategy === 'research_B' && decision.state === 'stale' &&
                    decision.invalidation?.code === 'profile_superseded' &&
                    !!d.profile_version_id && decision.invalidation.current_profile_version_id === d.profile_version_id
                  if (
                    String(decision.course_id) !== String(course.course.id) ||
                    String(d.course_id) !== String(course.course.id) ||
                    decision.student_id !== studentId ||
                    d.student_id !== studentId ||
                    (decision.profile_version_id !== d.profile_version_id &&
                      !superseded)
                  )
                    return (
                      <Notice>
                        学习记录已更新，请重新读取建议。{' '}
                        <Button
                          onClick={() => {
                            state.reload()
                            rec.reload()
                          }}
                        >
                          重新读取
                        </Button>
                      </Notice>
                    )
                  if (superseded)
                    return (
                      <Notice>
                        <p>学习记录已更新，暂时没有新的推荐。可以先查看课程作业。</p>
                        <Link className={buttonClass('secondary', 'sm')}
                          href={pathFor(role, `/courses/${course.course.id}/assignments`)}>
                          查看课程作业
                        </Link>
                      </Notice>
                    )
                  if (teacher && decision.bank_gap)
                    return <BankGap key={decision.bank_gap.recommendation_id || studentId}
                      gap={decision.bank_gap} course={course} studentId={studentId} reload={rec.reload} />
                  if (decision.strategy === 'none')
                    return <Notice>{decision.reason || '暂无学习建议。'}</Notice>
                  if (decision.strategy === 'research_B' ||
                      (decision.strategy === 'course_rule' && practiceLabels.has(decision.method_version)))
                    return <ResearchSuggestion decision={decision} teacher={teacher} knowledgePoints={course.knowledge_points || []}
                      onRefresh={refreshLearningData} />
                  if (decision.strategy !== 'course_rule')
                    return <Notice>当前页面尚未接入此推荐来源。</Notice>
                  return (
                    <>
                      <p className="edu-small edu-muted mb-3">
                        按课程安排推荐
                      </p>
                      {decision.items?.length ? decision.items.map((item: D) => (
                        <div key={item.id} className="edu-list-row">
                          <div>
                            <h3>{item.title || '课程练习'}</h3>
                            <p>{item.reason || decision.reason}</p>
                          </div>
                          {item.binding_id && (
                            <Link className={buttonClass('secondary', 'sm')}
                              href={pathFor(role, `/bindings/${item.binding_id}`)}>
                              查看作业
                            </Link>
                          )}
                        </div>
                      )) : (
                        <Notice>当前没有可打开的课程建议。</Notice>
                      )}
                    </>
                  )
                }}
              </AsyncContent>
            )}
          </Panel>
          {teacher && visibleEvidence.length > 0 && <Panel padded>
            <h2 className="mb-3">依据与来源</h2>
            {showTrace && (
              <Notice>
                <strong>
                  {trace.mode === 'fixture' ? '离线演示推荐' : trace.mode === 'model' ? '模型推荐' : '按课程规则推荐'}
                </strong>
                {trace.targets?.length > 0 && <p>练习目标 {trace.targets.map(pointLabel).join('、')}</p>}
                <p>{trace.reason}</p>
              </Notice>
            )}
            {visibleEvidence.map((e) => (
              <div className="edu-list-row" key={e.id}>
                <div className="min-w-0 break-words">
                  <div className="edu-inline">
                    <h3>
                      {e.source_type === 'observation'
                        ? '学生情绪与学习动机自报'
                        : e.problem_title || '课程练习'}
                    </h3>
                    {showTrace && trace.evidence_ids.includes(e.id) && (
                      <StatusPill status="neutral">本次推荐依据</StatusPill>
                    )}
                  </div>
                  <p>
                    {e.source_type === 'observation'
                      ? `情绪：${e.summary?.emotion_label || e.summary?.emotion_state || '未填写'} · 目标：${e.summary?.learning_goal_label || e.summary?.learning_goal || '未填写'}`
                      : e.summary_text || e.summary?.text || e.summary?.description || '已生效的作业成绩'}
                  </p>
                  <p>
                    {label(e.judgment_source)} · {label(e.provenance)} · {date(e.observed_at)}
                  </p>
                  {observations.has(e.id) && (
                    <details className="mt-2">
                      <summary className="cursor-pointer">
                        {d.profiling_mode === 'fixture' ? '离线演示观察' : '作答观察'}
                        （{observations.get(e.id)?.length}）
                      </summary>
                      {observations.get(e.id)?.map((observation, index) => (
                        <div key={index} className="mt-2">
                          <div className="edu-inline">
                            <strong>{pointLabel(observation.concept_code || observation.knowledge_point_id)}</strong>
                            <Tag value={observation.status?.toLowerCase() || 'unknown'} />
                          </div>
                          <p>{observation.description}</p>
                        </div>
                      ))}
                    </details>
                  )}
                </div>
                <Button onClick={() => seeEvidence(e.id)}>查看依据</Button>
              </div>
            ))}
            {evidence && allowed.has(evidence.evidence_id) && (
              <div className="mt-4 scroll-mt-20" id={evidencePanel} tabIndex={-1}>
                <h3 className="mb-3">
                  {evidence.source_type === 'observation' ? '学生主动反馈详情' : '原题和作答'}
                </h3>
                {evidence.source_type === 'observation' && evidence.self_report ? (
                  <Notice>
                    <p>
                      <strong>情绪状态：</strong>
                      {evidence.self_report.emotion_label || evidence.self_report.emotion_state}
                    </p>
                    <p>
                      <strong>学习目标：</strong>
                      {evidence.self_report.learning_goal_label || evidence.self_report.learning_goal}
                    </p>
                    {evidence.self_report.self_perceived_difficulty && (
                      <p>
                        <strong>主观难度感受：</strong>
                        {evidence.self_report.self_perceived_difficulty === 'easy'
                          ? '偏简单'
                          : evidence.self_report.self_perceived_difficulty === 'moderate'
                            ? '难度适中'
                            : evidence.self_report.self_perceived_difficulty === 'hard'
                              ? '偏难'
                              : evidence.self_report.self_perceived_difficulty}
                      </p>
                    )}
                    {evidence.self_report.note_text && (
                      <p>
                        <strong>学生备注：</strong>
                        {evidence.self_report.note_text}
                      </p>
                    )}
                  </Notice>
                ) : evidence.question_content ? (
                  <div className="edu-stack">
                    <Questions
                      content={evidence.question_content}
                      answers={evidence.answer_snapshot?.answers}
                      readOnly
                    />
                    {Array.isArray(evidence.effective_grade?.item_scores) &&
                      evidence.effective_grade.item_scores.length > 0 && (
                        <Notice>
                          <strong>逐题得分与评语</strong>
                          {evidence.effective_grade.item_scores.map((it: D, i: number) => (
                            <p key={it.item_id || it.question_id || i} className="edu-small">
                              {it.item_id || it.question_id || `第 ${i + 1} 题`}：{it.score} / {it.maximum_score}
                              {it.feedback ? ` · ${it.feedback}` : ''}
                            </p>
                          ))}
                        </Notice>
                      )}
                    {evidence.submission_id && (
                      <Link
                        className={buttonClass('secondary')}
                        href={pathFor(
                          role,
                          `/submissions/${evidence.submission_id}`
                        )}
                      >
                        查看来源作答与评分历史
                      </Link>
                    )}
                  </div>
                ) : (
                  <Notice>
                    {evidence.text ||
                      evidence.content_text ||
                      evidence.summary ||
                      '已读取授权来源，请以相关作业结果中的记录为准。'}
                  </Notice>
                )}
                <Button className="mt-2" onClick={() => setEvidence(null)}>
                  收起依据
                </Button>
              </div>
            )}
          </Panel>}
          {role === 'student' && (
            <Panel padded>
              <form
                className="edu-form"
                onSubmit={(e) => {
                  e.preventDefault()
                  submitSelfReport()
                }}
              >
                <h2>学习情绪与动机主动反馈</h2>
                <p className="edu-small edu-muted">
                  你可以随时记录本次学习的状态和目标；系统不会仅凭成绩猜测你的情绪，只会参考你主动提交的反馈。
                </p>
                <Field label="当前学习情绪">
                  <select
                    className={INPUT}
                    value={emotionState}
                    onChange={(e) => setEmotionState(e.target.value)}
                  >
                    <option value="calm">专注平稳</option>
                    <option value="confident">有信心</option>
                    <option value="confused">略感困惑</option>
                    <option value="frustrated">感到受挫</option>
                    <option value="anxious">有点焦虑</option>
                  </select>
                </Field>
                <Field label="当前学习目标">
                  <select
                    className={INPUT}
                    value={learningGoal}
                    onChange={(e) => setLearningGoal(e.target.value)}
                  >
                    <option value="master_concept">扎实掌握概念</option>
                    <option value="fix_errors">攻克错题与边界</option>
                    <option value="complete_task">顺利完成练习</option>
                    <option value="exam_prep">准备阶段复习</option>
                    <option value="need_teacher_help">需要老师辅导</option>
                  </select>
                </Field>
                <Field label="主观难度感受">
                  <select
                    className={INPUT}
                    value={perceivedDiff}
                    onChange={(e) => setPerceivedDiff(e.target.value)}
                  >
                    <option value="easy">偏简单</option>
                    <option value="moderate">难度适中</option>
                    <option value="hard">偏难</option>
                  </select>
                </Field>
                <Field label="补充说明（可选）">
                  <textarea
                    className={TEXTAREA}
                    maxLength={300}
                    value={selfNote}
                    onChange={(e) => setSelfNote(e.target.value)}
                    placeholder="例如：边界条件容易漏掉，希望多练几道 if-else 临界值题"
                  />
                </Field>
                <div>
                  <Button type="submit" loading={selfBusy}>
                    提交情绪与动机反馈
                  </Button>
                </div>
                {selfSaved && <Notice>已记录本次反馈。</Notice>}
              </form>
            </Panel>
          )}
          {role === 'teacher' && (
            <Panel padded>
              <form
                className="edu-form"
                onSubmit={(e) => {
                  e.preventDefault()
                  intervene(d)
                }}
              >
                <h2>记录教学支持</h2>
                <Field label="后续支持说明">
                  <textarea
                    className={TEXTAREA}
                    value={support}
                    onChange={(e) => setSupport(e.target.value)}
                    required
                  />
                </Field>
                <div>
                  <Button
                    type="submit"
                    loading={busy}
                    disabled={!d.profile_version_id}
                  >
                    保存支持记录
                  </Button>
                </div>
                {!d.profile_version_id && (
                  <p className="edu-small edu-muted">
                    形成首个课程状态版本后，可以记录基于该版本的教学支持。
                  </p>
                )}
                {saved && <Notice>支持记录已保存。</Notice>}
              </form>
            </Panel>
          )}
        </div>
      )}
    </AsyncContent>
  )

}
function Learners({ course, role, learner }: { course: D; role: string; learner?: string }) {
  const members = Array.from(
      new Map<number, D>(
        (course.classes || []).flatMap((c: D) =>
          (c.members || []).map((s: D) => [
            s.user_id,
            { ...s, class_name: c.name },
          ])
        )
      ).values()
    ),
    [selected, setSelected] = useState<number>(() => learner
      ? members.find((m) => String(m.user_id) === learner)?.user_id || 0
      : members[0]?.user_id || 0)
  return (
    <div className="edu-stack">
      <Panel padded>
        <Field label="选择授权班级内的学生">
          <select
            className={INPUT}
            value={selected}
            onChange={(e) => setSelected(Number(e.target.value))}
          >
            {!selected && <option value={0} disabled>请选择有权查看的学生</option>}
            {members.map((s) => (
              <option key={s.user_id} value={s.user_id}>
                {s.display_name} · {s.class_name}
              </option>
            ))}
          </select>
        </Field>
      </Panel>
      {selected ? (
        <LearningState
          key={selected}
          course={course}
          studentId={selected}
          role={role}
        />
      ) : (
        <Blank title={members.length ? "该学生已不在可查看的班级内" : "当前课程没有可查看的学生"} />
      )}
    </div>
  )
}
function Notes({ courseId }: { courseId: number }) {
  const state = useRemote(`/courses/${courseId}/notes`),
    [content, setContent] = useState(''),
    [activity, setActivity] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  useEffect(() => {
    if (state.data?.activities?.[0] && !activity)
      setActivity(String(state.data.activities[0].id))
  }, [state.data])
  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api(`/courses/${courseId}/notes`, {
        method: 'POST',
        etag: state.data?.etag,
        body: { activity_id: Number(activity), content_text: content },
      })
      setContent('')
      state.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded className="edu-stack">
      <div className="edu-inline">
        <LockSimple size={22} />
        <h2>我的私人笔记</h2>
      </div>
      <p className="edu-small edu-muted">
        笔记默认仅本人可读，不会自动分享给教师或加入研究画像。
      </p>
      {state.error ? (
        <Notice error>{state.error}</Notice>
      ) : (
        <>
          <form className="edu-form" onSubmit={save}>
            <Field label="关联课程活动">
              <select
                className={INPUT}
                value={activity}
                onChange={(e) => setActivity(e.target.value)}
                required
              >
                {state.data?.activities?.map((a: D) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="记下理解与疑问">
              <textarea
                className={TEXTAREA}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                required
              />
            </Field>
            {error && <Notice error>{error}</Notice>}
            <div>
              <Button type="submit" loading={busy} disabled={!activity}>
                保存私人笔记
              </Button>
            </div>
          </form>
          {state.data?.items?.map((n: D) => (
            <div key={n.id} className="edu-list-row">
              <div>
                <p className="edu-content !text-base">{n.content_text}</p>
                <p>{date(n.updated_at)}</p>
              </div>
            </div>
          ))}
        </>
      )}
    </Panel>
  )
}
type GenerationPreview = {
  phase: 'draft' | 'review'
  round: number
  text: string
  truncated: boolean
}

type GenerationFeedback = {
  round: number
  failures: { dimension: string; reason: string; location: string }[]
}
const reviewDimensions: Record<string, string> = {
  clarity: '题意',
  correctness: '正确性',
  target_alignment: '知识点匹配',
  student_fit: '学生适配',
  explanation: '解析',
  combination: '多知识点组合',
}

const generationErrors: Record<string, string> = {
  GENERATION_BUDGET_EXHAUSTED: '剩余额度不足以发出下一次请求。已通过的题目会保留。',
  GENERATION_COST_UNKNOWN: '上一次请求的用量无法确认，后续请求已停止。请先核对供应商账单。',
  GENERATION_PRICE_UNCONFIGURED: '当前模型缺少计费单价，请联系管理员配置后再试。',
  GENERATION_NOT_ATTEMPTED: '前面的请求已停止，这道题尚未发送。',
  GENERATION_BUDGET_UNAVAILABLE: '暂时无法核对预算，已停止发送请求。',
  GENERATION_REJECTED: '题稿未通过审核，请核对出题要求后再试。',
  ITEMS_FAILED: '部分题目未完成。已通过的题目会保留，请查看各题状态。',
  JOB_OUTCOME_UNKNOWN: '请求结果尚未确认，请先核对任务记录，避免重复计费。',
  UPSTREAM_FAILED: '模型请求未完成，请核对模型配置和服务状态。',
}

function ItemProgress({ task, onRetry }: { task: D; onRetry: (next: D) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function retry(e: React.FormEvent<HTMLFormElement>, number: number) {
    e.preventDefault()
    const data = new FormData(e.currentTarget)
    if (!data.has('confirm_paid') || busy) return
    setBusy(true)
    setError('')
    try {
      const next = await api(`/tasks/${task.id}/retry-item`, {
        method: 'POST',
        etag: task.etag,
        body: { number, confirm_paid: true, budget_limit: Number(data.get('budget_limit')) },
      })
      onRetry(next)
    } catch (err) {
      setBusy(false)
      setError((err as Error).message)
    }
  }
  const rows: D[] = task.item_progress
  return (
    <div className="edu-stack">
      <h3>逐题进度 · 已完成 {rows.filter((r) => r.status === 'succeeded').length} / {rows.length}</h3>
      {error && <Notice error>{error}</Notice>}
      <p className="edu-small edu-muted">
        本次已占用 {Number(task.budget_spent ?? 0).toFixed(6)} 元，审批上限 {task.budget_limit} 元。实际费用以供应商账单为准。
      </p>
      {rows.map((row) => (
        <div key={row.number} className="border-b border-lh-border pb-3">
          <div className="edu-inline justify-between">
            <span>第 {row.number} 题 · {questionTypes[row.type]} · {levels[row.difficulty]}</span>
            {row.status === 'unknown' ? <StatusPill status="warning">结果未知</StatusPill> : <Tag value={row.status} />}
          </div>
          {row.error && <p className="edu-small edu-content">{generationErrors[row.error] || row.error}</p>}
          {task.can_retry && row.status === 'failed' && (
            <form className="edu-stack mt-3" onSubmit={(e) => retry(e, row.number)}
              onChange={(e) => {
                if (e.target instanceof HTMLInputElement && e.target.name === 'budget_limit') {
                  const box = e.currentTarget.elements.namedItem('confirm_paid') as HTMLInputElement
                  box.checked = false
                }
              }}>
              <Field label="本题重试新增预算（元）">
                <input className={INPUT} type="number" min="0.000001" step="any" required name="budget_limit" />
              </Field>
              <label className="edu-inline">
                <input type="checkbox" name="confirm_paid" required />
                我确认仅重试本题，新增预算单独计算，最多请求 {task.max_calls_per_item} 次，供应商可能计费。
              </label>
              <AIButton type="submit" disabled={busy}>重试第 {row.number} 题</AIButton>
            </form>
          )}
        </div>
      ))}
    </div>
  )
}

function Task({ id }: { id: string }) {
  const router = useRouter()
  const state = useRemote('/tasks/' + id),
    course = useRemote(
      state.data?.course_id ? '/courses/' + state.data.course_id : null
    )
  const [live, setLive] = useState<{ id: string; preview: GenerationPreview | null; feedback?: GenerationFeedback[]; disconnected?: boolean } | null>(null)
  const isModelGeneration =
    state.data?.id === id &&
    state.data?.operation === 'generate' &&
    state.data?.output_kind === 'resource_candidate' &&
    state.data?.run_mode === 'execute'
  const itemwise = !!state.data?.item_progress?.length
  const polling = itemwise && ['pending', 'running', 'queued'].includes(state.data?.status)
  useEffect(() => {
    if (!polling || state.loading || state.error) return
    const timer = window.setTimeout(state.reload, 1800)
    return () => window.clearTimeout(timer)
  }, [polling, state.loading, state.reload, state.error])
  const showPreview = !itemwise && isModelGeneration && state.data?.status === 'running'
  const showRejection = !itemwise && isModelGeneration && state.data?.error_code === 'GENERATION_REJECTED'
  const preview = live?.id === id ? live.preview : null
  const feedback = live?.id === id ? live.feedback : null
  const disconnected = live?.id === id && live.disconnected
  const reload = state.reload

  useEffect(() => {
    if (!showPreview && !showRejection) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    async function update() {
      let delay = 550
      try {
        const result = await api('/tasks/' + id + '/generation-preview')
        if (!active) return
        if (result.status !== 'running') {
          setLive({ id, preview: null, feedback: result.review_feedback })
          if (showPreview) reload()
          return
        }
        setLive({ id, preview: result.preview || null })
      } catch (error) {
        if (!active) return
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          setLive({ id, preview: null, disconnected: true })
          if (showPreview) reload()
          return
        }
        setLive((previous) => ({ id, preview: previous?.id === id ? previous.preview : null, disconnected: true }))
        delay = 1600
      }
      if (active) timer = setTimeout(update, delay)
    }
    void update()
    return () => {
      active = false
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [id, showPreview, showRejection, reload])

  return (
    <AsyncContent state={state}>
      {(d) => (
        <Page title="任务详情" subtitle="以服务端实际状态为准。">
          <Panel padded className="edu-stack">
            <div className="edu-inline">
              <Tag value={d.status} />
              <span>
                {d.operation === 'generate' ? '课程备课' : d.operation}
              </span>
            </div>
            <div className="edu-meta">
              <span>创建于 {date(d.created_at)}</span>
              <span>
                尝试 {d.attempt_count} / {d.max_attempts}
              </span>
            </div>
            {d.error_code && (
              <Notice error>{showRejection ? '题稿未通过模型审核，未创建可发布的练习。' : generationErrors[d.error_code] || d.error_code}</Notice>
            )}
            {itemwise && <ItemProgress key={d.id} task={d} onRetry={(next) =>
              router.push(pathFor('teacher', `/tasks/${next.id}`))} />}
            {showRejection && feedback?.length ? (
              <Panel padded className="edu-stack">
                <h2>审核指出的问题</h2>
                {feedback.map((item) => (
                  <div key={item.round} className="edu-stack">
                    <h3>{item.round === 1 ? '首稿' : '修订稿'}</h3>
                    {item.failures.map((check) => (
                      <div key={check.dimension} className="edu-content">
                        <strong>{reviewDimensions[check.dimension] || '检查项'}</strong>
                        <p>{check.reason}</p>
                        {check.location && <p className="edu-meta">位置 · {check.location}</p>}
                      </div>
                    ))}
                  </div>
                ))}
              </Panel>
            ) : null}
            {d.result_refs?.resource_id ? (
              <Link
                className={buttonClass('primary')}
                href={pathFor(
                  'teacher',
                  `/resources/${d.result_refs.resource_id}`
                )}
              >
                查看生成内容
              </Link>
            ) : (
              course.data?.resources
                ?.filter((r: D) =>
                  d.result_refs?.resource_version_ids?.includes(r.id)
                )
                .map((r: D) => (
                  <Link
                    key={r.id}
                    className={buttonClass('primary')}
                    href={pathFor('teacher', `/resources/${r.resource_id}`)}
                  >
                    查看生成内容
                  </Link>
                ))
            )}
            <Button onClick={state.reload}>刷新任务状态</Button>
            {showPreview ? (
              <Panel padded className="edu-stack">
                <div role="status" className="edu-meta">
                  {disconnected
                    ? '预览暂未连接，任务仍以服务端状态为准。'
                    : preview?.phase === 'review'
                      ? `正在独立审核第 ${preview.round} 稿`
                      : preview
                        ? `正在生成第 ${preview.round} 稿`
                        : '正在等待模型返回第一段内容'}
                </div>
                {preview?.text && (
                  <>
                    <div className="edu-meta">模型草稿原文 · 尚未审核</div>
                    <pre className="edu-content max-h-80 overflow-auto whitespace-pre-wrap break-words" aria-live="off">
                      {preview.text}
                    </pre>
                    {preview.truncated && <div className="edu-meta">预览已达显示上限，最终题稿仍会完整校验。</div>}
                  </>
                )}
              </Panel>
            ) : d.status === 'running' && <Notice>任务正在运行。你可以刷新查看结果。</Notice>}
          </Panel>
        </Page>
      )}
    </AsyncContent>
  )
}

function Admin({
  section,
  notify,
  session,
}: {
  section: string
  notify: (s: string) => void
  session: D
}) {
  const endpoint = ['accounts', 'access'].includes(section)
      ? '/admin/scopes'
      : section === 'policies'
        ? '/admin/policies'
        : section === 'audit'
          ? '/admin/audit'
          : '/admin/operations',
    state = useRemote(endpoint),
    [reason, setReason] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState('')
  const titles: Record<string, string> = {
    overview: '管理概览',
    accounts: '账号管理',
    access: '权限范围',
    policies: '教学策略',
    operations: '任务与能力',
    audit: '操作记录',
  }
  async function mutate(path: string, body: D, etag?: string) {
    setBusy(String(body.principal_id || body.grant_id || body.command))
    setError('')
    try {
      await api(path, { method: 'POST', body, etag: etag || state.data?.etag })
      notify('管理操作已保存')
      state.reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  return (
    <Page
      title={titles[section] || '系统管理'}
      subtitle="管理账号、权限与运行状态。教学正文按独立授权访问。"
      actions={
        <Button icon={<ArrowClockwise />} onClick={state.reload}>
          刷新
        </Button>
      }
    >
      {error && <Notice error>{error}</Notice>}
      <AsyncContent state={state}>
        {(d) => (
          <>
            {['overview', 'operations'].includes(section) ? (
              <>
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
                  {[
                    ['accounts', '账号', UsersThree],
                    ['courses', '课程', Books],
                    ['running_tasks', '运行任务', Clock],
                    ['failed_tasks', '失败任务', WarningCircle],
                  ].map(([k, l, I]: any) => (
                    <StatCard
                      key={k}
                      icon={<I size={22} />}
                      iconClass="bg-neutral-100 text-neutral-600"
                      label={l}
                      value={d.counts?.[k] ?? 0}
                    />
                  ))}
                </div>
                <Panel padded>
                  <h2 className="mb-4">能力配置状态</h2>
                  {d.capabilities?.map((c: D, i: number) => (
                    <div className="edu-list-row" key={c.name || c.key || i}>
                      <div>
                        <h3>
                          {capabilityNames[c.name || c.key || c.capability] ||
                            c.label ||
                            c.name ||
                            c.key ||
                            c.capability ||
                            '研究能力'}
                        </h3>
                        <p>
                          {c.reason ||
                            (c.reason_code === 'DEMO_OFFLINE'
                              ? '本地演示尚未配置此能力，当前不会执行真实模型调用。'
                              : '尚未进行真实调用验收')}
                        </p>
                      </div>
                      <Tag value={c.status || 'unconfigured'} />
                    </div>
                  ))}
                </Panel>
                <Notice>
                  模型能力与教学效果尚未验收。规则生成、作答和教师批阅可以独立运行。任务预算单位：
                  {d.budget?.currency === 'unknown'
                    ? '费用口径未知'
                    : '配置额度'}
                  。
                </Notice>
                <h2>任务记录</h2>
                {d.tasks?.length ? (
                  <Panel divided>
                    {d.tasks.map((t: D) => (
                      <div key={t.id} className="edu-list-row">
                        <div>
                          <h3>
                            {operationNames[t.operation] || '教学处理任务'}
                          </h3>
                          <p>
                            {date(t.created_at)} · 尝试 {t.attempt_count} /{' '}
                            {t.max_attempts}
                          </p>
                        </div>
                        <div className="actions">
                          <Tag value={t.status} />
                          {t.can_cancel && (
                            <Button
                              disabled={!!busy}
                              onClick={() =>
                                mutate(
                                  `/tasks/${t.id}/commands`,
                                  {
                                    command: 'cancel',
                                    expected_execution_epoch: t.execution_epoch,
                                    reason: '管理员取消任务',
                                  },
                                  t.etag
                                )
                              }
                            >
                              取消任务
                            </Button>
                          )}
                        </div>
                      </div>
                    ))}
                  </Panel>
                ) : (
                  <Blank
                    title="暂无任务记录"
                    description="教师创建任务后会在这里显示运行元数据。"
                  />
                )}
              </>
            ) : section === 'accounts' ? (
              <>
                <Panel padded>
                  <Field label="管理操作理由">
                    <input
                      className={INPUT}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder="停用、恢复或撤销会话前填写理由"
                    />
                  </Field>
                </Panel>
                <Panel divided>
                  {d.principals?.map((p: D) => (
                    <div key={p.id} className="edu-list-row">
                      <div>
                        <h3>{p.display_name || `账号 ${p.user_id}`}</h3>
                        <p>
                          {p.role_views
                            ?.map((r: string) => roles[r])
                            .join('、') || p.kind}
                        </p>
                      </div>
                      <div className="actions">
                        <Tag value={p.disabled_at ? 'paused' : 'ready'} />
                        <Button
                          disabled={
                            !reason.trim() ||
                            !!busy ||
                            p.id === session.principal.id
                          }
                          onClick={() =>
                            mutate('/admin/principals/commands', {
                              command: p.disabled_at
                                ? 'enable_v2'
                                : 'disable_v2',
                              principal_id: p.id,
                              reason,
                            })
                          }
                        >
                          {p.disabled_at ? '恢复账号' : '停用账号'}
                        </Button>
                        <Button
                          disabled={
                            !reason.trim() ||
                            !!busy ||
                            p.id === session.principal.id
                          }
                          onClick={() =>
                            mutate('/admin/principals/commands', {
                              command: 'revoke_sessions',
                              principal_id: p.id,
                              reason,
                            })
                          }
                        >
                          撤销会话
                        </Button>
                      </div>
                    </div>
                  ))}
                </Panel>
              </>
            ) : section === 'access' ? (
              <>
                <Panel padded>
                  <Field label="撤销授权理由">
                    <input
                      className={INPUT}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder="说明范围调整原因"
                    />
                  </Field>
                </Panel>
                <Panel divided>
                  {d.grants?.map((g: D) => (
                    <div className="edu-list-row" key={g.id}>
                      <div>
                        <h3>
                          {d.principals?.find((p: D) => p.id === g.principal_id)
                            ?.display_name || '授权主体'}{' '}
                          · {actionName(g.scope?.action || g.action)}
                        </h3>
                        <p>
                          课程 {g.scope?.course_id ?? g.course_id ?? '组织范围'}
                          {g.scope?.usergroup_id
                            ? ` · 班级 ${g.scope.usergroup_id}`
                            : ''}
                          {g.revoked_at ? ' · 已撤销' : ''}
                        </p>
                      </div>
                      {!g.revoked_at && (
                        <Button
                          disabled={!reason.trim() || !!busy}
                          onClick={() =>
                            mutate('/admin/scopes/commands', {
                              command: 'revoke',
                              grant_id: g.id,
                              reason,
                            })
                          }
                        >
                          撤销授权
                        </Button>
                      )}
                    </div>
                  ))}
                </Panel>
                <GrantForm
                  scopes={d}
                  session={session}
                  notify={notify}
                  onDone={state.reload}
                />
              </>
            ) : section === 'policies' ? (
              <>
                {items(d).length ? (
                  items(d).map((p: D) => (
                    <PolicyCard
                      key={p.id}
                      policy={p}
                      listEtag={d.etag}
                      notify={notify}
                      onDone={state.reload}
                    />
                  ))
                ) : (
                  <Blank title="暂无策略版本" />
                )}
              </>
            ) : section === 'audit' ? (
              <Panel>
                <div className="edu-table-wrap">
                  <table className="edu-table">
                    <thead>
                      <tr>
                        <th>时间</th>
                        <th>操作</th>
                        <th>对象</th>
                        <th>操作主体</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items(d).map((e: D, i: number) => (
                        <tr key={e.id || i}>
                          <td>{date(e.created_at)}</td>
                          <td>{e.action || e.event_type}</td>
                          <td>
                            {e.target_type || e.object_type}{' '}
                            {String(e.target_id || e.object_id || '').slice(
                              0,
                              12
                            )}
                          </td>
                          <td>
                            {e.actor_name ||
                              String(e.actor_id || '').slice(0, 8)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {!items(d).length && (
                  <p className="edu-empty-note">暂无可展示的操作记录。</p>
                )}
              </Panel>
            ) : null}
          </>
        )}
      </AsyncContent>
    </Page>
  )
}
const actionNames: Record<string, string> = {
  'content.read': '阅读课程内容',
  'content.generate': '准备课程资源',
  'content.edit': '编辑课程内容',
  'content.review': '审核内容',
  'content.publish': '发布内容',
  'task.manage': '布置与管理作业',
  'submission.grade': '批阅作答',
  'result.review': '处理复核',
  'profile.read': '读取学习状态',
  'intervention.write': '记录教学支持',
  'evidence.read': '读取授权依据',
  'export.read': '导出授权记录',
  'course.edit': '编辑课程设置',
  'course.create': '创建课程',
  'access.manage': '管理授权',
  'policy.manage': '管理策略',
  'operations.manage': '管理运行任务',
  'audit.metadata': '读取审计元数据',
}
function actionName(x: string) {
  return actionNames[x] || x
}
function GrantForm({
  scopes: d,
  session,
  notify,
  onDone,
}: {
  scopes: D
  session: D
  notify: (s: string) => void
  onDone: () => void
}) {
  const [principal, setPrincipal] = useState(''),
    [course, setCourse] = useState(''),
    [group, setGroup] = useState(''),
    [action, setAction] = useState('content.read'),
    [reason, setReason] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const courseIds = Array.from(
    new Set<number>(
      (d.grants || [])
        .map((g: D) => g.scope?.course_id || g.course_id)
        .filter(Boolean)
    )
  )
  async function grant(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      await api('/admin/scopes/commands', {
        method: 'POST',
        etag: d.etag,
        body: {
          command: 'grant',
          principal_id: principal,
          course_id: Number(course),
          usergroup_id: group ? Number(group) : null,
          student_id: null,
          action,
          starts_at: new Date().toISOString(),
          expires_at: null,
          reason,
        },
      })
      notify('范围授权已保存')
      onDone()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded>
      <form className="edu-form" onSubmit={grant}>
        <h2>授予课程范围</h2>
        <div className="edu-form-row">
          <Field label="授权账号">
            <select
              className={INPUT}
              value={principal}
              onChange={(e) => setPrincipal(e.target.value)}
              required
            >
              <option value="">请选择其他账号</option>
              {d.principals
                ?.filter(
                  (p: D) => p.id !== session.principal.id && p.kind === 'human'
                )
                .map((p: D) => (
                  <option key={p.id} value={p.id}>
                    {p.display_name}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="授权动作">
            <select
              className={INPUT}
              value={action}
              onChange={(e) => setAction(e.target.value)}
            >
              {Object.entries(actionNames)
                .filter(
                  ([k]) =>
                    ![
                      'course.create',
                      'export.read',
                      'access.manage',
                      'policy.manage',
                      'operations.manage',
                      'audit.metadata',
                    ].includes(k)
                )
                .map(([k, n]) => (
                  <option key={k} value={k}>
                    {n}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="课程范围">
            <select
              className={INPUT}
              value={course}
              onChange={(e) => setCourse(e.target.value)}
              required
            >
              <option value="">请选择课程</option>
              {d.courses?.length
                ? d.courses.map((c: D) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))
                : courseIds.map((c) => (
                    <option key={c} value={c}>
                      课程 {c}
                    </option>
                  ))}
            </select>
          </Field>
          <Field label="班级范围">
            <select
              className={INPUT}
              value={group}
              onChange={(e) => setGroup(e.target.value)}
            >
              <option value="">课程内全部授权班级</option>
              {d.classes?.map((c: D) => (
                <option key={c.usergroup_id} value={c.usergroup_id}>
                  {c.name}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label="授权理由">
          <input
            className={INPUT}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            required
          />
        </Field>
        {error && <Notice error>{error}</Notice>}
        <div>
          <Button type="submit" variant="primary" loading={busy}>
            保存授权
          </Button>
        </div>
      </form>
    </Panel>
  )
}
function PolicyCard({
  policy: p,
  listEtag,
  notify,
  onDone,
}: {
  policy: D
  listEtag: string
  notify: (s: string) => void
  onDone: () => void
}) {
  const [review, setReview] = useState(p.rules.require_human_review),
    [allow, setAllow] = useState(p.rules.allow_review),
    [reason, setReason] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      await api('/admin/policies', {
        method: 'POST',
        etag: listEtag,
        body: {
          policy_type: p.policy_type,
          course_id: p.course_id,
          family_id: p.family_id,
          expected_version: p.version,
          parent_policy_id: p.parent_policy_id,
          rules: {
            ...p.rules,
            require_human_review: review,
            allow_review: allow,
          },
          reason,
        },
      })
      notify('新的策略版本已保存')
      onDone()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel padded>
      <form className="edu-form" onSubmit={save}>
        <div className="edu-inline justify-between">
          <h2>
            {p.policy_type === 'global'
              ? '组织全局策略'
              : `课程 ${p.course_id} 策略`}
          </h2>
          <StatusPill>第 {p.version} 版</StatusPill>
        </div>
        <p className="edu-small edu-muted">
          新策略只影响后续内容与布置，不改写已有作答的规则。
        </p>
        <label className="edu-inline">
          <input
            className="!h-4 !w-4"
            type="checkbox"
            checked={review}
            onChange={(e) => setReview(e.target.checked)}
          />
          要求教师复核
        </label>
        <label className="edu-inline">
          <input
            className="!h-4 !w-4"
            type="checkbox"
            checked={allow}
            onChange={(e) => setAllow(e.target.checked)}
          />
          允许学生申请复核
        </label>
        <p className="edu-small edu-muted">
          研究候选自带的强制复核不受此开关取消。
        </p>
        <Field label="策略更新理由">
          <input
            className={INPUT}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            required
          />
        </Field>
        {error && <Notice error>{error}</Notice>}
        <div>
          <Button type="submit" loading={busy}>
            保存为新版本
          </Button>
        </div>
      </form>
    </Panel>
  )
}
