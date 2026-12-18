import { lazy, Suspense, useEffect, useEffectEvent, useState, type FormEvent } from 'react'
import { flushSync } from 'react-dom'
import { ArrowRight, ArrowUpRight, ChevronUp, LogOut, Menu, PanelLeftClose } from 'lucide-react'
import { academicRecordSelection } from './academicNavigation'
import { api, hasSession, setSession, staffRoleLabels, usesCognito, type LoginResult, type User } from './api'
import schoolSeal from './assets/pnhs-seal.png'
import smartMark from './assets/smart-mark.svg'
import { AskSmart } from './components/AskSmart'
import { EntryLayout } from './components/EntryLayout'
import { LoadingStatus } from './components/LoadingStatus'
import { PasswordField } from './components/PasswordField'
import { ThemeToggle } from './components/ThemeToggle'
import { Overview } from './Overview'
import type { Year } from './Records'
import { IntakeForm, ReleaseAudit, Requests, RequestStatusDialog } from './Requests'
import { accessibleStaffView, StaffNavigation, staffTitles, type StaffView } from './StaffNavigation'
import { useRemote } from './useRemote'

const Planner = lazy(() => import('./Planner').then(module => ({ default: module.Planner })))
const Records = lazy(() => import('./Records').then(module => ({ default: module.Records })))
const StaffDirectory = lazy(() => import('./StaffDirectory').then(module => ({ default: module.StaffDirectory })))
const CognitoWorkspace = lazy(() => import('./components/CognitoPilot'))

type PublicView = 'request' | 'request-status'
type View = StaffView | PublicView
const titles: Record<View, string> = {
  ...staffTitles,
  request: 'Request an SF10',
  'request-status': 'Check request status',
}

const recordViews = ['setup', 'records', 'promotion', 'grades', 'forms', 'monitoring'] as const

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

type EntryProps = { view: PublicView | 'login'; onLogin?: (user: User) => void; initialError: string }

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
      onLogin?.(result.user)
    } catch (issue) { setError((issue as Error).message) } finally { setBusy(false) }
  }

  return (
    <>
      <section className="entry-form panel">
        {view === 'request' ? <IntakeForm /> : usesCognito ? <>
          <h2>Check request status</h2>
          <p className="muted">Use your reference number to check the progress of a request.</p>
        </> : <>
          <h2>Sign in</h2>
          <p className="muted">Enter the credentials provided by the school administration.</p>
          <form className="login-form" onSubmit={login}>
            <label>Email address<input name="email" type="email" autoComplete="username" required /></label>
            <PasswordField label="Password" name="password" autoComplete="current-password" maxLength={128} />
            {error && <p className="notice error" role="alert">{error}</p>}
            <button className="button primary" disabled={busy} aria-busy={busy}>{busy ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} aria-hidden="true" /></button>
          </form>
        </>}
        <nav className="entry-footer" aria-label="SF10 requests">
          {view === 'request' || (usesCognito && view === 'request-status')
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

function StaffDesk({ user, view: requestedView, query, onLogout }: {
  user: User
  view: StaffView
  query: string
  onLogout: () => void | Promise<void>
}) {
  const view = accessibleStaffView(requestedView, user.role)
  const [error, setError] = useState('')
  const [menu, setMenu] = useState(false)
  const [adviserYearId, setAdviserYearId] = useState<number>()
  const schoolYears = useRemote<Year[]>('/years')
  const years = schoolYears.data ?? []
  const activeYear = years.find(year => year.active)
  const adviser = user.role === 'adviser'
  const adviserYear = adviser ? years.find(year => year.id === adviserYearId) ?? activeYear ?? years[0] : undefined
  const recordSelection = adviser ? academicRecordSelection(query) : undefined
  const recordYearId = recordSelection?.yearId ?? adviserYear?.id
  const role = staffRoleLabels[user.role]
  const initials = user.name.split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()

  async function logout() {
    try {
      if (!usesCognito) await api('/auth/logout', { method: 'POST' })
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
        <StaffNavigation role={user.role} view={view} onNavigate={() => setMenu(false)} />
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
        {(view === 'overview' || view === 'advisers') && schoolYears.error && <div className="notice error" role="alert">
          {schoolYears.error} <button type="button" className="button text" onClick={schoolYears.refresh}>Retry</button>
        </div>}
        <div className="workspace-view" key={view}>
          <Suspense fallback={<LoadingStatus>Loading workspace…</LoadingStatus>}>
            {view === 'overview' && <Overview user={user} year={adviser ? adviserYear : activeYear} years={years}
              yearsLoading={schoolYears.busy && !schoolYears.data} onSelectYear={setAdviserYearId} />}
            {isRecordView(view) && <Records key={`${recordSelection?.yearId ?? ''}:${recordSelection?.sectionId ?? ''}`}
              user={user} view={view} schoolYears={schoolYears} preferredYearId={recordYearId} preferredSectionId={recordSelection?.sectionId} />}
            {view === 'advisers' && user.role === 'registrar' && <StaffDirectory years={years} currentUserId={user.id} />}
            {view === 'releases' && <Requests key={query} initialQuery={query} />}
            {view === 'audit' && <ReleaseAudit />}
            {(view === 'calendar' || view === 'tasks') && <Planner view={view} />}
          </Suspense>
        </div>
      </main>
      <AskSmart key={user.id} role={user.role} />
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
    accessibleStaffView(view, user.role) !== accessibleStaffView(nextView, user.role)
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
  if (loading) return <LoadingStatus className="app-loading"><Brand /><p>Opening your workspace…</p></LoadingStatus>
  if (!user) return <Entry view="login" onLogin={setUser} initialError={error} />
  return <StaffDesk user={user} view={view} query={query} onLogout={() => { setSession(null); setUser(null); setError(''); window.location.hash = '#/overview' }} />
}

function CognitoSchoolApp() {
  const [{ view, query }, setRoute] = useState(currentRoute)
  useEffect(() => {
    function syncView() { setRoute(currentRoute()) }
    window.addEventListener('hashchange', syncView)
    return () => window.removeEventListener('hashchange', syncView)
  }, [])
  if (!isStaffView(view)) return <Entry view={view} initialError="" />
  return <CognitoWorkspace>{(user, onLogout) => (
    <StaffDesk user={user} view={view} query={query} onLogout={onLogout} />
  )}</CognitoWorkspace>
}

export default function App() {
  if (!usesCognito) return <SchoolApp />
  return (
    <Suspense fallback={<LoadingStatus className="app-loading"><Brand /><p>Opening school sign-in…</p></LoadingStatus>}>
      <CognitoSchoolApp />
    </Suspense>
  )
}
