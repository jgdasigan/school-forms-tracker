import { lazy, Suspense, useEffect, useEffectEvent, useState, type FormEvent, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import {
  ArrowRight, ArrowUpRight, CalendarDays, ChevronUp, ClipboardCheck, ClipboardList, FileSpreadsheet,
  FileStack, FolderOpen, GraduationCap, House, ListChecks, LogOut,
  Menu, PanelLeftClose, School, ShieldCheck,
} from 'lucide-react'
import { api, hasSession, setSession, staffRoleLabels, type LoginResult, type User } from './api'
import schoolSeal from './assets/pnhs-seal.png'
import { AskRapid } from './components/AskRapid'
import { ThemeToggle } from './components/ThemeToggle'
import { IntakeForm, ReleaseAudit, Requests, StatusPill, type RequestItem } from './Requests'

const Planner = lazy(() => import('./Planner').then(module => ({ default: module.Planner })))
const PlannerPreview = lazy(() => import('./Planner').then(module => ({ default: module.PlannerPreview })))
const Records = lazy(() => import('./Records').then(module => ({ default: module.Records })))

type View = 'overview' | 'records' | 'setup' | 'promotion' | 'grades' | 'forms' | 'releases' | 'audit' | 'calendar' | 'tasks' | 'request'
type StaffView = Exclude<View, 'request'>
type Year = { id: number; name: string; active?: boolean; is_active?: boolean }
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
  calendar: 'My calendar',
  tasks: 'Task Board',
  request: 'Request an SF10',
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

function currentView(): View {
  const name = window.location.hash.replace(/^#\/?/, '') || (window.location.pathname === '/request' ? 'request' : 'overview')
  return Object.hasOwn(titles, name) ? name as View : 'overview'
}

function accessibleStaffView(view: StaffView, user: User): StaffView {
  return user.role === 'adviser' && registrarViews.includes(view) ? 'overview' : view
}

function Brand({ sidebar = false, onClick }: { sidebar?: boolean; onClick?: () => void }) {
  return (
    <a className="brand" href="#/overview" aria-label="RAPID home — Pateros National High School" onClick={onClick}>
      {sidebar
        ? <img className="brand-seal" src={schoolSeal} alt="" width={44} height={44} />
        : <span className="brand-mark" aria-hidden="true"><span /><span /><span /></span>}
      <span className="brand-text">
        {!sidebar && <strong className="brand-wordmark">RAPID<span>.</span></strong>}
        <span className="brand-school">{sidebar ? <>
          <span>Pateros National</span><span>High School</span>
        </> : 'Pateros National High School'}</span>
      </span>
    </a>
  )
}

function Entry({ request, onLogin, initialError }: { request: boolean; onLogin: (user: User) => void; initialError: string }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(initialError)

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
    <div className={request ? 'entry-shell' : 'entry-shell entry-shell--login'}>
      <main className="entry-main">
        <section className="entry-hero">
          <div className="hero-grid" aria-hidden="true" />
          <div className="hero-illustration" aria-hidden="true">
            <div className="hero-sheet rear"><div /><div /><div /></div>
            <div className="hero-sheet front"><FileStack size={31} /><span /><span /><span /></div>
            <div className="hero-sticker"><ShieldCheck size={26} /></div>
          </div>
          <div className="entry-copy">
            {/* <p className="eyebrow"><span className="live-dot" /> Junior high school · Grades 7–10</p> */}
            <h1>Records Automation and Permanent<br />Instant<br/> Database for <br/> School Forms<span>.</span></h1>
            {/* <p>Records Automation and Permanent Instant Database for School Forms</p> */}
          </div>
        </section>
        <section className="entry-form panel">
          <div className="entry-theme"><ThemeToggle /></div>
          {/* <p className="eyebrow">{request ? 'Records request desk' : 'Staff workspace'}</p> */}
          <h2>{request ? titles.request : 'Sign in'}</h2>
          <p className="muted">{request ? 'Submit a request for a Junior High School permanent academic record.' : 'Enter the credentials provided by the school administration.'}</p>
          {request ? <IntakeForm /> : <form className="login-form" onSubmit={login}>
            <label>Email address<input name="email" type="email" autoComplete="username" required placeholder="" /></label>
            <label>Password<input name="password" type="password" autoComplete="current-password" maxLength={128} required /></label>
            {error && <p className="notice error" role="alert">{error}</p>}
            <button className="button primary" disabled={busy} aria-busy={busy}>{busy ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} /></button>
          </form>}
          <p className="entry-footer">{request ? 'School staff?' : 'Need a copy of your permanent record?'} <a href={request ? '#/overview' : '#/request'}>{request ? 'Staff sign-in' : 'Submit an SF10 request'} <ArrowUpRight size={14} /></a></p>
        </section>
      </main>
    </div>
  )
}

function Overview({ user, year }: { user: User; year?: Year }) {
  const [sections, setSections] = useState<Section[]>([])
  const [requests, setRequests] = useState<RequestItem[]>([])
  const [sectionError, setSectionError] = useState('')
  const [requestError, setRequestError] = useState('')
  const schoolDataAction = year ? "Manage this school year's data"
    : user.role === 'registrar' ? 'Set up school year' : 'Open School Data Management'
  const date = new Intl.DateTimeFormat('en-PH', {
    weekday: 'long', month: 'long', day: 'numeric', timeZone: 'Asia/Manila',
  }).format(new Date())

  useEffect(() => {
    if (!year) return
    const controller = new AbortController()
    api<Section[]>(`/sections?year_id=${year.id}`, { signal: controller.signal }).then((items) => {
      setSections(items)
      setSectionError('')
    }).catch((issue: Error) => { if (!controller.signal.aborted) setSectionError(issue.message) })
    return () => controller.abort()
  }, [year])

  useEffect(() => {
    if (user.role !== 'registrar') return
    const controller = new AbortController()
    api<RequestItem[]>('/requests?limit=3', { signal: controller.signal }).then((items) => {
      if (controller.signal.aborted) return
      setRequests(items)
      setRequestError('')
    }).catch((issue: Error) => {
      if (!controller.signal.aborted) setRequestError(issue.message)
    })
    return () => controller.abort()
  }, [user.role])

  return (
    <>
      <section className="welcome-panel">
        <div>
          <p className="eyebrow"> {date}</p>
          <h2>Welcome, {user.name.split(/\s+/)[0]}<span>.</span></h2>
          {year ? <div><span className="status-pill">Academic Year {year.name}</span></div>
            : <p>{user.role === 'registrar' ? 'Create a school year to start organizing sections and student records.' : 'Your assigned classes will appear once the administrator activates a school year.'}</p>}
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
      <div className="dashboard-stats">
        <QuickTile icon={<School size={21} />} tone="lavender" title="Class sections" value={year && !sectionError ? String(sections.length) : '—'} description={user.role === 'adviser' ? 'Assigned to you' : 'Across the active school year'} href="#/records" />
        <QuickTile icon={<GraduationCap size={22} />} tone="peach" title="Grade levels" value="7–10" description="Junior High School" href={user.role === 'registrar' ? '#/setup' : '#/records'} />
        <QuickTile icon={<CalendarDays size={21} />} tone="mint" title="My Workspace" value="My week" description="Classes, events, and deadlines" href="#/calendar" />
      </div>
      {sectionError && <p className="notice error" role="alert">{sectionError}</p>}
      <div className="dashboard-panels">
        <section className="panel dashboard-activity">
          {user.role === 'registrar' ? <>
            <div className="panel-heading"><div><h2>Recent SF10 requests</h2></div><a className="button text" href="#/releases">View queue <ArrowUpRight size={15} /></a></div>
            {requestError ? <p className="notice error" role="alert">{requestError}</p> : requests.length ? <ul className="dashboard-list">
              {requests.map((item) => <li key={item.id}><span className="tile-icon lavender"><FileStack size={17} /></span><span><strong>{item.full_name}</strong><small>{item.ticket}</small></span><StatusPill status={item.status} /></li>)}
            </ul> : <div className="empty-state"><FileStack size={24} /><h3>No requests yet</h3><p>Online and staff-logged requests will appear here.</p></div>}
          </> : <>
            <div className="panel-heading"><div><h2>My class sections</h2><p>Classes assigned to you in the active school year.</p></div><a className="button text" href="#/records">Open records <ArrowUpRight size={15} /></a></div>
            {sections.length ? <ul className="dashboard-list">
              {sections.map((section) => <li key={section.id}><span className="tile-icon lavender"><School size={17} /></span><span><strong>{section.name}</strong><small>Grade {section.grade_level}</small></span></li>)}
            </ul> : <div className="empty-state"><School size={24} /><h3>No assigned classes yet</h3><p>The administrator can assign an adviser to a section.</p></div>}
          </>}
        </section>
        <Suspense fallback={<div className="panel empty-state" role="status"><p>Loading planner…</p></div>}>
          <PlannerPreview />
        </Suspense>
      </div>
    </>
  )
}

function QuickTile({ icon, tone, title, value, description, href }: { icon: ReactNode; tone: string; title: string; value: string; description: string; href: string }) {
  return <a className="panel quick-tile" href={href}>
    <span className={`tile-icon ${tone}`}>{icon}</span><ArrowUpRight className="tile-arrow" size={17} />
    <span className="quick-title">{title}</span><strong>{value}</strong><span className="muted">{description}</span>
  </a>
}

function StaffDesk({ user, view, onLogout }: { user: User; view: StaffView; onLogout: () => void }) {
  const [years, setYears] = useState<Year[]>([])
  const [error, setError] = useState('')
  const [menu, setMenu] = useState(false)
  const [revision, setRevision] = useState(0)
  const activeYear = years.find((year) => year.active ?? year.is_active)
  const role = staffRoleLabels[user.role]
  const initials = user.name.split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()

  function navLinks(links: readonly { view: StaffView; icon: typeof School }[]) {
    return links.filter(link => accessibleStaffView(link.view, user) === link.view).map(({ icon: Icon, view: target }) => (
      <a key={target} href={`#/${target}`} aria-current={view === target ? 'page' : undefined}>
        <Icon size={16} aria-hidden="true" /><span>{titles[target]}</span>
      </a>
    ))
  }

  useEffect(() => {
    const controller = new AbortController()
    api<Year[]>('/years', { signal: controller.signal }).then((result) => {
      setYears(result)
      setError('')
    }).catch((issue: Error) => { if (!controller.signal.aborted) setError(issue.message) })
    return () => controller.abort()
  }, [revision])

  async function logout() {
    try {
      await api('/auth/logout', { method: 'POST' })
      onLogout()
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
          <div className="nav-standalone">{navLinks([{ view: 'overview', icon: House }, ...registrarLinks])}</div>
          <div className="nav-group" role="group" aria-labelledby="nav-management">
            <p className="nav-caption" id="nav-management">School &amp; Student Management</p>
            {navLinks(managementLinks)}
          </div>
          <div className="nav-group" role="group" aria-labelledby="nav-academic">
            <p className="nav-caption" id="nav-academic">Academic Records</p>
            {navLinks(academicLinks)}
          </div>
          <div className="nav-group" role="group" aria-labelledby="nav-planner">
            <p className="nav-caption" id="nav-planner">My Workspace</p>
            {navLinks(plannerLinks)}
          </div>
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
            {view === 'overview' && <Overview user={user} year={activeYear} />}
            {isRecordView(view) && <Records user={user} view={view} yearId={activeYear?.id} onChange={() => setRevision((value) => value + 1)} />}
            {view === 'releases' && <Requests />}
            {view === 'audit' && <ReleaseAudit />}
            {(view === 'calendar' || view === 'tasks') && <Planner view={view} />}
          </Suspense>
        </div>
      </main>
      <AskRapid key={user.id} role={user.role} />
    </div>
  )
}

export default function App() {
  const [view, setView] = useState(currentView)
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(hasSession)
  const [error, setError] = useState('')

  const isStaffNavigation = useEffectEvent((nextView: View) => (
    !!user && view !== 'request' && nextView !== 'request' &&
    accessibleStaffView(view, user) !== accessibleStaffView(nextView, user)
  ))

  useEffect(() => {
    let activeTransition: ViewTransition | undefined
    let navigationId = 0

    function syncView() {
      const nextView = currentView()
      const id = ++navigationId
      activeTransition?.skipTransition()

      if (!isStaffNavigation(nextView)) {
        setView(nextView)
        return
      }

      function commitView() {
        // A skipped transition can still call its update after a newer navigation.
        if (id !== navigationId) return
        const main = document.getElementById('main')
        const focused = document.activeElement
        const moveFocus = focused === document.body || main?.contains(focused) || !focused?.getClientRects().length
        flushSync(() => setView(nextView))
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

  if (view === 'request') return <Entry key="request" request onLogin={setUser} initialError="" />
  if (loading) return <div className="app-loading" role="status"><Brand /><p>Opening your workspace…</p></div>
  if (!user) return <Entry key="login" request={false} onLogin={setUser} initialError={error} />
  return <StaffDesk user={user} view={accessibleStaffView(view, user)} onLogout={() => { setSession(null); setUser(null); setError(''); window.location.hash = '#/overview' }} />
}
