import { lazy, Suspense, type ReactNode } from 'react'
import { ArrowRight, ArrowUpRight, CalendarDays, ClipboardCheck, FileSpreadsheet, FileStack, FolderOpen, GraduationCap, School } from 'lucide-react'
import { academicRecordLink } from './academicNavigation'
import type { User } from './api'
import { LoadingStatus } from './components/LoadingStatus'
import { Dropdown } from './components/Pickers'
import type { Year } from './Records'
import { Requests } from './Requests'
import { useRemote } from './useRemote'

const PlannerPreview = lazy(() => import('./Planner').then(module => ({ default: module.PlannerPreview })))
type Section = { id: number; name: string; grade_level: number }

export function Overview({ user, year, years, yearsLoading, onSelectYear }: {
  user: User; year?: Year; years: Year[]; yearsLoading: boolean; onSelectYear: (yearId: number) => void
}) {
  const adviser = user.role === 'adviser'
  const recordsYearId = adviser ? year?.id : undefined
  const date = new Intl.DateTimeFormat('en-PH', {
    weekday: 'long', month: 'long', day: 'numeric', timeZone: 'Asia/Manila',
  }).format(new Date())

  return <>
    <section className="welcome-panel">
      <div className="welcome-copy">
        <p className="eyebrow">{date}</p>
        <h2>Welcome, {user.name.split(/\s+/)[0]}<span>.</span></h2>
        {adviser ? <fieldset className="welcome-year-picker">
          <legend aria-hidden="true">A.Y.</legend>
          <Dropdown aria-label="Academic year" value={year?.id} disabled={!years.length}
            placeholder={yearsLoading ? 'Loading academic years…' : 'No academic years available'}
            options={years.map(option => ({ value: option.id, label: option.name }))}
            onChange={value => { if (value) onSelectYear(Number(value)) }} />
        </fieldset>
          : <>
            {year ? <p className="welcome-academic-year">Academic year {year.name}</p>
              : <p className="welcome-empty-copy">Create a school year to start organizing sections and student records.</p>}
            <a className="button primary" href="#/setup">{year ? "Manage this school year's data" : 'Set up school year'} <ArrowRight size={16} aria-hidden="true" /></a>
          </>}
      </div>
      <div className="welcome-art" aria-hidden="true">
        <div className="orbit" /><div className="orbit orbit-small" />
        <span className="art-tile art-calendar"><CalendarDays size={26} /></span>
        <span className="art-tile art-file"><FileStack size={42} /></span>
        <span className="art-tile art-check"><ClipboardCheck size={22} /></span>
        <span className="art-sparkle">✦</span>
      </div>
    </section>
    <nav className="dashboard-stats" aria-label="Dashboard shortcuts">
      <QuickTile icon={<FolderOpen size={19} />} tone="lavender" title="Student masterlist" description="Learner records and class lists" href={academicRecordLink('records', recordsYearId)} />
      <QuickTile icon={<FileStack size={19} />} tone="peach" title="Access DepEd forms" description="School forms and reports" href={academicRecordLink('forms', recordsYearId)} />
      {adviser
        ? <QuickTile icon={<FileSpreadsheet size={19} />} tone="mint" title="Grade Management" description="Review learner grades and attendance" href={academicRecordLink('grades', recordsYearId)} />
        : <QuickTile icon={<GraduationCap size={19} />} tone="mint" title="Promotion & Sectioning" description="Review final grades and assign next-year sections" href="#/promotion" />}
    </nav>
    <div className="dashboard-panels">
      {adviser ? <AdviserClasses year={year} yearsLoading={yearsLoading} /> : <Requests dashboard />}
      <Suspense fallback={<LoadingStatus className="panel">Loading planner…</LoadingStatus>}>
        <PlannerPreview />
      </Suspense>
    </div>
  </>
}

function AdviserClasses({ year, yearsLoading }: { year?: Year; yearsLoading: boolean }) {
  const classes = useRemote<Section[]>(year ? `/sections?year_id=${year.id}` : undefined)
  let content: ReactNode
  if (classes.error) {
    content = <p className="notice error" role="alert">{classes.error} <button type="button" className="button text" onClick={classes.refresh}>Retry</button></p>
  } else if (yearsLoading || (classes.busy && !classes.data)) {
    content = <LoadingStatus>{yearsLoading ? 'Loading academic years…' : 'Loading class sections…'}</LoadingStatus>
  } else if (classes.data?.length) {
    content = <ul className="dashboard-list">
      {classes.data.map(section => <li key={section.id}>
        <a className="dashboard-section-link" href={academicRecordLink('records', year?.id, section.id)}>
          <span className="tile-icon lavender"><School size={17} aria-hidden="true" /></span>
          <strong className="dashboard-list-copy">Grade {section.grade_level} · {section.name}</strong>
        </a>
      </li>)}
    </ul>
  } else {
    content = <div className="empty-state"><School size={24} aria-hidden="true" /><h3>{year ? 'No assigned classes for this year' : 'No academic year available'}</h3></div>
  }
  return <section className="panel dashboard-activity">
    <div className="panel-heading">
      <div><h2>My class sections</h2></div>
      {/* {year && <a className="button text" href={academicRecordLink('records', year.id)}>Open records <ArrowUpRight size={15} aria-hidden="true" /></a>} */}
    </div>
    {content}
  </section>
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
