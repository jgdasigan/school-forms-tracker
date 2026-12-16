import { lazy, Suspense, useEffect, useEffectEvent, useState, type FormEvent, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import {
  ArrowRight, ArrowUpRight, CalendarDays, ChevronUp, ClipboardCheck, ClipboardList, FileSpreadsheet,
  FileStack, FolderOpen, GraduationCap, House, ListChecks, LogOut,
  Menu, PanelLeftClose, School,
} from 'lucide-react'
import { api, hasSession, setSession, staffRoleLabels, type LoginResult, type User } from './api'
import schoolSeal from './assets/pnhs-seal.png'
import smartMark from './assets/smart-mark.svg'
import { AskSmart } from './components/AskSmart'
import { EntryLayout } from './components/EntryLayout'
import { ThemeToggle } from './components/ThemeToggle'
import { AwsSchoolYears, type SchoolYear as Year } from './components/AwsSchoolYears'
import { IntakeForm, ReleaseAudit, Requests, RequestStatusDialog } from './Requests'

const Planner = lazy(() => import('./Planner').then(module => ({ default: module.Planner })))
const PlannerPreview = lazy(() => import('./Planner').then(module => ({ default: module.PlannerPreview })))
const Records = lazy(() => import('./Records').then(module => ({ default: module.Records })))
const CognitoWorkspace = lazy(() => import('./components/CognitoPilot'))
const isCognitoWorkspace = Boolean(
  import.meta.env.VITE_COGNITO_USER_POOL_ID || import.meta.env.VITE_COGNITO_CLIENT_ID || import.meta.env.VITE_COGNITO_ISSUER,
)

type PublicView = 'request' | 'request-status'
type StaffView = 'overview' | 'records' | 'setup' | 'promotion' | 'grades' | 'forms' | 'releases' | 'audit' | 'calendar' | 'tasks'
type View = StaffView | PublicView
type Section = { id: number; name: string; grade_level: number }
const titles: Record<View, string> = {
  overview: 'Dashboard',
  records: 'Student Masterlist',
  setup: 'School Data Management',
  promotion: 'Promotion & Sectioning',
  grades: 'Grade Management',
  forms: 'DepEd Forms',
  releases: 'SF10 Requests & Releases',
  audit: 'Reports & Audit',
  calendar: 'My Calendar',
  tasks: 'Task Board',
  request: 'Request an SF10',
  'request-status': 'Check request status',
}

const managementLinks = [
  { view: 'setup', icon: School },
  { view: 'records', icon: FolderOpen },
  { view: 'promotion', icon: GraduationCap },
] as const
const academicLinks = [
  { view: 'grades', icon: FileSpreadsheet },
  { view: 'forms', icon: FileStack },
] as const
const registrarLinks = [
  { view: 'releases', icon: FileStack },
  { view: 'audit', icon: ClipboardList },
] as const
const plannerLinks = [
  { view: 'calendar', icon: CalendarDays },
  { view: 'tasks', icon: ListChecks },
] as const
const registrarViews: StaffView[] = ['promotion', ...registrarLinks.map(link => link.view)]
const recordViews = ['setup', 'records', 'promotion', 'grades', 'forms'] as const

function isRecordView(view: StaffView): view is typeof recordViews[number] {
  return recordViews.some(recordView => recordView === view)
}

function isStaffView(view: View): view is StaffView {
  return view !== 'request' && view !== 'request-status'
}

function currentRoute(): { view: View; query: string } {
  const direct = window.location.pathname.slice(1)
  const [route, query = ''] = window.location.hash.replace(/^#\/?/, '').split('?', 2)
  const name = route || (direct === 'request' || direct === 'request-status' ? direct : 'overview')
  return { view: Object.hasOwn(titles, name) ? name as View : 'overview', query }
}

function accessibleStaffView(view: StaffView, user: User): StaffView {
  return user.role === 'adviser' && registrarViews.includes(view) ? 'overview' : view
}

function Brand({ sidebar = false, onClick }: { sidebar?: boolean; onClick?: () => void }) {
  return (
    <a className="brand" href="#/overview" aria-label="SMART home — Pateros National High School" onClick={onClick}>
      {sidebar
        ? <img className="brand-seal" src={schoolSeal} alt="" width={44} height={44} />
        : <img className="brand-mark" src={smartMark} alt="" width={39} height={39} />}
      <span className="brand-text">
        {/* <strong className="brand-wordmark">SMART<span aria-hidden="true">.</span></strong> */}
        <span className="brand-school">{sidebar ? <>
          <span>Pateros National</span><span>High School</span>
        </> : 'Pateros National High School'}</span>
      </span>
    </a>
  )
}

type EntryProps = { view: PublicView | 'login'; onLogin: (user: User) => void; initialError: string }

function Entry(props: EntryProps) {
  return (
    <EntryLayout intake={props.view === 'request'}>
      <EntryPanel key={props.view} {...props} />
    </EntryLayout>
  )
}

function EntryPanel({ view, onLogin, initialError }: EntryProps) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(initialError)
  const [showRequestStatus, setShowRequestStatus] = useState(view === 'request-status')

  function closeRequestStatus() {
    setShowRequestStatus(false)
    if (view === 'request-status') window.location.hash = '#/overview'
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = Object.fromEntries(new FormData(event.currentTarget).entries())
    setBusy(true)
    setError('')
    try {
      const result = await api<LoginResult>('/auth/login', { method: 'POST', body: JSON.stringify(data) })
      setSession(result.token)
      onLogin(result.user)
    } catch (issue) { setError((issue as Error).message) } finally { setBusy(false) }
  }

  return (
    <>
      <section className="entry-form panel">
        {view === 'request' ? <IntakeForm /> : <>
          <h2>Sign in</h2>
          <p className="muted">Enter the credentials provided by the school administration.</p>
          <form className="login-form" onSubmit={login}>
            <label>Email address<input name="email" type="email" autoComplete="username" required /></label>
            <label>Password<input name="password" type="password" autoComplete="current-password" maxLength={128} required /></label>
            {error && <p className="notice error" role="alert">{error}</p>}
            <button className="button primary" disabled={busy} aria-busy={busy}>{busy ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} aria-hidden="true" /></button>
          </form>
        </>}
        <nav className="entry-footer" aria-label="SF10 requests">
          {view === 'request'
            ? <a href="#/overview">Sign-in <ArrowUpRight size={14} aria-hidden="true" /></a>
            : <a href="#/request">Submit an SF10 request <ArrowUpRight size={14} aria-hidden="true" /></a>}
          <button type="button" aria-haspopup="dialog" onClick={() => setShowRequestStatus(true)}>
            Check request status <ArrowUpRight size={14} aria-hidden="true" />
          </button>
        </nav>
      </section>
      {showRequestStatus && <RequestStatusDialog onClose={closeRequestStatus} />}
    </>
  )
}

function Overview({ user, year, aws }: { user: User; year?: Year; aws: boolean }) {
  const [sections, setSections] = useState<Section[]>([])
  const [sectionError, setSectionError] = useState('')
  const schoolDataAction = year ? "Manage this school year's data"
    : user.role === 'registrar' ? 'Set up school year' : 'Open School Data Management'
  const noActiveYear = aws ? 'No school year is active yet.' : user.role === 'registrar'
    ? 'Create a school year to start organizing sections and student records.'
    : 'Your assigned classes will appear once the administrator activates a school year.'
  const date = new Intl.DateTimeFormat('en-PH', {
    weekday: 'long', month: 'long', day: 'numeric', timeZone: 'Asia/Manila',
  }).format(new Date())

  useEffect(() => {
    if (aws || !year || user.role !== 'adviser') return
    const controller = new AbortController()
    api<Section[]>(`/sections?year_id=${year.id}`, { signal: controller.signal }).then((items) => {
      setSections(items)
      setSectionError('')
    }).catch((issue: Error) => { if (!controller.signal.aborted) setSectionError(issue.message) })
    return () => controller.abort()
  }, [aws, year, user.role])

  return (
    <>
      <section className="welcome-panel">
        <div className="welcome-copy">
          <p className="eyebrow"> {date}</p>
          <h2>Welcome, {user.name.split(/\s+/)[0]}<span>.</span></h2>
          {year ? <p className="welcome-academic-year">Academic year {year.name}</p>
            : <p className="welcome-empty-copy">{noActiveYear}</p>}
          <a className="button primary" href="#/setup">{schoolDataAction} <ArrowRight size={16} aria-hidden="true" /></a>
        </div>
        <div className="welcome-art" aria-hidden="true">
          <div className="orbit" /><div className="orbit orbit-small" />
          <span className="art-tile art-calendar"><CalendarDays size={26} /></span>
          <span className="art-tile art-file"><FileStack size={42} /></span>
          <span className="art-tile art-check"><ClipboardCheck size={22} /></span>
          <span className="art-sparkle">✦</span>
        </div>
      </section>
      {aws ? (
        <nav className="dashboard-stats" aria-label="Dashboard shortcuts">
          <QuickTile icon={<School size={19} />} tone="lavender" title="School years" description="Open School Data Management" href="#/setup" />
        </nav>
      ) : <>
      <nav className="dashboard-stats" aria-label="Dashboard shortcuts">
        <QuickTile icon={<FolderOpen size={19} />} tone="lavender" title="Student masterlist" description="Learner records and class lists" href="#/records" />
        <QuickTile icon={<FileStack size={19} />} tone="peach" title="Access DepEd forms" description="School forms and reports" href="#/forms" />
        <QuickTile icon={<CalendarDays size={19} />} tone="mint" title="My week" description="Classes, events, and deadlines" href="#/calendar" />
      </nav>
      {sectionError && <p className="notice error" role="alert">{sectionError}</p>}
      <div className="dashboard-panels">
        {user.role === 'registrar' ? <Requests dashboard /> : (
          <section className="panel dashboard-activity">
            <div className="panel-heading"><div><h2>My class sections</h2><p>Classes assigned to you in the active school year.</p></div><a className="button text" href="#/records">Open records <ArrowUpRight size={15} /></a></div>
            {sections.length ? <ul className="dashboard-list">
              {sections.map((section) => <li key={section.id}>
                <span className="tile-icon lavender"><School size={17} aria-hidden="true" /></span>
                <span className="dashboard-list-copy"><strong>{section.name}</strong><small>Grade {section.grade_level}</small></span>
              </li>)}
            </ul> : <div className="empty-state"><School size={24} /><h3>No assigned classes yet</h3><p>The administrator can assign an adviser to a section.</p></div>}
          </section>
        )}
        <Suspense fallback={<div className="panel empty-state" role="status"><p>Loading planner…</p></div>}>
          <PlannerPreview />
        </Suspense>
      </div>
      </>}
    </>
  )
}

function QuickTile({ icon, tone, title, description, href }: {
  icon: ReactNode; tone: 'lavender' | 'peach' | 'mint'; title: string; description: string; href: string
}) {
  return <a className="panel quick-tile" href={href}>
    <span className={`tile-icon ${tone}`} aria-hidden="true">{icon}</span>
    <span className="quick-tile-copy"><strong>{title}</strong><span className="muted">{description}</span></span>
    <ArrowUpRight className="tile-arrow" size={15} aria-hidden="true" />
  </a>
}

function StaffDesk({ user, view, query, onLogout, awsRequest }: {
  user: User
  view: StaffView
  query: string
  onLogout: () => void | Promise<void>
  awsRequest?: typeof api
}) {
  const [years, setYears] = useState<Year[]>([])
  const [error, setError] = useState('')
  const [menu, setMenu] = useState(false)
  const [revision, setRevision] = useState(0)
  const activeYear = years.find((year) => year.active ?? year.is_active)
  const role = staffRoleLabels[user.role]
  const initials = user.name.split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()
  const load = awsRequest ?? api

  function navLinks(links: readonly { view: StaffView; icon: typeof School }[]) {
    return links.filter(link => accessibleStaffView(link.view, user) === link.view).map(({ icon: Icon, view: target }) => (
      <a key={target} href={`#/${target}`} aria-current={view === target ? 'page' : undefined}>
        <Icon size={16} aria-hidden="true" /><span>{titles[target]}</span>
      </a>
    ))
  }

  useEffect(() => {
    const controller = new AbortController()
    load<Year[]>('/years', { signal: controller.signal }).then((result) => {
      setYears(result)
      setError('')
    }).catch((issue: Error) => { if (!controller.signal.aborted) setError(issue.message) })
    return () => controller.abort()
  }, [load, revision])

  async function logout() {
    try {
      if (!awsRequest) await api('/auth/logout', { method: 'POST' })
      await onLogout()
    } catch (issue) { setError((issue as Error).message) }
  }

  return (
    <div className="workspace" data-view={view}>
      <aside className={`workspace-sidebar ${menu ? 'sidebar-open' : ''}`} aria-label="Workspace navigation">
        <div className="sidebar-brand">
          <Brand sidebar onClick={() => setMenu(false)} />
          <button className="icon-button mobile-nav" aria-label="Close navigation" onClick={() => setMenu(false)}><PanelLeftClose size={20} /></button>
        </div>
        <nav aria-label="Staff workspace" onClick={() => setMenu(false)}>
          <div className="nav-standalone">{navLinks([{ view: 'overview', icon: House }, ...(awsRequest ? [] : registrarLinks)])}</div>
          <div className="nav-group" role="group" aria-labelledby="nav-management">
            <p className="nav-caption" id="nav-management">School &amp; Student Management</p>
            {navLinks(awsRequest ? managementLinks.filter(link => link.view === 'setup') : managementLinks)}
          </div>
          {!awsRequest && <>
            <div className="nav-group" role="group" aria-labelledby="nav-academic">
              <p className="nav-caption" id="nav-academic">Academic Records</p>
              {navLinks(academicLinks)}
            </div>
            <div className="nav-group" role="group" aria-labelledby="nav-planner">
              <p className="nav-caption" id="nav-planner">My Workspace</p>
              {navLinks(plannerLinks)}
            </div>
          </>}
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-theme"><ThemeToggle /></div>
          <details className="account-menu">
            <summary aria-label={`Staff account menu: ${user.name}, ${role}`}>
              <span className="avatar" aria-hidden="true">{initials}</span>
              <span className="account-name"><strong>{user.name}</strong><small>{role}</small></span>
              <ChevronUp size={14} aria-hidden="true" />
            </summary>
            <div className="account-popover">
              <strong>{user.name}</strong><small>{user.email}</small>
              <button className="button text" type="button" onClick={() => void logout()}><LogOut size={16} /> Sign out</button>
            </div>
          </details>
        </div>
      </aside>
      {menu && <button className="workspace-scrim" aria-label="Close navigation" onClick={() => setMenu(false)} />}
      <main className="workspace-main" id="main" tabIndex={-1} aria-label={titles[view]}>
        <button className="icon-button mobile-nav workspace-nav-toggle" type="button"
          aria-label="Open navigation" aria-expanded={menu} onClick={() => setMenu(true)}><Menu size={21} /></button>
        {error && <p className="notice error" role="alert">{error}</p>}
        <div className="workspace-view" key={view}>
          <Suspense fallback={<div className="empty-state" role="status"><p>Loading workspace…</p></div>}>
            {view === 'overview' && <Overview user={user} year={activeYear} aws={Boolean(awsRequest)} />}
            {awsRequest ? view === 'setup' && (
              <AwsSchoolYears user={user} years={years} request={awsRequest} onChange={() => setRevision((value) => value + 1)} />
            ) : <>
              {isRecordView(view) && <Records user={user} view={view} yearId={activeYear?.id} onChange={() => setRevision((value) => value + 1)} />}
              {view === 'releases' && <Requests key={query} initialQuery={query} />}
              {view === 'audit' && <ReleaseAudit />}
              {(view === 'calendar' || view === 'tasks') && <Planner view={view} />}
            </>}
          </Suspense>
        </div>
      </main>
      {!awsRequest && <AskSmart key={user.id} role={user.role} />}
    </div>
  )
}

function SchoolApp() {
  const [{ view, query }, setRoute] = useState(currentRoute)
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(hasSession)
  const [error, setError] = useState('')

  const isStaffNavigation = useEffectEvent((nextView: View) => (
    !!user && isStaffView(view) && isStaffView(nextView) &&
    accessibleStaffView(view, user) !== accessibleStaffView(nextView, user)
  ))

  useEffect(() => {
    let activeTransition: ViewTransition | undefined
    let navigationId = 0

    function syncView() {
      const nextRoute = currentRoute()
      const id = ++navigationId
      activeTransition?.skipTransition()

      if (!isStaffNavigation(nextRoute.view)) {
        setRoute(nextRoute)
        return
      }

      function commitView() {
        // A skipped transition can still call its update after a newer navigation.
        if (id !== navigationId) return
        const main = document.getElementById('main')
        const focused = document.activeElement
        const moveFocus = focused === document.body || main?.contains(focused) || !focused?.getClientRects().length
        flushSync(() => setRoute(nextRoute))
        window.scrollTo({ top: 0, behavior: 'instant' })
        if (moveFocus) main?.focus({ preventScroll: true })
      }

      if (!document.startViewTransition || document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        commitView()
        return
      }

      activeTransition = document.startViewTransition(commitView)
      // Skipping a snapshot rejects ready, but the route update still runs.
      void activeTransition.ready.catch(() => {})
    }

    function expired() {
      activeTransition?.skipTransition()
      setError('Your session expired. Please sign in again.')
      setUser(null)
    }

    window.addEventListener('hashchange', syncView)
    window.addEventListener('rapid:session-expired', expired)
    const controller = new AbortController()
    if (hasSession()) {
      api<User>('/auth/me', { signal: controller.signal }).then(setUser).catch((issue: Error) => {
        if (!controller.signal.aborted) setError(issue.message)
      }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    }
    return () => {
      navigationId++
      activeTransition?.skipTransition()
      controller.abort()
      window.removeEventListener('hashchange', syncView)
      window.removeEventListener('rapid:session-expired', expired)
    }
  }, [])

  if (!isStaffView(view)) return <Entry view={view} onLogin={setUser} initialError="" />
  if (loading) return <div className="app-loading" role="status"><Brand /><p>Opening your workspace…</p></div>
  if (!user) return <Entry view="login" onLogin={setUser} initialError={error} />
  return <StaffDesk user={user} view={accessibleStaffView(view, user)} query={query} onLogout={() => { setSession(null); setUser(null); setError(''); window.location.hash = '#/overview' }} />
}

function cloudView(): 'overview' | 'setup' {
  return currentRoute().view === 'setup' ? 'setup' : 'overview'
}

function CloudDesk({ user, onLogout, request }: {
  user: User
  onLogout: () => Promise<void>
  request: typeof api
}) {
  const [view, setView] = useState(cloudView)
  useEffect(() => {
    function syncView() { setView(cloudView()) }
    window.addEventListener('hashchange', syncView)
    return () => window.removeEventListener('hashchange', syncView)
  }, [])
  return <StaffDesk user={user} view={view} query="" awsRequest={request} onLogout={onLogout} />
}

export default function App() {
  if (!isCognitoWorkspace) return <SchoolApp />
  return (
    <Suspense fallback={<div className="app-loading" role="status"><Brand /><p>Opening school sign-in…</p></div>}>
      <CognitoWorkspace>{(user, onLogout, request) => <CloudDesk user={user} onLogout={onLogout} request={request} />}</CognitoWorkspace>
    </Suspense>
  )
}
