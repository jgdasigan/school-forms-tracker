import { CalendarDays, ClipboardList, FileSpreadsheet, FileStack, FolderOpen, GraduationCap, House, LayoutTemplate, ListChecks, School, UsersRound } from 'lucide-react'
import type { User } from './api'

export const staffTitles = {
  overview: 'Dashboard',
  records: 'Student Masterlist',
  setup: 'School Data Management',
  advisers: 'Grade Level Advisers',
  promotion: 'Promotion & Sectioning',
  grades: 'Grade Management',
  'form-templates': 'DepEd Forms Templates',
  forms: 'DepEd Forms',
  monitoring: 'Student Record Monitoring',
  releases: 'SF10 Requests & Releases',
  audit: 'Reports & Audit',
  calendar: 'My Calendar',
  tasks: 'Task Board',
}

export type StaffView = keyof typeof staffTitles
type StaffLink = { view: StaffView; icon: typeof School; label?: string }
type StaffGroup = { id: string; title: string; links: StaffLink[] }

const workspaceLinks: StaffLink[] = [
  { view: 'overview', icon: House },
  { view: 'calendar', icon: CalendarDays },
  { view: 'tasks', icon: ListChecks },
]

const adviserGroups: StaffGroup[] = [
  { id: 'nav-student-records', title: 'Student Management', links: [
    { view: 'records', icon: FolderOpen },
    { view: 'grades', icon: FileSpreadsheet },
    { view: 'promotion', icon: GraduationCap },
  ] },
  { id: 'nav-forms-management', title: 'Forms Management', links: [
    { view: 'form-templates', icon: LayoutTemplate },
    { view: 'forms', icon: FileStack, label: 'DepEd Form Generation' },
  ] },
]

const registrarGroups: StaffGroup[] = [
  { id: 'nav-management', title: 'School & Student Management', links: [
    { view: 'setup', icon: School },
    { view: 'advisers', icon: UsersRound },
    { view: 'records', icon: FolderOpen },
    { view: 'promotion', icon: GraduationCap },
  ] },
  { id: 'nav-academic', title: 'Academic Records', links: [
    { view: 'grades', icon: FileSpreadsheet },
    { view: 'forms', icon: FileStack },
    { view: 'releases', icon: FileStack },
    { view: 'audit', icon: ClipboardList },
  ] },
]

export function accessibleStaffView(view: StaffView, role: User['role']): StaffView {
  if (role !== 'adviser') return view === 'form-templates' ? 'setup' : view
  if (view === 'monitoring') return 'promotion'
  const allowed = workspaceLinks.some(link => link.view === view) ||
    adviserGroups.some(group => group.links.some(link => link.view === view))
  return allowed ? view : 'records'
}

export function StaffNavigation({ role, view, onNavigate }: { role: User['role']; view: StaffView; onNavigate: () => void }) {
  function renderLinks(links: StaffLink[]) {
    return links.map(({ icon: Icon, view: target, label }) => (
      <a key={target} href={`#/${target}`} aria-current={view === target ? 'page' : undefined}>
        <Icon size={16} aria-hidden="true" /><span>{label ?? staffTitles[target]}</span>
      </a>
    ))
  }

  const groups = role === 'adviser' ? adviserGroups : registrarGroups
  return <nav aria-label="Staff workspace" onClick={onNavigate}>
    <div className="nav-standalone">{renderLinks(workspaceLinks)}</div>
    {groups.map(({ id, title, links }) => (
      <div key={id} className="nav-group" role="group" aria-labelledby={id}>
        <p className="nav-caption" id={id}>{title}</p>
        {renderLinks(links)}
      </div>
    ))}
  </nav>
}
