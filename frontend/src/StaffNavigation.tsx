import { CalendarDays, ClipboardList, FileSpreadsheet, FileStack, FolderOpen, GraduationCap, House, ListChecks, School, UsersRound } from 'lucide-react'
import type { User } from './api'

export const staffTitles = {
  overview: 'Dashboard',
  records: 'Student Masterlist',
  setup: 'School Data Management',
  advisers: 'Grade Level Advisers',
  promotion: 'Promotion & Sectioning',
  grades: 'Grade Management',
  forms: 'DepEd Forms',
  monitoring: 'Student Record Monitoring',
  releases: 'SF10 Requests & Releases',
  audit: 'Reports & Audit',
  calendar: 'My Calendar',
  tasks: 'Task Board',
}

export type StaffView = keyof typeof staffTitles
type StaffLink = { view: StaffView; icon: typeof School; label?: string }

const adviserLinks: StaffLink[] = [
  { view: 'records', icon: FolderOpen, label: 'Class & Student Management' },
  { view: 'grades', icon: FileSpreadsheet },
  { view: 'forms', icon: FileStack, label: 'DepEd Form Generation' },
  { view: 'monitoring', icon: ListChecks },
]

const registrarLinks: StaffLink[] = [
  { view: 'overview', icon: House },
  { view: 'releases', icon: FileStack },
  { view: 'audit', icon: ClipboardList },
]

const registrarGroups: { id: string; title: string; links: StaffLink[] }[] = [
  { id: 'nav-management', title: 'School & Student Management', links: [
    { view: 'setup', icon: School },
    { view: 'advisers', icon: UsersRound },
    { view: 'records', icon: FolderOpen },
    { view: 'promotion', icon: GraduationCap },
  ] },
  { id: 'nav-academic', title: 'Academic Records', links: [
    { view: 'grades', icon: FileSpreadsheet },
    { view: 'forms', icon: FileStack },
  ] },
  { id: 'nav-planner', title: 'My Workspace', links: [
    { view: 'calendar', icon: CalendarDays },
    { view: 'tasks', icon: ListChecks },
  ] },
]

export function accessibleStaffView(view: StaffView, role: User['role']): StaffView {
  if (role === 'adviser' && view !== 'overview' && !adviserLinks.some(link => link.view === view)) return 'records'
  return view
}

export function StaffNavigation({ role, view, onNavigate }: { role: User['role']; view: StaffView; onNavigate: () => void }) {
  function renderLinks(links: StaffLink[]) {
    return links.map(({ icon: Icon, view: target, label }) => (
      <a key={target} href={`#/${target}`} aria-current={view === target ? 'page' : undefined}>
        <Icon size={16} aria-hidden="true" /><span>{label ?? staffTitles[target]}</span>
      </a>
    ))
  }

  return <nav aria-label="Staff workspace" onClick={onNavigate}>
    <div className="nav-standalone">{renderLinks(role === 'adviser' ? adviserLinks : registrarLinks)}</div>
    {role === 'registrar' && registrarGroups.map(({ id, title, links }) => (
      <div key={id} className="nav-group" role="group" aria-labelledby={id}>
        <p className="nav-caption" id={id}>{title}</p>
        {renderLinks(links)}
      </div>
    ))}
  </nav>
}
