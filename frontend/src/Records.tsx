import { lazy, Suspense, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  ArrowDownToLine, ArrowRight, ArrowUpRight, BookOpen, CalendarDays, CheckCircle2, ChevronLeft, ChevronRight,
  CircleAlert, ClipboardList, Eye, FileSpreadsheet, GraduationCap, ListChecks,
  LockKeyhole, Maximize2, Pencil, Plus, Search, Settings2, Upload, UserRoundPlus, UsersRound, X,
} from 'lucide-react'
import { ApiError, api, apiBlob, download, downloadBlob, staffRoleLabels, usesCognito, type User } from './api'
import { FileDropzone, UploadFileCard, type FileUploadState } from './components/FileDropzone'
import { FilePreview, FilePreviewModal } from './components/FilePreviewModal'
import { LearnerMatchIndicator } from './components/LearnerMatchIndicator'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown, SearchableDropdown } from './components/Pickers'
import type { UploadProgressHandler } from './fileUpload'
import { sf10ReviewTarget } from './sf10Review'
import { invitationSentMessage } from './staffDirectoryData'
import { useRemote, type RemoteResource } from './useRemote'
import './records.css'

type RosterView = 'records' | 'promotion' | 'grades' | 'monitoring'
type View = RosterView | 'setup' | 'forms'
export type Year = { id: number; name: string; active: boolean; start_year: number }
type Section = { id: number; year_id: number; grade_level: number; name: string; adviser_id?: User['id'] | null }
type Student = { id: number; lrn: string; full_name: string; status: string; locked: boolean; start_term: number }
type FinalGrade = { subject: string; grade: number }
type Grade = FinalGrade & { term: number }
type AttendanceTotals = { school_days: number; days_present: number | null; days_absent: number | null }
type Attendance = { term: number; school_days: number; days_present: number; days_absent: number }
type WorkbookAttendance = Omit<Attendance, 'term'> & { month: number }
type MonthlyAttendance = AttendanceTotals & { month: number; term: number }
type StudentDetail = Student & {
  student?: { sex: string | null; birth_date: string | null; age?: number | null }
  section: Section
  year: Year
  grades: Grade[]
  attendance: Attendance[]
  monthly_attendance: MonthlyAttendance[]
  workbook_attendance?: WorkbookAttendance[]
  attendance_totals: AttendanceTotals
  attendance_by_month: Partial<Record<number, { school_days: number; days_present?: number | null; days_absent?: number | null }>>
  attendance_by_term: Partial<Record<number, AttendanceTotals>>
  default_school_days_by_month: Partial<Record<number, number>>
  finals: FinalGrade[]
  provisional_finals?: FinalGrade[]
  general_average: number | null
  promotion_eligible: boolean | null
}
type GradeDraft = { id: number; subject: string; grade: string; fixed?: boolean }
type Notice = { kind: 'success' | 'error'; message: string; details?: string[]; more?: string }
type FormType = 'sf9' | 'sf10'
type TemplateType = 'sf1' | FormType

const sectionChoices = (sections: Section[]) => sections.map(({ id, grade_level, name }) => ({ value: id, label: `Grade ${grade_level} – ${name}` }))
const workbookSectionChoice = { value: 'workbook', label: 'From workbook' }

function SectionPicker({ sections, value, onChange, loading = false, includeWorkbook = false, searchable = false, disabled = false }: {
  sections: Section[]; value?: string | number; onChange: (value: string) => void
  loading?: boolean; includeWorkbook?: boolean; searchable?: boolean; disabled?: boolean
}) {
  const choices = sectionChoices(sections)
  const props = {
    className: 'rr-section-picker',
    label: <><UsersRound size={16} aria-hidden="true" /> Grade level &amp; section</>,
    value: value ?? '',
    onChange,
    disabled: disabled || !sections.length,
    placeholder: loading ? 'Loading sections…' : sections.length ? 'Search grade or section' : 'No sections available',
    options: includeWorkbook ? [...choices, workbookSectionChoice] : choices,
  }
  return searchable ? <SearchableDropdown {...props} /> : <Dropdown {...props} animateSelection />
}

const terms = [1, 2, 3]
const birthDateFormat = new Intl.DateTimeFormat('en-PH', { dateStyle: 'long', timeZone: 'UTC' })
const monthFormat = new Intl.DateTimeFormat('en-PH', { month: 'long', timeZone: 'UTC' })
const months = Array.from({ length: 12 }, (_, index) => ({
  month: index + 1, name: monthFormat.format(new Date(Date.UTC(2026, index, 1))),
}))
const schoolYearMonths = [...months.slice(5), ...months.slice(0, 5)]
const gradeLevels = [7, 8, 9, 10]
const subjects = [
  'Filipino', 'English', 'Mathematics', 'Science', 'Araling Panlipunan',
  'Values Education', 'MAPEH', 'Technology and Livelihood Education',
]
const formTypes: FormType[] = ['sf9', 'sf10']
const statusNames: Record<string, string> = {
  enrolled: 'Enrolled', active: 'Enrolled', pending: 'Pending review', incomplete: 'Incomplete',
  promoted: 'Promoted', retained: 'Retained', completed: 'Completed', graduated: 'Completed',
  transferred: 'Transferred',
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

function isAttendanceImportError(error: unknown) {
  return error instanceof ApiError && error.detail != null && typeof error.detail === 'object'
    && 'code' in error.detail && error.detail.code === 'invalid_workbook_attendance'
}

function failure(error: unknown): Notice {
  if (error instanceof ApiError && error.detail && typeof error.detail === 'object' && 'errors' in error.detail) {
    const report = error.detail as { message?: string; error_count?: number; errors: { row: number; field: string; message: string; sheet?: string; cell?: string }[] }
    if (Array.isArray(report.errors) && report.errors.every((issue) => issue && typeof issue.row === 'number')) {
      const details = report.errors.map(({ row, field, message, sheet, cell }) => {
        const location = cell ? `Cell ${cell}` : `Row ${row}`
        const label = field === 'lrn' ? 'LRN' : field.replaceAll('_', ' ')
        return `${sheet ? `${sheet} · ` : ''}${location} · ${label}: ${message}`
      })
      const count = report.error_count ?? details.length
      if (isAttendanceImportError(error)) {
        return {
          kind: 'error',
          message: report.message ?? 'Attendance needs corrections before import.',
          details: details.slice(0, 5),
          more: count > 5 ? `Show examples (${count} issues found)` : `Show ${count === 1 ? 'the affected cell' : 'affected cells'}`,
        }
      }
      const unlisted = count - details.length
      if (unlisted > 0) details.push(`${unlisted} additional errors were not listed.`)
      return { kind: 'error', message: report.message ?? 'The workbook could not be imported.', details }
    }
  }
  return { kind: 'error', message: errorText(error) }
}

function fileBody(file: File) {
  const body = new FormData()
  body.append('file', file)
  return body
}

function jsonBody(method: 'POST' | 'PUT', payload: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }
}

function useAction() {
  const inFlight = useRef(false)
  const [notice, setNotice] = useState<Notice>()
  const [pending, setPending] = useState<string>()
  const [upload, setUpload] = useState<FileUploadState & { retry: () => void }>()
  function clearNotice() {
    setNotice(undefined)
    setUpload(undefined)
  }
  async function run(label: string, operation: () => Promise<Notice | void>) {
    if (inFlight.current) return
    inFlight.current = true
    clearNotice()
    setPending(label)
    let outcome: FileUploadState['outcome'] = 'complete'
    try {
      const result = await operation()
      if (result?.kind === 'error') outcome = 'failed'
      if (result) setNotice(result)
    } catch (error) {
      outcome = 'failed'
      setNotice(failure(error))
    } finally {
      inFlight.current = false
      setPending(undefined)
      setUpload(current => current && { ...current, outcome })
    }
  }
  function runUpload(file: File, label: string, processing: string, operation: (onProgress: UploadProgressHandler) => Promise<Notice | void>) {
    return run(label, () => {
      const retry = () => { void runUpload(file, label, processing, operation) }
      const onProgress: UploadProgressHandler = progress => setUpload({ file, progress, processing, retry })
      onProgress({ phase: 'preparing' })
      return operation(onProgress)
    })
  }
  return { notice, pending, upload, run, runUpload, setNotice, clearNotice }
}

function successful(message: string): Notice { return { kind: 'success', message } }

function NoticeBox({ notice }: { notice?: Notice }) {
  if (!notice) return null
  const Icon = notice.kind === 'error' ? CircleAlert : CheckCircle2
  const details = notice.details?.length ? <ul>{notice.details.map((message, index) => <li key={`${index}-${message}`}>{message}</li>)}</ul> : null
  return (
    <div className={`rr-notice rr-notice--${notice.kind}`} role={notice.kind === 'error' ? 'alert' : 'status'}>
      <Icon aria-hidden="true" size={18} />
      <div>
        <strong>{notice.message}</strong>
        {details && (notice.more ? <details className="rr-notice-details"><summary>{notice.more}</summary>{details}</details> : details)}
      </div>
    </div>
  )
}

function RemoteStatus({ busy, error, onRetry }: { busy: boolean; error?: string; onRetry: () => void }) {
  if (error) return (
    <div className="rr-retry">
      <NoticeBox notice={{ kind: 'error', message: error }} />
      <button className="rr-button rr-button--secondary" type="button" onClick={onRetry}>Retry</button>
    </div>
  )
  return busy ? <LoadingStatus>Loading…</LoadingStatus> : null
}

function Panel({ title, description, icon, children, hideHeading = false, headingAside, className }: {
  title: string; description?: string; icon: ReactNode; children: ReactNode; hideHeading?: boolean
  headingAside?: ReactNode; className?: string
}) {
  return (
    <section className={className ? `panel rr-panel ${className}` : 'panel rr-panel'} aria-label={hideHeading ? title : undefined}>
      {!hideHeading && <div className="rr-panel-heading">
        <span className="rr-panel-icon">{icon}</span>
        <div className="rr-heading-copy"><h2>{title}</h2>{description && <p>{description}</p>}</div>
        {headingAside && <div className="rr-heading-aside">{headingAside}</div>}
      </div>}
      {children}
    </section>
  )
}

function Empty({ title, children, standalone = false }: { title: string; children: ReactNode; standalone?: boolean }) {
  return (
    <div className={standalone ? 'panel rr-empty' : 'rr-empty'}>
      <span className="rr-panel-icon"><ClipboardList size={22} aria-hidden="true" /></span>
      <strong>{title}</strong>
      <p>{children}</p>
    </div>
  )
}

function WorkbookDropzone({ label, action, disabled, compact, includeSf1, onFile }: {
  label: string; action: SetupAction; disabled?: boolean; compact?: boolean; includeSf1?: boolean; onFile: (file: File) => void
}) {
  const { upload, pending } = action
  return <FileDropzone label={label} accept={includeSf1 ? '.xlsx,.xls' : '.xlsx'}
    formats={`${includeSf1 ? 'Excel (.xlsx) or SF1 (.xls)' : 'Excel (.xlsx)'} · Up to 5 MB`} compact={compact}
    disabled={disabled || Boolean(pending)} selectImmediately upload={upload} retry={upload?.retry}
    onFile={file => { if (file) onFile(file) }} />
}

function studentStatusLabel(status?: string | null) {
  return status == null ? 'Enrolled' : statusNames[status.toLowerCase()] ?? status
}

function StudentStatus({ student }: { student: Student }) {
  const status = student.status?.toLowerCase()
  return (
    <span className="rr-student-status">
      <span className={`rr-badge ${status === 'retained' || status === 'incomplete' ? 'rr-badge--orange' : ''}`}>
        {studentStatusLabel(student.status)}
      </span>
      {student.locked && <span className="rr-badge rr-badge--neutral"><LockKeyhole size={12} aria-hidden="true" /> Locked</span>}
    </span>
  )
}

const studentPageSize = 11

function studentPageTop(viewport: HTMLDivElement, table: HTMLTableElement, page: number) {
  const row = table.tBodies[0]?.rows[page * studentPageSize]
  if (!row) return 0
  return Math.max(0, viewport.scrollTop + row.getBoundingClientRect().top
    - viewport.getBoundingClientRect().top - (table.tHead?.offsetHeight ?? 0))
}

function StudentList({ students, selected, onSelect, view, paginate }: {
  students: Student[]; selected?: number; onSelect: (id: number) => void; view: RosterView; paginate: boolean
}) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const tableViewport = useRef<HTMLDivElement>(null)
  const studentTable = useRef<HTMLTableElement>(null)
  const showLrnColumn = selected == null && view !== 'monitoring'
  const search = query.trim().toLowerCase()
  const filtered = students.filter((student) =>
    student.full_name.toLowerCase().includes(search) || String(student.lrn).includes(search),
  )
  const pageCount = Math.max(1, Math.ceil(filtered.length / studentPageSize))
  const currentPage = Math.min(page, pageCount - 1)
  const offset = currentPage * studentPageSize

  useEffect(() => { tableViewport.current?.scrollTo(0, 0) }, [search])

  useEffect(() => {
    const viewport = tableViewport.current
    const table = studentTable.current
    if (!paginate || !viewport || !table) return
    function fitPage() {
      if (!viewport || !table) return
      const lastRow = table.tBodies[0]?.rows[Math.min(studentPageSize, filtered.length) - 1]
      if (lastRow) {
        const height = Math.ceil(lastRow.getBoundingClientRect().bottom - table.getBoundingClientRect().top)
        viewport.style.setProperty('--rr-student-page-height', `${height}px`)
      }
    }
    fitPage()
    const observer = new ResizeObserver(fitPage)
    observer.observe(table)
    return () => observer.disconnect()
  }, [paginate, search, filtered.length])

  function syncPage() {
    const viewport = tableViewport.current
    const table = studentTable.current
    if (!viewport || !table) return
    const { scrollTop, scrollHeight, clientHeight } = viewport
    if (scrollTop < 1) return setPage(0)
    if (scrollTop + clientHeight >= scrollHeight - 1) return setPage(pageCount - 1)
    let active = 0
    while (active + 1 < pageCount && studentPageTop(viewport, table, active + 1) <= scrollTop + 1) active++
    setPage(active)
  }

  function goToPage(next: number) {
    const viewport = tableViewport.current
    const table = studentTable.current
    if (!viewport || !table) return
    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    viewport.scrollTo({ top: studentPageTop(viewport, table, next), behavior: smooth ? 'smooth' : 'auto' })
  }

  if (!students.length) return <Empty title="No learners in this section">Upload a masterlist in <a className="rr-inline-link" href="#/setup">School Year &amp; Class Setup</a> to add learners.</Empty>
  return (
    <>
      <label className="rr-search">
        <Search size={17} aria-hidden="true" />
        <input type="search" aria-label="Search learners by name or LRN" placeholder="Search by name or LRN" value={query}
          onChange={(event) => { setQuery(event.target.value); setPage(0) }} />
      </label>
      {filtered.length ? (
        <div className={`rr-table-scroll${paginate ? ' rr-paginated-table' : ''}`} ref={paginate ? tableViewport : undefined}
          role={paginate ? 'region' : undefined} aria-label={paginate ? 'Student table' : undefined}
          tabIndex={paginate ? 0 : undefined} onScroll={paginate ? syncPage : undefined}>
          <table className="rr-table" ref={paginate ? studentTable : undefined}>
            <thead><tr>
              <th scope="col">Learner</th>
              {showLrnColumn && <th scope="col">LRN</th>}
              <th scope="col">Status</th>
              <th scope="col">Action</th>
            </tr></thead>
            <tbody>{filtered.map((student) => (
                <tr key={student.id} data-selected={selected === student.id}>
                  <td><strong>{student.full_name}</strong>
                    {!showLrnColumn && <small>LRN {student.lrn}</small>}
                    {student.start_term > 1 && <small className="rr-flag">Enrolled from Term {student.start_term}</small>}
                  </td>
                  {showLrnColumn && <td className="rr-student-lrn">{student.lrn}</td>}
                  <td><StudentStatus student={student} /></td>
                  <td><button className="rr-button rr-button--text" type="button" aria-expanded={selected === student.id} onClick={() => onSelect(student.id)}>
                    {view === 'promotion' ? 'Review' : 'Open record'}<ChevronRight size={16} aria-hidden="true" />
                  </button></td>
                </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <Empty title="No matching learners">Try another name or LRN.</Empty>}
      {paginate && pageCount > 1 && <nav className="rr-student-pagination" aria-label="Student table pagination">
        <span role="status">{offset + 1}–{Math.min(offset + studentPageSize, filtered.length)} of {filtered.length}</span>
        <div className="rr-page-controls">
          <button type="button" className="icon-button" aria-label="Previous page" disabled={currentPage === 0}
            onClick={() => goToPage(currentPage - 1)}><ChevronLeft size={16} aria-hidden="true" /></button>
          <span>Page {currentPage + 1} of {pageCount}</span>
          <button type="button" className="icon-button" aria-label="Next page" disabled={currentPage === pageCount - 1}
            onClick={() => goToPage(currentPage + 1)}><ChevronRight size={16} aria-hidden="true" /></button>
        </div>
      </nav>}
    </>
  )
}

type WorkbookFollowup = {
  file: File; sectionId: number; terms: number[]; attendanceAvailable: boolean
  masterlistNotice: Notice; gradesSaved?: boolean; attendanceSaved?: boolean
}

function MasterlistActions({ section, workbookYear, onSection, onWorkbookContents, refresh, refreshSections, action }: {
  section?: Section; workbookYear?: Year; onSection: (id: number) => void
  onWorkbookContents: (workbook: WorkbookFollowup) => void; refresh: () => void; refreshSections: () => void; action: SetupAction
}) {
  const sectionPath = section && `/sections/${section.id}`
  const uploadPath = workbookYear ? `/years/${workbookYear.id}/masterlist` : sectionPath && `${sectionPath}/masterlist`
  return (
    <WorkbookDropzone label="Upload masterlist" action={action} disabled={!uploadPath} includeSf1 onFile={file => {
      if (!uploadPath) return
      void action.runUpload(file, 'importing', 'Importing masterlist…', async onUploadProgress => {
        const result = await api<{
          created: number; unchanged: number; profiles_updated?: number; section?: Section
          section_created?: boolean; grade_terms?: number[]; attendance_available?: boolean
        }>(`${uploadPath}?detect_grades=true`, { method: 'POST', body: fileBody(file), onUploadProgress })
        if (result.section) onSection(result.section.id)
        if (result.section_created || (result.section && result.section.id !== section?.id)) refreshSections()
        refresh()
        const sectionId = result.section?.id ?? section?.id
        const destination = result.section ? `${result.section_created ? 'Created' : 'Used'} Grade ${result.section.grade_level} · ${result.section.name}. ` : ''
        const notice = successful(`${destination}Masterlist imported: ${result.created} added, ${result.unchanged} unchanged.${result.profiles_updated ? ` ${result.profiles_updated} learner profiles updated.` : ''}`)
        if (sectionId !== undefined && (result.grade_terms?.length || result.attendance_available)) {
          onWorkbookContents({
            file, sectionId, terms: result.grade_terms ?? [], attendanceAvailable: Boolean(result.attendance_available), masterlistNotice: notice,
          })
        }
        return notice
      })
    }} />
  )
}

const rosterHeadings = {
  records: {
    title: 'Student Masterlist',
    description: 'Choose a school year and class to browse the masterlist and open individual learner records.',
  },
  promotion: {
    title: 'Promotion & Sectioning',
    description: 'Review final grades, attendance, and placement decisions.',
  },
  grades: {
    title: 'Grade Management',
    description: 'Choose a class and term to review or edit learner grades and attendance.',
  },
  monitoring: {
    title: 'Student Record Monitoring',
    description: 'Review learner grades, term submissions, and attendance for your assigned classes.',
  },
} satisfies Record<RosterView, { title: string; description: string }>

function RosterHeading({ view }: { view: RosterView }) {
  const { title, description } = rosterHeadings[view]
  return <header className="panel-heading"><div><h2>{title}</h2><p>{description}</p></div></header>
}

function LearnerTablePanel({ view, children }: { view: RosterView; children: ReactNode }) {
  return <section className="panel rr-panel" aria-label="Learners">
    <RosterHeading view={view} />
    {children}
  </section>
}

function GradeWorkspace({ section, filters, children }: {
  section?: Section; filters: ReactNode; children: (term: number) => ReactNode
}) {
  const [term, setTerm] = useState(1)

  return (
    <>
      <section className="panel rr-selectors rr-grade-selectors">
        {filters}
        <Dropdown className="rr-term-picker" label={<><ClipboardList size={16} aria-hidden="true" /> Term</>}
          value={term} disabled={!section} onChange={value => setTerm(Number(value))}
          options={terms.map(value => ({ value, label: `Term ${value}` }))} />
      </section>
      {children(term)}
    </>
  )
}

type FormLearner = Pick<Student, 'id' | 'lrn' | 'full_name'>
type FormSource = { section: Section; detail?: never } | { detail: FormLearner; section?: never }
type FormPdf = { blob: Blob; form: FormType; name: string }

async function loadFormPdf(form: FormType, { section, detail }: FormSource, assignedOnly = false): Promise<FormPdf> {
  const target = section ? `sections/${section.id}` : form === 'sf9' ? detail.id : encodeURIComponent(detail.lrn)
  const scope = form === 'sf10' && assignedOnly ? '-assigned-history' : ''
  const name = `SMART-${form.toUpperCase()}${scope}${section ? `-section-${section.id}` : ''}.pdf`
  const blob = await apiBlob(`/forms/${form}/${target}`)
  return { blob, form, name }
}

const formOptions = {
  sf9: { title: 'Learner’s Progress Report Card', description: 'Grades, attendance, and progress for the selected school year.', summary: 'SF9 · Report card' },
  sf10: { title: 'Learner’s Permanent Academic Record', description: 'A cumulative academic record across junior high school.', summary: 'SF10 · Permanent record' },
} as const
const templateTypes = ['sf1', ...formTypes] as const
const templateOptions = {
  sf1: { title: 'School Register', description: 'The class list of enrolled learners, including their identification and profile details.', icon: FileSpreadsheet, tone: 'lavender' },
  sf9: { ...formOptions.sf9, icon: ClipboardList, tone: 'mint' },
  sf10: { ...formOptions.sf10, icon: GraduationCap, tone: 'peach' },
} as const
const adviserSf10Description = 'Includes only locked records from sections assigned to you.'

const FormPdfPreview = lazy(() => import('./LessonPdfPreview'))
const formThumbnailSize = { width: 336, height: 264 }
const templateThumbnailSize = { width: 900, height: 1000 }

function FormsStep({ number, title, locked, children }: {
  number: number; title: string; locked?: boolean; children: ReactNode
}) {
  const headingId = useId()
  return <section className="rr-forms-step" aria-labelledby={headingId} data-step={number} data-locked={locked}>
    <header className="rr-forms-step-heading">
      <span className="rr-forms-step-number" aria-hidden="true">{String(number).padStart(2, '0')}</span>
      <h2 id={headingId}>{title}</h2>
    </header>
    <div className="rr-forms-step-body">{children}</div>
  </section>
}

type FormLearnerResult = { learner: FormLearner | null; ambiguous: boolean }
type FormLookup = { key: string } & ({ result: FormLearnerResult; failed?: never } | { result?: never; failed: true })
type FormLookupFeedback = { message: string; detail?: string; tone?: 'error' }
type ProcessingMode = 'batch' | 'individual'

function useTemplatePreview(form?: TemplateType) {
  return useRemote<Blob>(form ? `/forms/templates/${form}/preview` : undefined, 0, apiBlob)
}

function FormTemplatePreview({ form, title, id, className, thumbnailSize = formThumbnailSize, children }: {
  form?: TemplateType; title: string; id?: string; className?: string; thumbnailSize?: typeof formThumbnailSize
  children?: (file?: Blob) => ReactNode
}) {
  const [expanded, setExpanded] = useState(false)
  const headingId = useId()
  const template = useTemplatePreview(form)
  const formCode = form?.toUpperCase()

  return <aside id={id} className={['panel rr-forms-summary', className].filter(Boolean).join(' ')} aria-labelledby={headingId}>
    <header>
      <h2 id={headingId}>{title}</h2>
      <button className="icon-button rr-forms-icon-button rr-summary-expand" type="button" aria-label="Maximize form preview"
        title="Maximize form preview" aria-haspopup="dialog" disabled={!template.data} onClick={() => setExpanded(true)}>
        <Maximize2 size={15} aria-hidden="true" />
      </button>
    </header>
    <div className="rr-summary-thumbnail">
      {template.data ? <Suspense fallback={<LoadingStatus>Loading preview…</LoadingStatus>}>
        <div className="rr-summary-page" role="img" aria-label={`First page of the blank ${formCode} form`}>
          <FormPdfPreview file={template.data} thumbnail={thumbnailSize} />
        </div>
      </Suspense> : form ? <RemoteStatus busy={template.busy} error={template.error ? 'Couldn’t load the form preview.' : undefined}
        onRetry={template.refresh} />
        : <p className="rr-help">Choose a form to see its preview.</p>}
    </div>
    {children?.(template.data)}
    {expanded && template.data && <Modal title={`${formCode} template preview`}
      className="attachment-preview-modal" onClose={() => setExpanded(false)}>
      <div className="attachment-preview">
        <Suspense fallback={<LoadingStatus>Loading preview…</LoadingStatus>}><FormPdfPreview file={template.data} /></Suspense>
      </div>
    </Modal>}
  </aside>
}

function FormsGenerationSummary({ form, year, selectedClass, learner, mode, feedback, feedbackId, canGenerate, busy, onGenerate }: {
  form?: FormType; year?: Year; selectedClass?: string; learner?: FormLearner | null; mode?: ProcessingMode
  feedback?: FormLookupFeedback; feedbackId: string; canGenerate: boolean; busy: boolean; onGenerate: () => void
}) {
  const formCode = form?.toUpperCase()
  const nextStep = !selectedClass ? 'Select a class to continue' : !form ? 'Choose a form to continue'
    : canGenerate ? 'Ready to generate' : feedback?.message ?? 'Select a learner to continue'

  return <FormTemplatePreview form={form} title="Generation summary">{blank => <>
    <dl className="rr-summary-details">
      <div><dt>Form</dt><dd>{form ? formOptions[form].summary : 'None selected'}</dd></div>
      <div><dt>School year</dt><dd>{year?.name ?? 'None selected'}</dd></div>
      <div><dt>Class</dt><dd>{selectedClass ?? 'None selected'}</dd></div>
      <div>
        <dt>Learners</dt>
        <dd>
          {learner ? <span className="rr-summary-learner" key={learner.id} title={`LRN ${learner.lrn}`}>
            <LearnerMatchIndicator matched />
            <span>{learner.full_name}</span>
          </span> : mode === 'batch' ? 'Entire section' : 'None selected'}
        </dd>
      </div>
    </dl>
    <footer>
      <p id={feedbackId} role="status" className={`rr-help${selectedClass && form ? ' rr-summary-status' : ''}`}
        data-tone={canGenerate ? 'ready' : feedback?.tone}>
        {nextStep}
        {feedback?.detail && <span className="rr-summary-status-detail">{feedback.detail}</span>}
      </p>
      <div className="rr-summary-actions">
        <button className="rr-button" type="button" aria-haspopup="dialog" disabled={!canGenerate || busy} aria-busy={busy}
          onClick={onGenerate}>{busy ? 'Generating PDF…' : `Generate ${formCode ?? 'form'}`}
          {!busy && <ArrowRight size={15} aria-hidden="true" />}
        </button>
        <p className="rr-summary-note">{blank ? 'Preview shows the blank form.' : 'Review your selection before generating.'}</p>
        {blank && <button className="rr-button rr-button--secondary" type="button"
          onClick={() => downloadBlob(blank, `SMART-${formCode}-blank.pdf`)}>
          <ArrowDownToLine size={15} aria-hidden="true" /> Download blank form
        </button>}
      </div>
    </footer>
  </>}</FormTemplatePreview>
}

function FormsWorkflow({ year, sections, yearPicker, yearStatus, sectionStatus, registrar }: {
  year?: Year; sections: Section[]; yearPicker: (showIcon?: boolean, disabled?: boolean) => ReactNode
  yearStatus: ReactNode; sectionStatus: ReactNode; registrar: boolean
}) {
  const [grade, setGrade] = useState('')
  const [sectionId, setSectionId] = useState('')
  const [form, setForm] = useState<FormType>()
  const [mode, setMode] = useState<ProcessingMode>()
  const [input, setInput] = useState('')
  const [lookup, setLookup] = useState<FormLookup>()
  const [manualSearch, setManualSearch] = useState<{ query: string; attempt: number }>()
  const action = useAction()
  const [sf10Review, setSf10Review] = useState<{ enrollmentId?: number }>()
  const [preview, setPreview] = useState<FormPdf>()
  const searchFeedbackId = useId()
  const availableGrades = gradeLevels.filter(level => sections.some(section => section.grade_level === level))
  const gradeSections = sections.filter(section => section.grade_level === Number(grade))
  const section = gradeSections.find(entry => String(entry.id) === sectionId)
  const busy = Boolean(action.pending)
  const readyForForm = Boolean(section)
  const readyForMode = readyForForm && Boolean(form)
  const sectionToSearch = readyForMode && mode === 'individual' ? section?.id : undefined
  const query = input.trim().replace(/\s+/g, ' ')
  const manualAttempt = manualSearch?.query === query ? manualSearch.attempt : 0
  const incompleteLrn = /^[0-9]+$/.test(query) && query.length !== 12
  const searchKey = sectionToSearch !== undefined && query && !incompleteLrn
    ? `${sectionToSearch}:${manualAttempt}:${query}` : undefined
  const currentLookup = searchKey && lookup?.key === searchKey ? lookup : undefined
  const result = currentLookup?.result
  const learner = result?.learner
  const unmatched = result != null && !learner && !result.ambiguous

  useEffect(() => {
    if (!searchKey) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const result = await api<FormLearnerResult>(`/sections/${sectionToSearch}/students/lookup`, {
          ...jsonBody('POST', { query }), signal: controller.signal,
        })
        if (!controller.signal.aborted) setLookup({ key: searchKey, result })
      } catch {
        if (!controller.signal.aborted) setLookup({ key: searchKey, failed: true })
      }
    }, manualAttempt ? 0 : 300)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [searchKey, sectionToSearch, query, manualAttempt])

  function resetLookup() {
    setInput('')
    setLookup(undefined)
    setManualSearch(undefined)
    action.clearNotice()
  }

  function changeClass(nextGrade: string, nextSection: string) {
    setGrade(nextGrade)
    setSectionId(nextSection)
    setForm(undefined)
    setMode(undefined)
    resetLookup()
  }

  function generate() {
    if (!readyForMode || !section || !form) return
    const source: FormSource | undefined = mode === 'batch' ? { section } : learner ? { detail: learner } : undefined
    if (!source) return
    void action.run('generating', async () => {
      try {
        setPreview(await loadFormPdf(form, source, !registrar))
      } catch (error) {
        const review = registrar && form === 'sf10' && source.detail ? sf10ReviewTarget(error, source.detail.id) : undefined
        if (!review) throw error
        setSf10Review(review)
      }
    })
  }

  const feedback: FormLookupFeedback | undefined = unmatched
    ? { message: 'No matching learner in this class', detail: 'Check the spelling, LRN, or selected class.', tone: 'error' }
    : result?.ambiguous ? { message: 'More than one learner matches. Enter more of the name or use the LRN.' }
    : incompleteLrn ? { message: 'The LRN must contain 12 digits.' }
    : currentLookup?.failed ? { message: 'Couldn’t check this class. Try searching again.', tone: 'error' }
    : searchKey && !currentLookup ? { message: 'Checking this class…' }
    : undefined
  const canGenerate = readyForMode && (mode === 'batch' || (mode === 'individual' && Boolean(learner)))
  const selectedClass = section ? `Grade ${section.grade_level} · ${section.name}` : undefined

  const steps = <div className="panel rr-forms-workflow">
    <FormsStep number={1} title="Class details">
      {yearStatus}
      <div className="rr-forms-class">
        {yearPicker(false, busy) || <Dropdown label="School year" disabled options={[]} placeholder="Select school year" />}
        <Dropdown label="Grade level" value={grade} onChange={value => changeClass(value, '')} animateSelection
          disabled={busy || !availableGrades.length} placeholder="Select grade level"
          options={availableGrades.map(level => ({ value: level, label: `Grade ${level}` }))} />
        <Dropdown label="Section" value={sectionId} onChange={value => changeClass(grade, value)} animateSelection
          disabled={busy || !gradeSections.length} placeholder="Select section"
          options={gradeSections.map(entry => ({ value: entry.id, label: entry.name }))} />
      </div>
      {sectionStatus}
      {!yearStatus && !sectionStatus && !sections.length && <p className="rr-help">
        {year ? 'No sections are available for this school year.' : 'No school years are available.'}
      </p>}
    </FormsStep>

    <FormsStep number={2} title="Choose a form" locked={!readyForForm}>
      <div className="rr-forms-choices" role="group" aria-label="DepEd form">
        {formTypes.map(type => {
          const { title, description } = formOptions[type]
          const selected = readyForForm && form === type
          return <button key={type} type="button" className="rr-form-choice" disabled={!readyForForm || busy}
            aria-pressed={selected} onClick={() => {
              if (form === type) return
              resetLookup()
              setForm(type)
              setMode(current => current ?? 'individual')
            }}>
            <span className="rr-form-choice-top">
              <span className="rr-form-choice-code">{type.toUpperCase()}</span>
              <span className="rr-form-choice-state" aria-hidden="true" />
            </span>
            <strong>{title}</strong>
            <small>{type === 'sf10' && !registrar ? adviserSf10Description : description}</small>
          </button>
        })}
      </div>
    </FormsStep>

    <FormsStep number={3} title="Select learners" locked={!readyForMode}>
      <div className="rr-segment rr-forms-mode" role="group" aria-label="Processing mode">
        {(['individual', 'batch'] as const).map(option => (
          <button key={option} type="button" aria-pressed={readyForMode && mode === option} disabled={!readyForMode || busy}
            onClick={() => {
              if (mode === option) return
              resetLookup()
              setMode(option)
            }}>
            {option === 'batch' ? 'Entire section' : 'One learner'}
          </button>
        ))}
      </div>
      {readyForMode && mode === 'individual' && <form className="rr-forms-search" onSubmit={event => {
        event.preventDefault()
        if (searchKey && !busy) setManualSearch({ query, attempt: manualAttempt + 1 })
      }}>
        <div className="rr-forms-search-controls">
          <label><strong>Learner name or LRN</strong>
            <span className="learner-match-input">
              <input value={input} maxLength={160} autoComplete="off" placeholder="Enter a 12-digit LRN or learner name" readOnly={busy}
                aria-invalid={unmatched} aria-describedby={searchFeedbackId} onChange={event => {
                  const value = event.currentTarget.value
                  if (value.trim().replace(/\s+/g, ' ') !== query) {
                    setLookup(undefined)
                    setManualSearch(undefined)
                    action.clearNotice()
                  }
                  setInput(value)
                }} />
              <LearnerMatchIndicator matched={learner ? true : unmatched ? false : undefined} />
            </span>
          </label>
          <button className="icon-button rr-forms-icon-button rr-forms-search-submit" type="submit"
            aria-label="Search for learner" title="Search for learner" disabled={!searchKey || busy}>
            <ArrowRight size={18} aria-hidden="true" />
          </button>
        </div>
        <p className="rr-help">Search within {selectedClass}.</p>
      </form>}
      {readyForMode && mode === 'batch' && <div className="rr-forms-selection-message">
        <p>Include all learners enrolled in <strong>{selectedClass}.</strong></p>
        <p>{form === 'sf10' ? 'Every learner must have locked academic history.' : 'The PDF will include one report card for each learner.'}</p>
      </div>}
      <NoticeBox notice={action.notice} />
    </FormsStep>
  </div>

  return <div className="rr-forms-layout">
    {steps}
    <FormsGenerationSummary key={form} form={form} year={year} selectedClass={selectedClass}
      learner={learner} mode={mode} feedback={feedback} feedbackId={searchFeedbackId}
      busy={busy} canGenerate={canGenerate} onGenerate={generate} />
    {sf10Review && learner && <Sf10ReviewDialog enrollmentId={sf10Review.enrollmentId} learnerName={learner.full_name}
      onClose={() => setSf10Review(undefined)}
      openPdfPreview={async () => setPreview(await loadFormPdf('sf10', { detail: learner }))} />}
    {preview && <FilePreviewModal title={`${preview.form.toUpperCase()} preview`} name={preview.name}
      mime="application/pdf" file={preview} onClose={() => setPreview(undefined)} />}
  </div>
}

function MasterlistFormsDialog({ detail, registrar, onClose, refresh }: {
  detail: StudentDetail; registrar: boolean; onClose: () => void; refresh: () => void
}) {
  const [selected, setSelected] = useState<FormType[]>([])
  const [activeForm, setActiveForm] = useState<FormType>()
  const [previews, setPreviews] = useState<Partial<Record<FormType, FormPdf>>>({})
  const [sf10Review, setSf10Review] = useState<{ enrollmentId?: number }>()
  const action = useAction()
  const content = useRef<HTMLDivElement>(null)
  const previewing = activeForm !== undefined
  const checked = formTypes.filter(form => selected.includes(form))
  const preview = activeForm && previews[activeForm]

  useEffect(() => {
    if (!sf10Review) content.current?.focus({ preventScroll: true })
  }, [previewing, sf10Review])

  async function preparePreview(form: FormType) {
    const pdf = await loadFormPdf(form, { detail }, !registrar)
    setPreviews(current => ({ ...current, [form]: pdf }))
  }

  function showPreview(form: FormType) {
    if (previews[form]) {
      setActiveForm(form)
      action.clearNotice()
      return
    }
    void action.run(form, async () => {
      setActiveForm(form)
      try {
        await preparePreview(form)
      } catch (error) {
        const review = registrar && form === 'sf10' ? sf10ReviewTarget(error, detail.id) : undefined
        if (!review) throw error
        setActiveForm(activeForm && previews[activeForm] ? activeForm : undefined)
        setSf10Review(review)
      }
    })
  }

  return <>
    <FilePreview name={preview?.name ?? ''} file={preview} mime="application/pdf" loadError={action.notice?.message}>
      {({ body, footer, printing }) => (
        <Modal title={activeForm ? `Forms › ${activeForm.toUpperCase()}` : 'Download Forms'} description={previewing ? undefined : detail.full_name}
          headerContent={activeForm && (
            <div className="rr-form-preview-nav" ref={content} tabIndex={-1}>
              <button type="button" className="button text" disabled={Boolean(action.pending) || printing}
                onClick={() => { action.clearNotice(); setActiveForm(undefined) }}>
                <ChevronLeft size={16} aria-hidden="true" /> Back to forms
              </button>
              {checked.length > 1 && <div className="rr-form-preview-choices" role="group" aria-label="Selected forms">
                {checked.map(form => (
                  <button key={form} type="button" className="button text" aria-pressed={form === activeForm}
                    disabled={Boolean(action.pending) || printing}
                    onClick={() => { if (form !== activeForm) showPreview(form) }}>{form.toUpperCase()}</button>
                ))}
              </div>}
            </div>
          )}
          className={previewing ? 'attachment-preview-modal' : undefined} onClose={onClose} busy={Boolean(action.pending)}
          footer={previewing ? footer : dismiss => <>
            <button type="button" className="button secondary" onClick={dismiss}>Cancel</button>
            <button type="button" className="button primary" disabled={!checked.length}
              onClick={() => { if (checked[0]) showPreview(checked[0]) }}>Preview {checked.length > 1 ? 'forms' : 'form'}</button>
          </>}>
          <div className="rr-form-preview-flow" ref={previewing ? undefined : content} tabIndex={previewing ? undefined : -1}>
            {activeForm ? <>
              {body}
              {action.notice && <div><button type="button" className="button secondary" onClick={() => showPreview(activeForm)}>Try again</button></div>}
            </> : (
              <fieldset className="rr-checklist">
                <legend>Choose forms to preview</legend>
                {formTypes.map(form => (
                  <label className="rr-checklist-option" key={form}>
                    <input type="checkbox" checked={selected.includes(form)}
                      onChange={({ currentTarget }) => {
                        const isChecked = currentTarget.checked
                        setSelected(current => isChecked ? [...current, form] : current.filter(value => value !== form))
                      }} />
                    <span><strong>{form.toUpperCase()}</strong>
                      <small>{form === 'sf10' && !registrar ? adviserSf10Description : formOptions[form].title}</small>
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
          </div>
        </Modal>
      )}
    </FilePreview>
    {sf10Review && <Sf10ReviewDialog enrollmentId={sf10Review.enrollmentId} learnerName={detail.full_name}
      onClose={() => setSf10Review(undefined)} onRecordChange={() => {
        setActiveForm(undefined)
        setPreviews({})
        refresh()
      }}
      openPdfPreview={async () => {
        await preparePreview('sf10')
        setActiveForm('sf10')
      }} />}
  </>
}

function termData(detail: StudentDetail, term: number) {
  const grades = detail.grades.filter((grade) => grade.term === term)
  const attendance = detail.attendance.find((entry) => entry.term === term)
  const monthly = detail.monthly_attendance.filter((entry) => entry.term === term)
  return { grades, attendance, monthly }
}

function gradeIssues(grades: FinalGrade[]) {
  const recorded = new Set(grades.map(({ subject }) => subjectKey(subject)))
  return {
    missing: subjects.filter(subject => !recorded.has(subjectKey(subject))),
    failing: grades.filter(({ grade }) => grade < 75),
  }
}

function gradeDrafts(grades: FinalGrade[], names: string[] = subjects, fixed = false): GradeDraft[] {
  const existing = new Map(grades.map(({ subject, grade }) => [subject, grade]))
  return [...new Set([...names, ...existing.keys()])].map((subject, id) => ({
    id, subject, grade: existing.has(subject) ? String(existing.get(subject)) : '', fixed,
  }))
}

function addGradeDraft(rows: GradeDraft[]): GradeDraft[] {
  const id = Math.max(-1, ...rows.map(row => row.id)) + 1
  return [...rows, { id, subject: '', grade: '' }]
}

function subjectKey(subject: string) {
  return subject.trim().replace(/\s+/g, ' ').toLowerCase()
}

function readGrades(drafts: GradeDraft[]) {
  const filled = drafts.filter(({ grade }) => grade.trim() !== '')
  if (filled.some(({ subject }) => !subject.trim())) throw new Error('Enter a subject for each grade.')
  const grades = filled.map(({ subject, grade }) => ({ subject: subject.trim(), grade: Number(grade) }))
  if (grades.some(({ grade }) => !Number.isFinite(grade) || grade < 0 || grade > 100)) throw new Error('Grades must be between 0 and 100.')
  if (new Set(grades.map(({ subject }) => subjectKey(subject))).size !== grades.length) throw new Error('Enter each subject only once.')
  return grades
}

function GradeFields({ rows, onChange, disabled, allowRemove = false, headerAction, footerAction }: {
  rows: GradeDraft[]; onChange: (rows: GradeDraft[]) => void; disabled: boolean; allowRemove?: boolean
  headerAction?: ReactNode; footerAction?: ReactNode
}) {
  return (
    <div className={`rr-grades${allowRemove ? ' rr-grades--removable' : ''}`}>
      {(rows.length > 0 || headerAction) && <div className="rr-grade-labels">
        <span>Subject</span><span className="rr-grade-heading">Grade {headerAction}</span>
      </div>}
      {rows.map((row, index) => (
        <div className="rr-grade-row" key={row.id}>
          <input aria-label={`Subject ${index + 1}`} type="text" placeholder="Subject name" value={row.subject} readOnly={row.fixed} disabled={disabled} maxLength={100}
            onChange={(event) => onChange(rows.map((item, position) => position === index ? { ...item, subject: event.target.value } : item))} />
          <input aria-label={`Grade for ${row.subject || `subject ${index + 1}`}`} type="number" min="0" max="100" step=".01" inputMode="decimal" placeholder="—" value={row.grade} disabled={disabled}
            onChange={(event) => onChange(rows.map((item, position) => position === index ? { ...item, grade: event.target.value } : item))} />
          {allowRemove && <button className="rr-button rr-button--text rr-grade-remove" type="button" disabled={disabled}
            aria-label={`Remove ${row.subject || `subject ${index + 1}`}`}
            onClick={() => onChange(rows.filter((_, position) => position !== index))}>
            <X size={12} aria-hidden="true" />
          </button>}
        </div>
      ))}
      {(!disabled || footerAction) && <div className="rr-grade-actions">
        <button className="rr-button rr-button--text" type="button" disabled={disabled}
          onClick={() => onChange(addGradeDraft(rows))}><Plus size={16} aria-hidden="true" /> Add subject</button>
        {footerAction}
      </div>}
    </div>
  )
}

function TermEditor({ detail, term, refresh, action }: { detail: StudentDetail; term: number; refresh: () => void; action: ReturnType<typeof useAction> }) {
  const [savedGrades, setSavedGrades] = useState<Grade[]>()
  const [draft, setDraft] = useState<GradeDraft[]>()
  const editToggleRef = useRef<HTMLButtonElement>(null)
  const restoreToggleFocus = useRef(false)
  const editing = draft !== undefined
  const currentGrades = savedGrades ?? termData(detail, term).grades
  const recorded = new Set(currentGrades.map(({ subject }) => subject))
  const rows = gradeDrafts(currentGrades, subjects.filter(subject => recorded.has(subject)), true)
  const disabled = detail.locked || Boolean(action.pending)
  useEffect(() => {
    if (!restoreToggleFocus.current) return
    restoreToggleFocus.current = false
    editToggleRef.current?.focus({ preventScroll: true })
  }, [editing])

  const editToggle = !detail.locked && <button ref={editToggleRef} className="rr-final-pen" type="button" disabled={disabled}
    aria-label={editing ? 'Cancel editing subject grades' : 'Edit subject grades'} aria-pressed={editing}
    onClick={() => {
      action.clearNotice()
      restoreToggleFocus.current = true
      setDraft(editing ? undefined : rows)
    }}>
    {draft ? <X size={11} aria-hidden="true" /> : <Pencil size={11} aria-hidden="true" />}
  </button>

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!draft || disabled) return
    void action.run('saving', async () => {
      const entered = readGrades(draft)
      const previousGrades = new Map(currentGrades.map(({ subject, grade }) => [subjectKey(subject), grade]))
      const enteredSubjects = new Set(entered.map(({ subject }) => subjectKey(subject)))
      const edits = [
        ...entered.filter(({ subject, grade }) => previousGrades.get(subjectKey(subject)) !== grade),
        ...currentGrades.filter(({ subject }) => !enteredSubjects.has(subjectKey(subject))).map(({ subject }) => ({ subject, grade: null })),
      ]
      if (!edits.length) {
        setDraft(undefined)
        return successful(`No grade changes to save for Term ${term}.`)
      }
      const updated = await api<StudentDetail>(`/enrollments/${detail.id}/terms/${term}`, jsonBody('PUT', { grades: edits }))
      setSavedGrades(termData(updated, term).grades)
      setDraft(undefined)
      refresh()
      return successful(`Term ${term} grades saved.`)
    })
  }

  return draft && !detail.locked ? (
    <form className="rr-form" onSubmit={save}>
      <GradeFields rows={draft} onChange={setDraft} disabled={disabled} allowRemove headerAction={editToggle}
        footerAction={<button className="rr-inline-link rr-final-save" type="submit" disabled={disabled} aria-busy={action.pending === 'saving'}>
          {action.pending ? 'Saving…' : 'Save'}
        </button>} />
    </form>
  ) : (
    <table className="rr-table rr-table--bottom-border rr-subject-table">
      <thead><tr><th scope="col">Subject</th><th scope="col"><span className="rr-grade-heading">Grade {editToggle}</span></th></tr></thead>
      <tbody>{rows.length ? rows.map(row => (
        <tr key={row.id}><th scope="row">{row.subject}</th><td>{displayGrade.format(Number(row.grade))}</td></tr>
      )) : <tr><td colSpan={2} className="rr-help">No grades entered for this term.</td></tr>}</tbody>
    </table>
  )
}

function TermAttendanceForm({ attendance, monthlyAction, disabled, onSave }: {
  attendance?: Attendance; monthlyAction: ReactNode; disabled: boolean; onSave: (schoolDays: string, daysPresent: string) => void
}) {
  const [schoolDays, setSchoolDays] = useState(String(attendance?.school_days ?? ''))
  const [daysPresent, setDaysPresent] = useState(String(attendance?.days_present ?? ''))
  return (
    <form className="rr-form" onSubmit={(event) => { event.preventDefault(); onSave(schoolDays, daysPresent) }}>
      <div className="rr-field-row">
        <label>School days<input type="number" min="0" max="366" step="1" value={schoolDays} disabled={disabled} onChange={(event) => setSchoolDays(event.target.value)} /></label>
        <label>Days present<input type="number" min="0" max="366" step="1" value={daysPresent} disabled={disabled} onChange={(event) => setDaysPresent(event.target.value)} /></label>
      </div>
      {schoolDays !== '' && daysPresent !== '' && Number(schoolDays) >= Number(daysPresent) && <p className="rr-help">Days absent: {Number(schoolDays) - Number(daysPresent)}</p>}
      <div className="rr-buttons rr-attendance-actions">
        {monthlyAction}
        <button className="rr-button rr-button--link" type="submit" disabled={disabled} aria-busy={disabled}>{disabled ? 'Saving…' : 'Save attendance'}</button>
      </div>
    </form>
  )
}

const attendanceOverageLabel = 'Days present exceed school days'

function exceedsSchoolDays({ school_days, days_present }: { school_days: number | string; days_present: number | string }) {
  return school_days !== '' && Number(days_present) > Number(school_days)
}

function AttendanceLegend({ id }: { id?: string }) {
  return <p id={id} className="rr-attendance-legend">
    <span className="rr-attendance-dot" aria-hidden="true" /> {attendanceOverageLabel}
  </p>
}

function AttendanceTotalsSummary({ term, schoolYear, totals }: {
  totals: AttendanceTotals
} & ({ schoolYear: string; term?: never } | { term: number; schoolYear?: never })) {
  const label = term === undefined ? `Attendance for A.Y. ${schoolYear}` : `Term ${term} totals`
  return <div className={`rr-attendance-totals${term === undefined ? ' rr-attendance-totals--annual' : ''}`} role="group" aria-label={label}>
    <p>{label}</p>
    <dl>
      <div><dt>School days</dt><dd>{totals.school_days}</dd></div>
      <div><dt>Days present</dt><dd>{totals.days_present ?? '—'}</dd></div>
      <div><dt>Days absent</dt><dd>{totals.days_absent ?? '—'}</dd></div>
    </dl>
  </div>
}

function previewAttendanceTotals(detail: StudentDetail, term: number, draft: (AttendanceTotals & { month: number })[]): AttendanceTotals {
  const months = new Map<number, AttendanceTotals>((detail.workbook_attendance ?? []).map(row => [row.month, row]))
  for (const row of [...detail.monthly_attendance.filter(row => row.term !== term), ...draft]) {
    const present = row.days_present ?? months.get(row.month)?.days_present ?? null
    months.set(row.month, {
      school_days: row.school_days, days_present: present,
      days_absent: present === null ? null : Math.max(0, row.school_days - present),
    })
  }
  const actual = months.size ? [...months.values()] : detail.attendance
  const schoolDays = new Map<number, number>()
  for (const [month, days] of Object.entries(detail.default_school_days_by_month)) {
    if (days !== undefined) schoolDays.set(Number(month), days)
  }
  for (const [month, row] of months) schoolDays.set(month, row.school_days)
  function sumKnown(field: 'days_present' | 'days_absent') {
    const values = actual.flatMap(row => row[field] ?? [])
    return values.length ? values.reduce((total, value) => total + value, 0) : null
  }
  return {
    school_days: !months.size && actual.length
      ? actual.reduce((total, row) => total + row.school_days, 0)
      : [...schoolDays.values()].reduce((total, days) => total + days, 0),
    days_present: sumKnown('days_present'),
    days_absent: sumKnown('days_absent'),
  }
}

function MonthlyAttendanceDialog({ detail, term, onClose, onSaved }: {
  detail: StudentDetail; term: number; onClose: () => void; onSaved: () => void
}) {
  const formId = useId()
  const legendId = `${formId}-legend`
  const action = useAction()
  const busy = Boolean(action.pending)
  const [rows, setRows] = useState(() => {
    const saved = new Map(detail.monthly_attendance.map(row => [row.month, row]))
    const imported = new Map(detail.workbook_attendance?.map(row => [row.month, row]))
    return schoolYearMonths.flatMap(({ month, name }) => {
      const stored = saved.get(month)
      if (stored ? stored.term !== term : detail.locked) return []
      const baseline = imported.get(month)?.school_days ?? detail.default_school_days_by_month[month]
      return [{
        month, name, baseline,
        school_days: String(stored?.school_days ?? baseline ?? ''),
        days_present: String(stored?.days_present ?? ''),
      }]
    })
  })
  const enteredMonths = rows.flatMap(({ month, baseline, school_days, days_present }) => {
    if (school_days === '') return []
    const schoolDays = Number(school_days)
    if (days_present === '' && schoolDays === baseline) return []
    const daysPresent = days_present === '' ? null : Number(days_present)
    return [{
      month, school_days: schoolDays, days_present: daysPresent,
      days_absent: daysPresent === null ? null : Math.max(0, schoolDays - daysPresent),
    }]
  })

  function editMonth(month: number, field: 'school_days' | 'days_present', value: string) {
    setRows(previous => previous.map(row => row.month === month ? { ...row, [field]: value } : row))
  }

  function save(dismiss: () => void) {
    if (busy || detail.locked) return
    void action.run('saving', async () => {
      const missingSchoolDays = rows.find(row => row.days_present !== '' && row.school_days === '')
      if (missingSchoolDays) throw new Error(`${missingSchoolDays.name}: enter the number of school days.`)
      const monthly = enteredMonths.map(({ month, school_days, days_present }) => ({ month, school_days, days_present }))
      await api(`/enrollments/${detail.id}/terms/${term}`, jsonBody('PUT', { monthly_attendance: monthly }))
      onSaved()
      dismiss()
    })
  }

  return (
    <Modal title="Monthly SF2 attendance" description={`${detail.full_name} · Term ${term}`} onClose={onClose} busy={busy}
      className="rr-attendance-dialog"
      footer={dismiss => <>
        <NoticeBox notice={action.notice} />
        <button className="rr-button rr-button--secondary" type="button" disabled={busy} onClick={dismiss}>{detail.locked ? 'Done' : 'Cancel'}</button>
        {!detail.locked && rows.length > 0 && <button className="rr-button" type="submit" form={formId} disabled={busy}>{busy ? 'Saving…' : 'Save monthly attendance'}</button>}
      </>}>
      {dismiss => <form id={formId} className="rr-form" onSubmit={event => { event.preventDefault(); save(dismiss) }}>
        {!detail.locked && <p className="rr-help">
          School days are prefilled and can be changed. Edit only months in this term. Clear days present to remove that value without changing school days.
          {detail.workbook_attendance?.length ? ' Manual entries take precedence over imported values for the same month.' : ''}
        </p>}
        {rows.length ? <div>
          <table className="rr-table rr-attendance-table">
            <thead><tr><th scope="col">Month</th><th scope="col">School days</th><th scope="col">Days present</th></tr></thead>
            <tbody>{rows.map(row => {
              const { month, name, school_days, days_present } = row
              const overage = exceedsSchoolDays(row)
              return (
                <tr key={month}>
                  <th scope="row">{name}</th>
                  <td><input aria-label={`${name} school days`} type="number" min="0" max="31" step="1" value={school_days} disabled={detail.locked || busy}
                    onChange={event => editMonth(month, 'school_days', event.target.value)} /></td>
                  <td><div className="rr-attendance-input">
                    <input aria-label={`${name} days present`} aria-describedby={overage ? legendId : undefined} type="number" min="0" max="31" step="1"
                      value={days_present} disabled={detail.locked || busy} onChange={event => editMonth(month, 'days_present', event.target.value)} />
                    {overage && <span className="rr-attendance-dot" aria-hidden="true" />}
                  </div></td>
                </tr>
              )
            })}</tbody>
          </table>
          {rows.some(exceedsSchoolDays) && <AttendanceLegend id={legendId} />}
        </div> : <p className="rr-help">All school-year months are already recorded in other terms.</p>}
        <AttendanceTotalsSummary schoolYear={detail.year.name} totals={previewAttendanceTotals(detail, term, enteredMonths)} />
      </form>}
    </Modal>
  )
}

function AttendanceSection({ detail, term, refresh }: { detail: StudentDetail; term: number; refresh: () => void }) {
  const headingId = useId()
  const action = useAction()
  const [monthlyOpen, setMonthlyOpen] = useState(false)
  const { attendance, monthly } = termData(detail, term)
  const canEdit = !detail.locked && term >= detail.start_term
  const hasMonthlyAttendance = detail.monthly_attendance.length > 0 || Boolean(detail.workbook_attendance?.length)
  const busy = Boolean(action.pending)
  const termTotals = monthly.length ? detail.attendance_by_term[term] : undefined

  function saveTermAttendance(schoolDays: string, daysPresent: string) {
    void action.run('saving', async () => {
      if ((schoolDays === '') !== (daysPresent === '')) throw new Error('Provide school days and days present together.')
      if (Number(daysPresent) > Number(schoolDays)) throw new Error('Days present cannot exceed the number of school days.')
      const totals = schoolDays === '' ? null : { school_days: Number(schoolDays), days_present: Number(daysPresent) }
      if (totals?.school_days === attendance?.school_days && totals?.days_present === attendance?.days_present) {
        return successful(`No attendance changes to save for Term ${term}.`)
      }
      await api(`/enrollments/${detail.id}/terms/${term}`, jsonBody('PUT', { attendance: totals }))
      refresh()
      return successful(`Term ${term} attendance saved.`)
    })
  }

  const monthlyAction = (canEdit || monthly.length > 0) && (
    <button type="button" className="rr-button rr-button--link" aria-haspopup="dialog" disabled={busy}
      onClick={() => { action.clearNotice(); setMonthlyOpen(true) }}>Edit monthly attendance</button>
  )

  return (
    <section className="rr-attendance-section" aria-labelledby={headingId}>
      {/* <header>
        <h3 id={headingId}>Attendance</h3>
        <p className="rr-help">Monthly SF2 records and attendance totals</p>
      </header> */}
      <AttendanceTotalsSummary schoolYear={detail.year.name} totals={detail.attendance_totals} />
      {canEdit && !hasMonthlyAttendance ? <TermAttendanceForm key={JSON.stringify(attendance)} attendance={attendance}
        monthlyAction={monthlyAction} disabled={busy} onSave={saveTermAttendance} /> : <>
        {termTotals && <AttendanceTotalsSummary term={term} totals={termTotals} />}
        {monthlyAction && <div className="rr-buttons rr-attendance-actions">{monthlyAction}</div>}
      </>}
      <SchoolYearAttendance detail={detail} />
      <NoticeBox notice={action.notice} />
      {monthlyOpen && <MonthlyAttendanceDialog detail={detail} term={term} onClose={() => setMonthlyOpen(false)}
        onSaved={() => {
          refresh()
          action.setNotice(successful(`Term ${term} monthly attendance saved.`))
        }} />}
    </section>
  )
}

function LearnerGradeEditor({ detail, term, refresh }: { detail: StudentDetail; term: number; refresh: () => void }) {
  const editorAction = useAction()
  const current = termData(detail, term)
  const { missing, failing } = gradeIssues(current.grades)
  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn} · Term ${term}`} icon={<BookOpen size={20} aria-hidden="true" />}
      headingAside={<StudentStatus student={detail} />}>
      {detail.locked && <p className="rr-help">This record is locked. Term grades and attendance are read-only.</p>}
      {term < detail.start_term ? <p className="rr-help">This learner joined in Term {detail.start_term}; select that term or a later one to review grades.</p> : <>
        {missing.length > 0 && <p className="rr-flag">Missing term grades: {missing.join(', ')}.</p>}
        {failing.length > 0 && <p className="rr-flag">Below 75: {failing.map(({ subject, grade }) => `${subject} (${displayGrade.format(grade)})`).join(', ')}.</p>}
        <TermEditor key={JSON.stringify([term, current.grades])} detail={detail} term={term} refresh={refresh} action={editorAction} />
      </>}
      <NoticeBox notice={editorAction.notice} />
      <AttendanceSection key={`${detail.id}:${term}`} detail={detail} term={term} refresh={refresh} />
    </Panel>
  )
}

function SchoolYearAttendance({ detail, showTotals = false }: { detail: StudentDetail; showTotals?: boolean }) {
  const months = detail.attendance_by_month
  const hasMonths = Object.keys(months).length > 0
  if (!hasMonths && !showTotals) return null
  const includesOverage = Object.values(months).some(row =>
    row?.days_present != null && row.days_present > row.school_days,
  )
  return (
    <details className="rr-disclosure rr-attendance-disclosure">
      <summary>View school-year attendance</summary>
      {hasMonths && <>
        <p className="rr-help rr-attendance-description"></p>
        <table className="rr-table">
          <thead><tr><th scope="col">Month</th><th scope="col">School days</th><th scope="col">Present</th><th scope="col">Absent</th></tr></thead>
          <tbody>{schoolYearMonths.map(({ month, name }) => {
            const row = months[month]
            return row && (
              <tr key={month}>
                <th scope="row">{name}</th><td>{row.school_days}</td>
                <td><span className="rr-attendance-value">
                  {row.days_present ?? '—'}
                  {row.days_present != null && row.days_present > row.school_days && <span className="rr-attendance-dot" role="img" aria-label={attendanceOverageLabel} />}
                </span></td>
                <td>{row.days_absent ?? '—'}</td>
              </tr>
            )
          })}</tbody>
        </table>
        {includesOverage && <AttendanceLegend />}
      </>}
      {showTotals && <AttendanceTotalsSummary schoolYear={detail.year.name} totals={detail.attendance_totals} />}
    </details>
  )
}

function MasterlistProfile({ detail, registrar, refresh, monitoring }: {
  detail: StudentDetail; registrar: boolean; refresh: () => void; monitoring: boolean
}) {
  const [formsOpen, setFormsOpen] = useState(false)
  const birthDate = detail.student?.birth_date
  const finals = new Map(detail.finals.map(({ subject, grade }) => [subject, grade]))
  const rows = new Map(gradeReview(detail).map(({ subject, recorded }) => [subject, recorded]))
  for (const subject of finals.keys()) if (!rows.has(subject)) rows.set(subject, new Map())
  const gradeLabel = (grade?: number) => grade == null ? '—' : displayGrade.format(grade)

  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn}`} icon={<BookOpen size={20} aria-hidden="true" />}
      headingAside={<StudentStatus student={detail} />} className="rr-masterlist-profile">
      <div className="rr-masterlist-body" role="region" aria-label="Learner details, grades, and attendance" tabIndex={0}>
        <dl className="rr-term-summary">
          <div><dt>Birth date</dt><dd>{birthDate
            ? <time dateTime={birthDate}>{birthDateFormat.format(new Date(birthDate))}</time>
            : '—'}</dd></div>
          <div><dt>Age</dt><dd>{detail.student?.age ?? '—'}</dd></div>
          <div><dt>Sex</dt><dd>{detail.student?.sex ?? '—'}</dd></div>
        </dl>
        {monitoring && <dl className="rr-term-summary" aria-label="Term grade submissions">
          {terms.map(term => {
            const { grades } = termData(detail, term)
            const { missing, failing } = gradeIssues(grades)
            const status = term < detail.start_term ? 'Not enrolled' : !grades.length ? 'No grades submitted'
              : [`${grades.length} recorded`, missing.length && `${missing.length} missing`, failing.length && `${failing.length} below 75`]
                .filter(Boolean).join(' · ')
            return <div key={term}><dt>Term {term}</dt><dd>{status}</dd></div>
          })}
        </dl>}
        {rows.size ? <>
          <table className="rr-table rr-table--bottom-border">
            <thead><tr><th scope="col">Subject</th>{terms.map(term => <th key={term} scope="col">Term {term}</th>)}<th scope="col">Final</th></tr></thead>
            <tbody>{[...rows].map(([subject, recorded]) => <tr key={subject}>
              <th scope="row">{subject}</th>{terms.map(term => <td key={term}>{gradeLabel(recorded.get(term))}</td>)}<td>{gradeLabel(finals.get(subject))}</td>
            </tr>)}</tbody>
          </table>
          {detail.general_average != null && <p className="rr-help">General average: <strong>{gradeLabel(detail.general_average)}</strong></p>}
        </> : <p className="rr-help">No grades are recorded for this school year.</p>}
        <section className="rr-attendance-section" aria-label="Attendance">
          <AttendanceTotalsSummary schoolYear={detail.year.name} totals={detail.attendance_totals} />
          {monitoring && <SchoolYearAttendance detail={detail} />}
        </section>
      </div>
      {!monitoring && <div className="rr-masterlist-footer">
        <button type="button" className="rr-button rr-button--secondary" aria-haspopup="dialog" onClick={() => setFormsOpen(true)}>
          <ArrowDownToLine size={16} aria-hidden="true" /> Download Forms
        </button>
        {formsOpen && <MasterlistFormsDialog detail={detail} registrar={registrar} refresh={refresh} onClose={() => setFormsOpen(false)} />}
      </div>}
    </Panel>
  )
}

function gradeReview(detail: StudentDetail) {
  const bySubject = new Map<string, Map<number, number>>()
  detail.grades.forEach(({ subject, term, grade }) => {
    const recorded = bySubject.get(subject) ?? new Map<number, number>()
    recorded.set(term, grade)
    bySubject.set(subject, recorded)
  })
  return [...bySubject].map(([subject, recorded]) => ({
    subject,
    recorded,
    estimated: recorded.size === terms.length ? [...recorded.values()].reduce((total, grade) => total + grade, 0) / terms.length : null,
  }))
}

function PromotionReview({ detail, section, year, years, refresh, canEdit = true }: {
  detail: StudentDetail; section: Section; year: Year; years?: Year[]; refresh: () => void; canEdit?: boolean
}) {
  const action = useAction()
  const saveAction = useAction()
  const lockFormId = useId()
  const lockConfirmationFormId = `${lockFormId}-confirm`
  const [lockConfirmation, setLockConfirmation] = useState<string>()
  const [draft, setDraft] = useState<GradeDraft[]>()
  const [savedFinals, setSavedFinals] = useState<FinalGrade[]>()
  const [confirmedAverage, setConfirmedAverage] = useState('')
  const [confirmedPlacement, setConfirmedPlacement] = useState('')
  const [targetSection, setTargetSection] = useState('')
  const [destinationRevision, setDestinationRevision] = useState(0)
  const review = gradeReview(detail)
  const provisional = savedFinals ?? detail.provisional_finals ?? []
  const reviewed = new Map(review.map(row => [row.subject, row]))
  const overrides = new Map(provisional.map(({ subject, grade }) => [subject, grade]))
  const visibleSubjects = [...new Set([...reviewed.keys(), ...overrides.keys()])]
  const finalRows = draft ?? gradeDrafts(provisional, visibleSubjects.length ? visibleSubjects : subjects)
  const requiresConfirmed = (!review.length && !provisional.length) || review.some(
    ({ subject, estimated }) => !overrides.has(subject) && (detail.start_term > 1 || estimated === null),
  )
  const busy = Boolean(action.pending || saveAction.pending)
  const canLock = canEdit && !detail.locked
  const canPlace = canEdit && Boolean(years) && detail.locked && detail.status === 'active' && detail.promotion_eligible !== null
  const GradeReview = canEdit ? 'form' : 'div'
  const completion = canPlace && detail.promotion_eligible && section.grade_level === 10
  const targetGrade = section.grade_level + Number(detail.promotion_eligible === true)
  const nextYear = years?.find((entry) => entry.start_year === year.start_year + 1)
  const destination = useRemote<Section[]>(canPlace && !completion && nextYear ? `/sections?year_id=${nextYear.id}` : undefined, destinationRevision)
  const sectionOptions = (destination.data ?? []).filter((entry) => entry.grade_level === targetGrade)
  const selectedTarget = sectionOptions.some((entry) => String(entry.id) === targetSection) ? targetSection : ''

  function toggleFinalEditor() {
    saveAction.clearNotice()
    setDraft(draft ? undefined : gradeDrafts(provisional, [...visibleSubjects, ...subjects], true))
  }

  function saveFinals(event: FormEvent) {
    event.preventDefault()
    if (!canLock || !draft || busy) return
    void saveAction.run('saving', async () => {
      const { provisional_finals } = await api<{ provisional_finals: FinalGrade[] }>(
        `/enrollments/${detail.id}/provisional-finals`, jsonBody('PUT', { grades: readGrades(draft) }),
      )
      setSavedFinals(provisional_finals)
      setDraft(undefined)
      return successful('Provisional grades saved.')
    })
  }

  function requestLock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canLock || busy || draft || requiresConfirmed) return
    action.clearNotice()
    setLockConfirmation('')
  }

  function lockRecord(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canLock || lockConfirmation !== 'confirm' || busy || draft || requiresConfirmed) return
    void action.run('locking', async () => {
      await api(`/enrollments/${detail.id}/lock`, jsonBody('POST', {
        ...(confirmedAverage !== '' ? { general_average: Number(confirmedAverage) } : {}),
        ...(confirmedPlacement ? { promotion_eligible: confirmedPlacement === 'eligible' } : {}),
      }))
      setLockConfirmation(undefined)
      refresh()
      return successful('Final grades locked.')
    })
  }
  function advance(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canPlace || busy) return
    void action.run('transferring', async () => {
      if (!completion && !selectedTarget) throw new Error('Select a destination section.')
      await api(`/enrollments/${detail.id}/promote`, jsonBody('POST', completion ? {} : { section_id: Number(selectedTarget) }))
      setTargetSection('')
      refresh()
      return successful(completion ? 'Grade 10 completion recorded.' : 'Learner transferred to the selected section.')
    })
  }
  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn} · Grade ${section.grade_level} – ${section.name}`} icon={<ListChecks size={20} aria-hidden="true" />}
      headingAside={<StudentStatus student={detail} />} className="rr-promotion-panel">
      <div className="rr-promotion-body" tabIndex={0} role="region" aria-label="Grade review">
      <div className="rr-term-summary">
        {terms.map((term) => {
          const current = termData(detail, term)
          const totals = detail.attendance_by_term[term]
          return <div key={term}>
            <strong>Term {term}</strong>
            {term < detail.start_term ? <small>Not enrolled</small> : <>
              <small>{current.grades.length ? `${current.grades.length} subject grades` : 'No grades entered'}</small>
              <small>{totals?.days_present != null ? `${totals.days_present}/${totals.school_days} days present`
                : current.monthly.length ? `${current.monthly.length} months of attendance recorded` : 'No attendance entered'}</small>
            </>}
          </div>
        })}
      </div>
      {!detail.locked && <GradeReview onSubmit={canEdit ? saveFinals : undefined}>
        <table className="rr-table rr-table--bottom-border rr-review-table">
          <colgroup>
            <col />
            {terms.map(term => <col key={term} className="rr-review-term-column" />)}
            <col className="rr-review-final-column" />
          </colgroup>
          <thead><tr><th scope="col">Subject</th>{terms.map((term) => <th scope="col" key={term}>T{term}</th>)}
            <th scope="col"><div className="rr-final-heading">Provisional final
              {canEdit && <button type="button" className="rr-final-pen" disabled={busy} aria-pressed={Boolean(draft)}
                aria-label={draft ? 'Cancel editing provisional grades' : 'Edit provisional grades'} onClick={toggleFinalEditor}>
                {draft ? <X size={11} aria-hidden="true" /> : <Pencil size={11} aria-hidden="true" />}
              </button>}
            </div></th>
          </tr></thead>
          <tbody>{finalRows.map(({ subject, grade, fixed }, index) => {
            const row = reviewed.get(subject)
            const estimate = detail.start_term === 1 ? row?.estimated ?? null : null
            const shown = overrides.get(subject) ?? estimate
            return <tr key={draft ? index : subject}>
              <th scope="row">{draft && !fixed
                ? <input aria-label={`Subject ${index + 1}`} type="text" placeholder="Subject name" maxLength={100} value={subject}
                  disabled={busy} onChange={(event) => setDraft(draft.map((item, position) =>
                    position === index ? { ...item, subject: event.target.value } : item))} />
                : subject}</th>
              {terms.map((term) => {
                const recorded = row?.recorded.get(term)
                return <td key={term}>{recorded == null ? '—' : recorded < 75
                  ? <span className="rr-flag">{displayGrade.format(recorded)}</span> : displayGrade.format(recorded)}</td>
              })}
              <td>{draft ? <input aria-label={`Provisional final for ${subject || `subject ${index + 1}`}`} type="number" min="0" max="100"
                step=".01" inputMode="decimal" value={grade} placeholder={estimate == null ? '—' : displayGrade.format(estimate)}
                disabled={busy} onChange={(event) => setDraft(draft.map((item, position) =>
                  position === index ? { ...item, grade: event.target.value } : item))} />
                : shown == null ? <span className="rr-flag">Incomplete</span>
                  : <span className={shown < 75 ? 'rr-flag' : undefined}>{displayGrade.format(shown)}</span>}</td>
            </tr>
          })}</tbody>
          {(draft || saveAction.notice?.kind === 'success') && <tfoot><tr>
            <td colSpan={4}>{draft && <button className="rr-button rr-button--text" type="button" disabled={busy}
              onClick={() => setDraft(addGradeDraft(draft))}><Plus size={14} aria-hidden="true" /> Add subject</button>}</td>
            <td>{draft ? <button className="rr-inline-link rr-final-save" type="submit" disabled={busy}>
              {saveAction.pending ? 'Saving…' : 'Save'}
            </button> : <span className="rr-final-saved" role="status"><CheckCircle2 size={14} aria-hidden="true" /> Saved</span>}</td>
          </tr></tfoot>}
        </table>
        {draft && <p className="rr-help">Leave a field blank to use the calculated grade when one is available.</p>}
        {saveAction.notice?.kind === 'error' && <NoticeBox notice={saveAction.notice} />}
      </GradeReview>}
      {detail.finals.length > 0 && <div className="rr-finals"><h3>Final grades</h3><dl>
        {detail.finals.map(({ subject, grade }) => <div key={subject}><dt>{subject}</dt><dd>{displayGrade.format(grade)}</dd></div>)}
        {detail.general_average !== null && <div><dt>General average</dt><dd>{displayGrade.format(detail.general_average)}</dd></div>}
        {detail.promotion_eligible !== null && <div><dt>Placement decision</dt><dd>{detail.promotion_eligible ? 'Eligible to advance' : 'Retain at current grade'}</dd></div>}
      </dl></div>}
      {lockConfirmation === undefined && <NoticeBox notice={action.notice} />}
      {!canEdit && <p className="rr-help">An administrator locks final grades and confirms next-year placement.</p>}
      {canLock && (
        <form id={lockFormId} className="rr-form" onSubmit={requestLock}>
          {requiresConfirmed
            ? <p className="rr-flag rr-help">Save provisional grades for subjects with incomplete term grades before locking.</p>
            : <p className="rr-help">Locking makes grades and attendance read-only. Do not lock the record if you are not sure about the grades and attendance.</p>}
          <details className="rr-disclosure">
            <summary>Override the calculated average or placement</summary>
            <div className="rr-field-row">
              <label>Confirmed average<input type="number" min="0" max="100" step=".01" value={confirmedAverage} onChange={(event) => setConfirmedAverage(event.target.value)} /></label>
              <Dropdown label="Placement decision" value={confirmedPlacement} onChange={setConfirmedPlacement} options={[
                { value: '', label: 'Use the grades' }, { value: 'eligible', label: 'Eligible to advance' },
                { value: 'retained', label: 'Retain at current grade' },
              ]} />
            </div>
          </details>
        </form>
      )}
      <SchoolYearAttendance detail={detail} showTotals />
      </div>
      {canLock && <div className="rr-promotion-footer">
        <button className="rr-button" type="submit" form={lockFormId} disabled={busy || Boolean(draft) || requiresConfirmed}
          aria-haspopup="dialog">
          <LockKeyhole size={16} aria-hidden="true" /> Lock final grades
        </button>
      </div>}
      {canLock && lockConfirmation !== undefined && (
        <Modal title="Lock final grades?"
          description={
            <span>
              This will make grades and attendance read-only for{" "}
              <strong>{detail.full_name}</strong>.
            </span>
          }
          busy={busy} onClose={() => setLockConfirmation(undefined)}
          footer={dismiss => <>
            <button type="button" className="button secondary" onClick={dismiss} disabled={busy}>Cancel</button>
            <button className="rr-button" type="submit" form={lockConfirmationFormId}
              disabled={busy || lockConfirmation !== 'confirm'}>
              {action.pending === 'locking' ? 'Locking…' : 'Lock final grades'}
            </button>
          </>}>
          <form id={lockConfirmationFormId} className="rr-form" onSubmit={lockRecord}>
            <label>
              <span>Type <strong>confirm</strong> to continue</span>
              <input value={lockConfirmation} onChange={(event) => setLockConfirmation(event.target.value)}
                autoFocus autoComplete="off" autoCapitalize="none" spellCheck={false} disabled={busy} />
            </label>
            <NoticeBox notice={action.notice} />
          </form>
        </Modal>
      )}
      {canPlace && (
        <form className="rr-form" onSubmit={advance}>
          {completion ? <p className="rr-help">This learner is eligible to complete junior high school. No destination section is needed.</p>
            : !nextYear ? <p className="rr-help">Create the following school year and its Grade {targetGrade} sections in School Year &amp; Class Setup.</p>
              : <>
                <Dropdown label={`Destination section · A.Y. ${nextYear.name}`} value={selectedTarget} required
                  disabled={Boolean(action.pending) || destination.busy || !sectionOptions.length} onChange={setTargetSection}
                  placeholder={`Select a Grade ${targetGrade} section`} options={sectionChoices(sectionOptions)} />
                <RemoteStatus busy={destination.busy} error={destination.error} onRetry={() => setDestinationRevision((value) => value + 1)} />
                {!destination.busy && !destination.error && !sectionOptions.length && <p className="rr-help">No Grade {targetGrade} sections have been set up for A.Y. {nextYear.name}.</p>}
              </>}
          <div><button className="rr-button" type="submit" disabled={Boolean(action.pending) || (!completion && !selectedTarget)} aria-busy={action.pending === 'transferring'}>
            {completion ? <GraduationCap size={17} aria-hidden="true" /> : <ArrowRight size={17} aria-hidden="true" />}
            {action.pending ? 'Saving…' : completion ? 'Record Grade 10 completion' : 'Transfer learner'}
          </button></div>
        </form>
      )}
    </Panel>
  )
}

export function Sf10ReviewDialog({ enrollmentId, learnerName, requiredSchoolYear, onClose, openPdfPreview, onRecordChange }: {
  enrollmentId?: number; learnerName: string; requiredSchoolYear?: string
  onClose: () => void; openPdfPreview: () => Promise<void>; onRecordChange?: () => void
}) {
  const [reviewing, setReviewing] = useState(false)
  const [revision, setRevision] = useState(0)
  const reviewRegion = useRef<HTMLDivElement>(null)
  const record = useRemote<StudentDetail>(reviewing && enrollmentId != null ? `/enrollments/${enrollmentId}` : undefined, revision)
  const action = useAction()
  const ready = record.data?.locked === true

  useEffect(() => {
    if (reviewing) reviewRegion.current?.focus({ preventScroll: true })
  }, [reviewing])

  function refreshRecord() {
    setRevision(value => value + 1)
    onRecordChange?.()
  }

  return (
    <Modal wide title={ready ? 'SF10 is ready to preview' : reviewing ? 'Review final grades' : 'SF10 needs locked final grades'}
     onClose={onClose} busy={Boolean(action.pending)}
      footer={!reviewing || ready ? dismiss => <>
        <button className="button secondary" type="button" onClick={dismiss} disabled={Boolean(action.pending)}>{ready ? 'Done' : 'Close'}</button>
        {!reviewing && enrollmentId != null && <button className="button primary" type="button" onClick={() => setReviewing(true)}>
          Proceed to review details <ArrowRight size={16} aria-hidden="true" />
        </button>}
        {ready && <button className="button primary" type="button" aria-haspopup="dialog" disabled={Boolean(action.pending)} aria-busy={action.pending === 'previewing'}
          onClick={() => void action.run('previewing', async () => {
            await openPdfPreview()
            onClose()
          })}>
          <Eye size={16} aria-hidden="true" /> {action.pending ? 'Opening preview…' : 'Preview SF10 PDF'}
        </button>}
      </> : undefined}>
      {!reviewing ?   <p className="rr-help">
          {requiredSchoolYear ? (
            enrollmentId != null
              ? <>Lock <strong>{learnerName}</strong>’s final grades for school year <strong>{requiredSchoolYear}</strong> before releasing the SF10.</>
              : <>No enrollment was found for school year <strong>{requiredSchoolYear}</strong>. Import the learner’s record for that year before releasing the SF10.</>
          ) : enrollmentId != null ? (
            <>
              You can’t generate an SF10 for <strong>{learnerName}</strong> until
              at least one school year has locked final grades.
              Review the learner’s term grades and attendance, then lock
              the final grades when they’re ready.
            </>
          ) : (
            'No enrollment is available to review. Import the learner’s masterlist or historical grades first.'
          )}
        </p>
        : <div className="rr-page rr-sf10-review" ref={reviewRegion} tabIndex={-1}>
          <RemoteStatus busy={record.busy && !record.data} error={record.error} onRetry={() => setRevision(value => value + 1)} />
          {record.data && <PromotionReview detail={record.data} section={record.data.section} year={record.data.year} refresh={refreshRecord} />}
          <NoticeBox notice={action.notice} />
        </div>}
    </Modal>
  )
}

const displayGrade = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })

function SectionWorkspace({ view, section, year, years, registrar, refresh, revision, roster, paginate, term }: {
  view: RosterView; section: Section; year: Year; years: Year[]; registrar: boolean; refresh: () => void; revision: number
  roster: ReturnType<typeof useRemote<Student[]>>; paginate: boolean; term: number
}) {
  const [selected, setSelected] = useState<number>()
  const detailPanel = useRef<HTMLDivElement>(null)
  const detail = useRemote<StudentDetail>(selected == null ? undefined : `/enrollments/${selected}`, revision)
  useEffect(() => {
    if (selected == null) return
    detailPanel.current?.focus({ preventScroll: true })
    detailPanel.current?.scrollIntoView({ block: 'nearest' })
  }, [selected])
  return (
    <div className={`rr-roster-layout${selected != null ? ' rr-roster-layout--selected' : ''}`}>
      <LearnerTablePanel view={view}>
        <RemoteStatus busy={roster.busy && !roster.data} error={roster.error} onRetry={roster.refresh} />
        {roster.data && <StudentList students={roster.data} selected={selected} view={view} paginate={paginate}
          onSelect={(id) => setSelected(id === selected ? undefined : id)} />}
      </LearnerTablePanel>
      {selected != null && (
        <div className="rr-detail" ref={detailPanel} tabIndex={-1} role="region" aria-label="Selected learner record">
          <RemoteStatus busy={detail.busy && !detail.data} error={detail.error} onRetry={detail.refresh} />
          {detail.data && <>
            {view === 'promotion' && <PromotionReview key={selected} detail={detail.data} section={section} year={year} years={years}
              refresh={refresh} canEdit={registrar} />}
            {view === 'grades' && <LearnerGradeEditor key={`${selected}-${term}`} detail={detail.data} term={term} refresh={detail.refresh} />}
            {(view === 'records' || view === 'monitoring') && <MasterlistProfile key={selected} detail={detail.data}
              registrar={registrar} refresh={refresh} monitoring={view === 'monitoring'} />}
          </>}
        </div>
      )}
    </div>
  )
}

type SetupAction = ReturnType<typeof useAction>

function SetupSection({ title, children }: { title: string; children: ReactNode }) {
  return <section className="rr-setup-section"><h3>{title}</h3>{children}</section>
}

function SetupEmpty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return <div className="rr-setup-empty"><p className="rr-help">{children}</p>{action}</div>
}

function SetupList({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  if (!count) return <section className="rr-setup-disclosure" aria-label={title}>{children}</section>

  return <details className="rr-setup-disclosure">
    <summary><ChevronRight size={16} aria-hidden="true" /><strong>{title}</strong><span>{count}</span></summary>
    <div>{children}</div>
  </details>
}

function YearSetup({ formId, years, yearStatus, refresh, action }: {
  formId: string; years: Year[]; yearStatus: ReactNode; refresh: () => void; action: SetupAction
}) {
  function createYear(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    void action.run('creating', async () => {
      const cleanName = String(fields.get('school_year') ?? '').trim()
      const match = /^(?:SY\s+)?(\d{4})\s*[-–—]\s*(\d{4})$/i.exec(cleanName)
      if (!match || Number(match[2]) !== Number(match[1]) + 1) throw new Error('Enter consecutive years, for example 2026-2027.')
      await api('/years', jsonBody('POST', { name: `${match[1]}-${match[2]}`, active: fields.has('active') }))
      form.reset()
      refresh()
      return successful('School year created.')
    })
  }
  return (
    <>
      <form id={formId} className="rr-form" onSubmit={createYear}>
        <div className="rr-setup-field">
          <div className="rr-year-label">
            <label htmlFor={`${formId}-year`}>School year</label>
            <label className="rr-checkbox"><input name="active" type="checkbox" /> Set as active year</label>
          </div>
          <input id={`${formId}-year`} name="school_year" required placeholder="2026-2027" />
        </div>
      </form>
      {yearStatus}
      {(years.length > 0 || !yearStatus) && <SetupList title="Saved school years" count={years.length}>
        {years.length > 0 ? <ul className="rr-setup-list">{years.map((year) => (
          <li key={year.id}><strong>{year.name}</strong>{year.active ? <span className="rr-badge">Active</span>
            : <button className="rr-button rr-button--text" type="button" disabled={Boolean(action.pending)} onClick={() => void action.run('activating', async () => {
              await api(`/years/${year.id}/activate`, { method: 'POST' })
              refresh()
              return successful(`${year.name} is now active.`)
            })}>Set active <ArrowRight size={15} aria-hidden="true" /></button>}</li>
        ))}</ul> : <SetupEmpty>No school years have been added.</SetupEmpty>}
      </SetupList>}
    </>
  )
}

function SectionSetup({ formId, year, sections, sectionStatus, refresh, action }: {
  formId: string; year: Year; sections: Section[]; sectionStatus: ReactNode; refresh: () => void; action: SetupAction
}) {
  const staff = useRemote<User[]>('/staff')
  const assigneeOptions = (staff.data ?? []).map(member => ({
    value: member.id,
    label: member.role === 'registrar' ? `${member.name} (Admin)` : member.name,
  }))
  const [name, setName] = useState('')
  const [grade, setGrade] = useState(7)
  const [adviser, setAdviser] = useState('')
  function createSection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('creating section', async () => {
      if (!name.trim()) throw new Error('Enter a section name.')
      const adviserId = assigneeOptions.find(option => String(option.value) === adviser)?.value ?? null
      await api('/sections', jsonBody('POST', { year_id: year.id, grade_level: grade, name: name.trim(), adviser_id: adviserId }))
      setName('')
      setAdviser('')
      refresh()
      return successful('Section created.')
    })
  }
  return (
    <>
      <RemoteStatus busy={staff.busy && !staff.data} error={staff.error} onRetry={staff.refresh} />
      <SetupSection title="Add a section">
        <form id={formId} className="rr-form" onSubmit={createSection}>
          <div className="rr-field-row">
            <Dropdown label="Grade level" value={grade} onChange={value => setGrade(Number(value))}
              options={gradeLevels.map(value => ({ value, label: `Grade ${value}` }))} />
            <label>Section name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} placeholder="e.g. Sampaguita" /></label>
          </div>
          <Dropdown label="Adviser" value={adviser} onChange={setAdviser}
            options={[{ value: '', label: 'No adviser assigned' }, ...assigneeOptions]} />
        </form>
      </SetupSection>
      {sectionStatus}
      {(sections.length > 0 || !sectionStatus) && <SetupList title="Adviser assignments" count={sections.length}>
        {sections.length > 0 ? <ul className="rr-setup-list rr-section-assignments">{sections.map((section) => (
          <li key={section.id}>
            <strong>Grade {section.grade_level} – {section.name}<small>Section ID: {section.id}</small></strong>
            <Dropdown
              aria-label={`Adviser for Grade ${section.grade_level} ${section.name}`}
              value={section.adviser_id ?? ''}
              disabled={Boolean(action.pending) || !staff.data}
              onChange={value => {
                const adviserId = assigneeOptions.find(option => String(option.value) === value)?.value ?? null
                void action.run('assigning', async () => {
                  await api(`/sections/${section.id}/adviser`, jsonBody('PUT', { adviser_id: adviserId }))
                  refresh()
                  return successful(`Adviser assignment updated for ${section.name}.`)
                })
              }}
              options={[{ value: '', label: 'Unassigned' }, ...assigneeOptions]} />
          </li>
        ))}</ul> : <SetupEmpty>No sections have been added for this school year.</SetupEmpty>}
      </SetupList>}
    </>
  )
}

const adviserAccountTitle = 'Create an Adviser Account'

export function AdviserAccountDialog({ years, preferredYearId, yearStatus, onClose, onStaffChange }: {
  years: Year[]; preferredYearId?: number; yearStatus?: ReactNode; onClose: () => void; onStaffChange: () => void
}) {
  const action = useAction()
  const formId = useId()
  const [role, setRole] = useState<User['role']>('adviser')
  const [yearId, setYearId] = useState(preferredYearId)
  const [sectionId, setSectionId] = useState('')
  const year = years.find(entry => entry.id === yearId) ?? years.find(entry => entry.active) ?? years[0]
  const sections = useRemote<Section[]>(year ? `/sections?year_id=${year.id}` : undefined)
  const sectionLoading = sections.busy && !sections.data
  const sectionStatus = sectionLoading || sections.error
    ? <RemoteStatus busy={sectionLoading} error={sections.error} onRetry={sections.refresh} />
    : !year && yearStatus
  const availableSections = sectionStatus ? [] : (sections.data ?? []).filter(section => section.adviser_id == null)
  const assignment = availableSections.find(section => String(section.id) === sectionId)
  const busy = Boolean(action.pending)
  const submitLabel = usesCognito ? 'Send email invitation' : 'Create account'
  const busyLabel = usesCognito ? 'Sending…' : 'Creating…'

  function createStaff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    void action.run('creating staff', async () => {
      const request = jsonBody('POST', {
        first_name: String(fields.get('first_name')).trim(),
        last_name: String(fields.get('last_name')).trim(),
        email: String(fields.get('email')).trim(),
        role,
        ...(assignment ? { section_id: assignment.id } : {}),
      })
      const result = await api<{ invitation_sent: boolean; local_password: string | null }>('/staff/invitations', request)
        .catch((error: unknown) => {
          if (error instanceof ApiError) {
            if (error.status === 404) {
              throw new Error('This SMART server does not have the staff invitation endpoint. Ask your administrator to check the API deployment.')
            }
            if (error.status === 409 || error.status === 502) {
              if (assignment) sections.refresh()
              onStaffChange()
            }
          }
          throw error
        })
      form.reset()
      setRole('adviser')
      setSectionId('')
      if (assignment) sections.refresh()
      onStaffChange()
      return successful(result.invitation_sent ? invitationSentMessage : result.local_password
        ? `Local account created. Sign-in password: ${result.local_password}` : 'Local account created.')
    })
  }
  return (
    <Modal title={adviserAccountTitle} wide onClose={onClose} busy={busy}
      description={usesCognito ? 'Invite a staff member by school email. Cognito sends a temporary password.' : 'Create a local staff account and generate a sign-in password.'}
      footer={dismiss => <>
        {action.notice && <div className="rr-setup-feedback"><NoticeBox notice={action.notice} /></div>}
        <div className="rr-setup-actions">
          <button type="button" className="button secondary" onClick={dismiss} disabled={busy}>Done</button>
          <button className="rr-button" type="submit" form={formId} disabled={busy} aria-busy={busy}>
            <Plus size={16} aria-hidden="true" />
            {busy ? busyLabel : submitLabel}
          </button>
        </div>
      </>}>
      <div className="rr-setup-modal-body">
        <form id={formId} className="rr-form" onSubmit={createStaff}>
          <div className="rr-field-row">
            <label>First name<input name="first_name" required readOnly={busy} maxLength={120} autoComplete="given-name" /></label>
            <label>Last name<input name="last_name" required readOnly={busy} maxLength={120} autoComplete="family-name" /></label>
          </div>
          <div className="rr-field-row">
            <label>School email<input name="email" type="email" required readOnly={busy} maxLength={254} autoComplete="off" /></label>
            <Dropdown label="Role" value={role} disabled={busy} onChange={value => setRole(value === 'registrar' ? 'registrar' : 'adviser')}
              options={[
                { value: 'adviser', label: staffRoleLabels.adviser },
                { value: 'registrar', label: staffRoleLabels.registrar },
              ]} />
          </div>
          {year && <div className="rr-field-row">
            <Dropdown label="School year" value={year.id} animateSelection disabled={busy}
              options={years.map(entry => ({ value: entry.id, label: entry.name }))}
              onChange={value => {
                setYearId(Number(value))
                setSectionId('')
              }} />
            {!sectionStatus && <Dropdown label="Grade level & section (optional)" value={assignment?.id ?? ''}
              disabled={busy || availableSections.length === 0} onChange={setSectionId}
              options={availableSections.length ? [{ value: '', label: 'Leave unassigned' }, ...sectionChoices(availableSections)] : []}
              placeholder="No unassigned sections" />}
          </div>}
          {sectionStatus || (!year && <p className="rr-setup-empty rr-help" role="status">No school years are available.</p>)}
        </form>
      </div>
    </Modal>
  )
}

function HistoryImport({ action }: { action: SetupAction }) {
  return (
    <>
      <ol className="rr-import-steps">
        <li>
          <strong><button className="rr-inline-link" type="button" disabled={Boolean(action.pending)}
            aria-label="Download the Excel template"
            onClick={() => void action.run('downloading', () => download('/history/template', 'SMART-prior-final-grades.xlsx'))}>
            Download
          </button>{' the Excel template'}</strong>
          <p>Use this workbook so the column headers match.</p>
        </li>
        <li><strong>Enter prior final grades</strong><p>Use the section IDs listed under Configure Grade Levels and Advisers.</p></li>
        <li><strong>Upload the completed workbook</strong><p>Review the import result here before closing the dialog.</p></li>
      </ol>
      <WorkbookDropzone label="Upload grades" action={action} onFile={file => void action.runUpload(file, 'importing', 'Importing historical grades…', async onUploadProgress => {
        const result = await api<{ created: number }>('/history/import', { method: 'POST', body: fileBody(file), onUploadProgress })
        return successful(`Prior final grades imported: ${result.created} learner records created.`)
      })} />
    </>
  )
}

function HistorySetup({ formId, year, sections, action }: {
  formId: string; year?: Year; sections: Section[]; action: SetupAction
}) {
  const [lrn, setLrn] = useState('')
  const [name, setName] = useState('')
  const [sectionId, setSectionId] = useState('')
  const [status, setStatus] = useState('active')
  const [rows, setRows] = useState(() => gradeDrafts([]))
  const learnerNameRef = useRef<HTMLInputElement>(null)
  const busy = Boolean(action.pending)
  const section = sections.find((entry) => String(entry.id) === sectionId)
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('saving', async () => {
      if (!section) throw new Error('Select the historical section.')
      const finals = readGrades(rows)
      if (!finals.length) throw new Error('Enter at least one final grade.')
      await api('/history', jsonBody('POST', {
        lrn: lrn.trim(), full_name: name.trim(), section_id: section.id, finals,
        status: status === 'completed' && section.grade_level !== 10 ? 'active' : status,
      }))
      setLrn('')
      setName('')
      setStatus('active')
      setRows(gradeDrafts([]))
      learnerNameRef.current?.focus()
      return successful('Prior final grades saved.')
    })
  }
  return (
    <>
      {!sections.length ? (
        <SetupEmpty>{year ? 'Select a school year with at least one section.' : 'Add the historical school year and section before entering grades.'}</SetupEmpty>
      ) : (
        <form id={formId} className="rr-form" onSubmit={save}>
          <SetupSection title="Learner details">
            <div className="rr-field-row">
              <label>Learner name<input ref={learnerNameRef} required maxLength={160} readOnly={busy} value={name} onChange={(event) => setName(event.target.value)} /></label>
              <label>Learner reference number<input required inputMode="numeric" pattern="[0-9]{12}" maxLength={12} readOnly={busy} value={lrn} onChange={(event) => setLrn(event.target.value)} /></label>
              <Dropdown label="Historical section" required value={section?.id ?? ''} disabled={busy}
                placeholder="Select a section" options={sectionChoices(sections)}
                onChange={value => { setSectionId(value); setStatus('active') }} />
              <Dropdown label="Historical placement" value={status} onChange={setStatus} disabled={busy} options={[
                { value: 'active', label: 'Not recorded' }, { value: 'promoted', label: 'Promoted' },
                { value: 'retained', label: 'Retained' },
                ...(section?.grade_level === 10 ? [{ value: 'completed', label: 'Completed Grade 10' }] : []),
              ]} />
            </div>
          </SetupSection>
          <SetupSection title="Final grades">
            <GradeFields rows={rows} onChange={setRows} disabled={busy} allowRemove
              footerAction={<button className="rr-button rr-button--text" type="submit" disabled={busy}>
                Proceed to next learner <ArrowRight size={16} aria-hidden="true" />
              </button>} />
          </SetupSection>
        </form>
      )}
    </>
  )
}

type TemplateStatus = { configured: boolean; page_count: number | null; updated_at: string | null }

function TemplateSetup({ formId, action }: {
  formId: string; action: SetupAction
}) {
  const templates = useRemote<Record<TemplateType, TemplateStatus>>('/forms/templates')
  const [kind, setKind] = useState<TemplateType>('sf9')
  const [template, setTemplate] = useState<File>()
  const [mapping, setMapping] = useState('')
  const [previewForm, setPreviewForm] = useState<TemplateType>()
  const [previewRevision, setPreviewRevision] = useState(0)
  const previewId = useId()
  const busy = Boolean(action.pending)
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    if (!template) return
    void action.runUpload(template, 'uploading', 'Saving official template…', async onUploadProgress => {
      const body = new FormData()
      body.append('template', template)
      if (kind !== 'sf1') {
        let parsed: unknown
        try { parsed = JSON.parse(mapping) } catch { throw new Error('Enter a valid JSON field mapping.') }
        if (!parsed || typeof parsed !== 'object' || !('fields' in parsed) || !Array.isArray(parsed.fields) || !parsed.fields.length) {
          throw new Error('The mapping must be a JSON object with at least one field in its fields array.')
        }
        body.append('mapping', mapping)
      }
      await api(`/forms/templates/${kind}`, { method: 'POST', body, onUploadProgress })
      form.reset()
      setTemplate(undefined)
      setMapping('')
      templates.refresh()
      if (previewForm === kind) setPreviewRevision(value => value + 1)
      return successful(`Official ${kind.toUpperCase()} template saved.`)
    })
  }
  return (
    <div className="rr-template-layout">
      <div>
        <RemoteStatus busy={templates.busy && !templates.data} error={templates.error} onRetry={templates.refresh} />
        {templates.data && <SetupSection title="Current templates">
          <ul className="rr-template-status">{templateTypes.map((form) => {
            const status = templates.data?.[form]
            const selected = previewForm === form
            const label = status?.configured
              ? `${status.updated_at ? 'Uploaded' : 'Built-in default'} · ${status.page_count} ${status.page_count === 1 ? 'page' : 'pages'}`
              : 'Not configured'
            return <li key={form}>
              <button type="button" aria-expanded={selected} aria-controls={selected ? previewId : undefined}
                disabled={!status?.configured || busy} onClick={() => setPreviewForm(selected ? undefined : form)}>
                <strong>{form.toUpperCase()}</strong><span className={`rr-badge${status?.configured ? '' : ' rr-badge--neutral'}`}>{label}</span>
              </button>
            </li>
          })}</ul>
        </SetupSection>}
      </div>
      <SetupSection title="Template details">
        <form id={formId} className="rr-form" onSubmit={save}>
          <Dropdown className="rr-template-kind" label="Form" value={kind} disabled={busy} onChange={value => {
            setKind(value as TemplateType)
            action.clearNotice()
          }} options={templateTypes.map(value => ({ value, label: value.toUpperCase() }))} />
          <FileDropzone label="Attach official blank PDF" accept={usesCognito ? '.pdf' : '.pdf,application/pdf'} formats="PDF · Up to 5 MB"
            file={template} upload={action.upload} retry="submit" required disabled={busy} onFile={file => {
              setTemplate(file)
              action.clearNotice()
            }} />
          {kind === 'sf1' ? <p className="rr-help">SF1 is shared as a blank PDF and does not need a field mapping.</p> : <>
            <label>Field mapping (JSON)<textarea required rows={4} readOnly={busy} value={mapping} onChange={(event) => setMapping(event.target.value)}
              placeholder={'{"fields":[{"path":"student.full_name","page":1,"x":72,"y":680}]}'}
              aria-describedby="rr-template-help" /></label>
            <p id="rr-template-help" className="rr-help">Enter the PDF page and coordinates for each field.</p>
            <details className="rr-disclosure">
              <summary>Mapping format and examples</summary>
              <p className="rr-help">Pages start at 1. Measure x and y in PDF points from the lower-left of the visible, upright page. The y value is the text baseline; larger values place text higher. Available paths include <code>student.full_name</code>, <code>student.lrn</code>, <code>subjects_by_key.english.final_grade</code>, and for SF10, <code>history_by_grade_level.7.school_year</code>.</p>
            </details>
          </>}
        </form>
      </SetupSection>
      {previewForm && <FormTemplatePreview key={`${previewForm}:${previewRevision}`} id={previewId}
        className="rr-template-preview" title={`Current ${previewForm.toUpperCase()} template`} form={previewForm}
        thumbnailSize={templateThumbnailSize} />}
    </div>
  )
}

const yearTile = { id: 'years', title: 'Setup A School Year', description: 'Create school years and choose the active year.', icon: CalendarDays, tone: 'lavender', registrar: true } as const
const masterlistTile = { id: 'masterlist', title: 'Manage Student Masterlists', description: 'Upload a student masterlist to create or update learner profiles by LRN.', icon: FileSpreadsheet, tone: 'lavender', registrar: false } as const
const setupTiles = [
  yearTile,
  { id: 'accounts', title: adviserAccountTitle, description: 'Create a SMART account for an adviser or administrator.', icon: UserRoundPlus, tone: 'mint', registrar: true },
  { id: 'sections', title: 'Configure Grade Levels and Advisers', description: 'Set up grade level and sections and assign their advisers.', icon: UsersRound, tone: 'peach', registrar: true },
  { id: 'templates', title: 'Manage Form Templates', description: 'View, configure, or replace the official SF9 and SF10 templates.', icon: Settings2, tone: 'peach', registrar: true },
  masterlistTile,
  { id: 'history', title: 'Historical Grades Import', description: 'Import or enter previous years’ final grades for permanent SF10 records.', icon: BookOpen, tone: 'mint', registrar: true },
] as const

type SetupTile = typeof setupTiles[number]
const setupDialogCopy = {
  years: [
    { description: 'Create a school year or set a saved year as active.', submit: 'Create school year', pending: 'creating', busyLabel: 'Creating…', icon: Plus },
  ],
  sections: [
    { description: 'Add Grade 7–10 sections and assign their advisers.', submit: 'Create section', pending: 'creating section', busyLabel: 'Creating…', icon: Plus },
  ],
  history: [
    { label: 'Import Excel', description: 'Add historical grades to SF10 records from an Excel workbook.' },
    { label: 'Enter manually', description: 'Add a learner’s final grades for a previous school year.', submit: 'Save grades', pending: 'saving', busyLabel: 'Saving…', icon: CheckCircle2 },
  ],
  masterlist: [
    { description: 'Create or update learner profiles from SF1, an ECR, or a SMART masterlist workbook.' },
  ],
  templates: [
    { description: 'Upload a blank SF1, SF9, or SF10 PDF. SF9 and SF10 also require a field mapping.', submit: 'Save official template', pending: 'uploading', busyLabel: 'Uploading…', icon: Upload },
  ],
} as const

type SetupData = {
  years: Year[]
  year?: Year
  sections: Section[]
  section?: Section
  yearPicker: (showIcon?: boolean, disabled?: boolean, onSelection?: () => void) => ReactNode
  yearStatus: ReactNode
  sectionPicker: ReactNode
  sectionStatus: ReactNode
  onSection: (id: number) => void
  refreshYears: () => void
  refreshSections: () => void
  refreshRoster: () => void
  refreshDetails: () => void
}

function SetupDialog({
  tile: entryTile, registrar, onClose, years, year, sections, section, yearPicker, yearStatus, sectionPicker, sectionStatus,
  onSection, refreshYears, refreshSections, refreshRoster, refreshDetails,
}: SetupData & {
  tile: Exclude<SetupTile, { id: 'accounts' }>
  registrar: boolean
  onClose: () => void
}) {
  const action = useAction()
  const [alternate, setAlternate] = useState(false)
  const [configuringClass, setConfiguringClass] = useState(false)
  const [useWorkbookClass, setUseWorkbookClass] = useState(false)
  const [workbookFollowup, setWorkbookFollowup] = useState<WorkbookFollowup>()
  const [importGrades, setImportGrades] = useState(false)
  const [importAttendance, setImportAttendance] = useState(false)
  const [generateSf9, setGenerateSf9] = useState(false)
  const [sf9Preview, setSf9Preview] = useState<{ blob: Blob; name: string }>()
  const bodyRef = useRef<HTMLDivElement>(null)
  const formId = useId()
  const alternateFormId = `${formId}-alternate`
  const followupFormId = `${formId}-followup`
  const busy = Boolean(action.pending)
  const masterlistFlow = entryTile.id === 'masterlist'
  const gradesSaved = workbookFollowup?.gradesSaved ?? false
  const attendanceSaved = workbookFollowup?.attendanceSaved ?? false
  const saveWorkbookGrades = importGrades && !gradesSaved
  const saveWorkbookAttendance = importAttendance && !attendanceSaved
  const hasSelectedWork = saveWorkbookGrades || saveWorkbookAttendance || generateSf9
  const tile = configuringClass ? yearTile : entryTile
  const screens = setupDialogCopy[tile.id]
  const heading = (alternate && screens[1]) || screens[0]
  const importing = tile.id === 'history' && !alternate
  const hasForm = 'submit' in heading && (tile.id !== 'sections' || !!year) &&
    (tile.id !== 'history' || sections.length > 0)
  const SubmitIcon = 'icon' in heading ? heading.icon : null
  const yearControls = year && <fieldset className="rr-setup-context" disabled={busy}>{yearPicker(false)}</fieldset>
  const selectionStatus = year ? sectionStatus : yearStatus
  const workbookYear = registrar && year && !sectionStatus && (!section || useWorkbookClass) ? year : undefined
  function showClassSetup(show: boolean) {
    bodyRef.current?.focus()
    action.clearNotice()
    setConfiguringClass(show)
  }

  function processWorkbook(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!workbookFollowup || !hasSelectedWork) return
    const { file, sectionId } = workbookFollowup
    void action.runUpload(file, 'processing workbook', 'Processing workbook…', async onUploadProgress => {
      const savedGrades = gradesSaved || saveWorkbookGrades
      const savedAttendance = attendanceSaved || saveWorkbookAttendance
      if (saveWorkbookGrades || saveWorkbookAttendance) {
        const query = `include_grades=${saveWorkbookGrades}&include_attendance=${saveWorkbookAttendance}`
        await api(`/sections/${sectionId}/grades/import-workbook?${query}`, { method: 'POST', body: fileBody(file), onUploadProgress })
        refreshDetails()
        setWorkbookFollowup({ ...workbookFollowup, gradesSaved: savedGrades, attendanceSaved: savedAttendance })
      }
      if (generateSf9) {
        onUploadProgress({ phase: 'processing' })
        try {
          const blob = await apiBlob(`/forms/sf9/sections/${sectionId}`)
          setSf9Preview({ blob, name: `SMART-SF9-section-${sectionId}.pdf` })
        } catch {
          return {
            kind: 'error',
            message: `${savedGrades || savedAttendance ? 'Your workbook data was saved, but the SF9 preview couldn’t open.' : 'The SF9 preview couldn’t open.'} Try again.`,
          }
        }
      }
      bodyRef.current?.focus()
      setWorkbookFollowup(undefined)
      const messages = []
      if (savedGrades) messages.push('Term grades saved.')
      if (savedAttendance) messages.push('School-year attendance saved.')
      if (generateSf9) messages.push('SF9 batch PDF generated.')
      return successful(messages.join(' '))
    })
  }

  const feedback = <NoticeBox notice={action.notice} />
  const showYearSuccessBelowList = tile.id === 'years' && action.notice?.kind === 'success'

  if (sf9Preview) return <FilePreviewModal title="SF9 preview" name={sf9Preview.name} mime="application/pdf"
    file={sf9Preview} onClose={() => setSf9Preview(undefined)} />

  return (
    <Modal title={workbookFollowup ? 'Process workbook data' : tile.title}
      description={workbookFollowup ? 'Choose what to process, or leave all options unchecked to keep only the saved masterlist.'
        : heading.description}
      onClose={onClose} busy={busy} wide className={tile.id === 'templates' ? 'rr-template-modal' : undefined}
      footer={dismiss => <>
        {tile.id === 'history' && <button type="button" className="button secondary rr-history-done"
          onClick={dismiss} disabled={busy}>Done</button>}
        {!masterlistFlow && !showYearSuccessBelowList && action.notice && <div className="rr-setup-feedback">{feedback}</div>}
        {workbookFollowup ? <div className="rr-setup-actions">
          <button type={hasSelectedWork ? 'submit' : 'button'} form={followupFormId} className="rr-button"
            onClick={hasSelectedWork ? undefined : dismiss} disabled={busy}>
            {busy ? 'Processing…' : hasSelectedWork ? 'Process selected' : 'Done'}
          </button>
        </div> : <div className="rr-setup-actions">
          {tile.id !== 'history' && <button type="button" className="button secondary" onClick={configuringClass ? () => showClassSetup(false) : dismiss} disabled={busy}>
            {configuringClass ? 'Back to upload' : 'Done'}
          </button>}
          {hasForm && <button className="rr-button" type="submit" form={alternate ? alternateFormId : formId}
            disabled={busy} aria-busy={action.pending === heading.pending}>
            {SubmitIcon && <SubmitIcon size={16} aria-hidden="true" />} {action.pending === heading.pending ? heading.busyLabel : heading.submit}
          </button>}
        </div>}
      </>}>
      <div className="rr-setup-modal-body" ref={bodyRef} tabIndex={-1}>
        {workbookFollowup ? <>
          <NoticeBox notice={workbookFollowup.masterlistNotice} />
          {action.upload && <UploadFileCard file={workbookFollowup.file} upload={action.upload} />}
          {action.notice?.kind === 'error' && feedback}
          <form id={followupFormId} onSubmit={processWorkbook}>
            <fieldset className="rr-checklist" disabled={busy}>
              <legend>Grades and attendance data are found. Choose what to process:</legend>
              {workbookFollowup.terms.length > 0 && <label className="rr-checklist-option">
                <input type="checkbox" checked={importGrades || gradesSaved}
                  disabled={gradesSaved} onChange={event => setImportGrades(event.target.checked)}
                  aria-labelledby={`${followupFormId}-grades-label`} aria-describedby={`${followupFormId}-grades-detail`} />
                <span>
                  <strong id={`${followupFormId}-grades-label`}>Import term grades</strong>
                  <small id={`${followupFormId}-grades-detail`}>{gradesSaved ? 'Grades already saved.' : `Workbook grades found in ${workbookFollowup.terms.map(term => `Term ${term}`).join(', ')}.`}</small>
                </span>
              </label>}
              {workbookFollowup.attendanceAvailable && <label className="rr-checklist-option">
                <input type="checkbox" checked={importAttendance || attendanceSaved} disabled={attendanceSaved}
                  onChange={event => setImportAttendance(event.target.checked)}
                  aria-labelledby={`${followupFormId}-attendance-label`} aria-describedby={`${followupFormId}-attendance-detail`} />
                <span>
                  <strong id={`${followupFormId}-attendance-label`}>Import school-year attendance</strong>
                  <small id={`${followupFormId}-attendance-detail`}>{attendanceSaved ? 'Attendance already saved.' : 'Read monthly attendance from ATTENDANCE RECORD SUMMARY.'}</small>
                </span>
              </label>}
              {/* <label className="rr-checklist-option">
                <input type="checkbox" checked={generateSf9} onChange={event => setGenerateSf9(event.target.checked)}
                  aria-labelledby={`${followupFormId}-sf9-label`} aria-describedby={`${followupFormId}-sf9-detail`} />
                <span>
                  <strong id={`${followupFormId}-sf9-label`}>Generate SF9 batch PDF</strong>
                  <small id={`${followupFormId}-sf9-detail`}>{saveWorkbookGrades || saveWorkbookAttendance
                    ? 'Save the selected data first, then preview the section’s SF9.'
                    : 'Preview the section’s SF9 using the records already saved in SMART.'}</small>
                </span>
              </label> */}
            </fieldset>
          </form>
        </> : <>
        {masterlistFlow && !showYearSuccessBelowList && feedback}
        {screens.length === 2 && <div className="rr-segment" role="group" aria-label={`${tile.title} options`}>
          {screens.map(({ label }, index) => {
            const isAlternate = index === 1
            return <button key={label} type="button" aria-pressed={alternate === isAlternate} disabled={busy}
              onClick={() => {
                if (alternate === isAlternate) return
                action.clearNotice()
                setAlternate(isAlternate)
              }}>{label}</button>
          })}
        </div>}
        {tile.id === 'years' && <>
          <YearSetup formId={formId} years={years} yearStatus={yearStatus} refresh={refreshYears} action={action} />
          {showYearSuccessBelowList && feedback}
        </>}
        {tile.id === 'sections' && <>
          {yearControls}
          {year
            ? <SectionSetup key={year.id} formId={formId} year={year} sections={sections} sectionStatus={sectionStatus} refresh={refreshSections} action={action} />
            : yearStatus || <SetupEmpty>Create a school year to start adding sections.</SetupEmpty>}
        </>}
        {tile.id === 'masterlist' && <>
          {year && <fieldset className="rr-setup-context rr-setup-context--class" disabled={busy}>
            {yearPicker(true, busy, action.clearNotice)}
            {section ? <SectionPicker sections={sections} includeWorkbook={registrar} disabled={busy}
              value={useWorkbookClass ? workbookSectionChoice.value : section.id} onChange={value => {
                action.clearNotice()
                const fromWorkbook = value === workbookSectionChoice.value
                setUseWorkbookClass(fromWorkbook)
                if (!fromWorkbook) onSection(Number(value))
              }} /> : sectionPicker}
          </fieldset>}
          {selectionStatus}
          {!section && !selectionStatus && <SetupEmpty action={registrar && !year && (
            <button type="button" className="rr-button rr-button--secondary" onClick={() => showClassSetup(true)}>
              <Plus size={16} aria-hidden="true" /> Set up a school year
            </button>
          )}>
            {year ? 'No sections are available for this school year.' : 'A school year and section are required to upload a masterlist.'}{' '}
            {!registrar && 'Select another school year or ask the administrator to assign you a section.'}
          </SetupEmpty>}
          {section && !useWorkbookClass && <div className="rr-buttons">
            <button type="button" className="rr-button rr-button--secondary" disabled={busy}
              onClick={() => void action.run('downloading', () => download(`/sections/${section.id}/masterlist`, `SMART-masterlist-${section.id}.xlsx`))}>
              <ArrowDownToLine size={16} aria-hidden="true" /> Download class masterlist
            </button>
          </div>}
          <MasterlistActions section={section} workbookYear={workbookYear} onSection={id => {
            setUseWorkbookClass(false)
            onSection(id)
          }} refresh={refreshRoster} refreshSections={refreshSections}
            action={action} onWorkbookContents={workbook => {
              bodyRef.current?.focus()
              setImportGrades(false)
              setImportAttendance(false)
              setGenerateSf9(false)
              setWorkbookFollowup(workbook)
            }} />
        </>}
        {tile.id === 'history' && <>
          {importing && <div className="rr-setup-mode"><HistoryImport action={action} /></div>}
          <div className="rr-setup-mode" hidden={!alternate}>
            {yearControls}
            {selectionStatus}
            {(sections.length > 0 || !selectionStatus) && <HistorySetup key={year?.id} formId={alternateFormId}
              year={year} sections={sections} action={action} />}
          </div>
        </>}
        {tile.id === 'templates' && <TemplateSetup formId={formId} action={action} />}
        </>}
      </div>
    </Modal>
  )
}

function SetupTileButton({ title, description, icon: Icon, tone, onClick }: {
  title: string; description: string; icon: typeof FileSpreadsheet; tone: string; onClick: () => void
}) {
  const titleId = useId()
  const descriptionId = useId()
  return <button type="button" className="panel rr-setup-tile" aria-haspopup="dialog"
    aria-labelledby={titleId} aria-describedby={descriptionId} onClick={onClick}>
    <span className={`tile-icon ${tone}`}><Icon size={21} aria-hidden="true" /></span>
    <ArrowUpRight className="rr-setup-arrow" size={17} aria-hidden="true" />
    <strong id={titleId}>{title}</strong>
    <span id={descriptionId}>{description}</span>
  </button>
}

export function DepEdFormTemplates() {
  const [selected, setSelected] = useState<TemplateType>()
  const template = useTemplatePreview(selected)
  return <div className="rr-page rr-page--setup">
    <div className="rr-setup-grid">
      {templateTypes.map(form => {
        const { title, description, icon, tone } = templateOptions[form]
        return <SetupTileButton key={form} title={`${form.toUpperCase()} · ${title}`} description={description}
          icon={icon} tone={tone} onClick={() => setSelected(form)} />
      })}
    </div>
    {selected && <FilePreviewModal title={`${selected.toUpperCase()} · ${templateOptions[selected].title}`}
      name={`${selected.toUpperCase()}-blank.pdf`} mime="application/pdf"
      file={template.data ? { blob: template.data } : undefined} loadError={template.error}
      onClose={() => setSelected(undefined)} />}
  </div>
}

function SchoolSetup({ registrar, ...props }: SetupData & { registrar: boolean }) {
  const [selected, setSelected] = useState<SetupTile>()
  return (
    <>
      <div className="rr-setup-grid">
        {setupTiles.filter(tile => registrar || !tile.registrar).map(tile => (
          <SetupTileButton key={tile.id} title={tile.title} description={tile.description}
            icon={tile.icon} tone={tile.tone} onClick={() => setSelected(tile)} />
        ))}
      </div>
      {selected?.id === 'accounts' ? <AdviserAccountDialog years={props.years} preferredYearId={props.year?.id}
        yearStatus={props.yearStatus} onStaffChange={props.refreshSections} onClose={() => setSelected(undefined)} />
        : selected && <SetupDialog key={selected.id} tile={selected} registrar={registrar} onClose={() => setSelected(undefined)} {...props} />}
    </>
  )
}

export function Records({ user, view, schoolYears, preferredYearId, preferredSectionId }: {
  user: User; view: View; schoolYears: RemoteResource<Year[]>; preferredYearId?: number; preferredSectionId?: number
}) {
  const [detailRevision, setDetailRevision] = useState(0)
  const [yearOverride, setYearOverride] = useState<{ external?: number; id: number }>()
  const [sectionId, setSectionId] = useState(preferredSectionId)
  const [headerDialogOpen, setHeaderDialogOpen] = useState(false)
  const registrar = user.role === 'registrar'
  const showMasterlistUpload = view === 'records'
  const paginate = view === 'records' || view === 'promotion' || view === 'grades' || view === 'monitoring'
  const pageLayout = view === 'setup' || view === 'forms' ? view : 'roster'
  const years = schoolYears.data ?? []
  const yearId = years.find(entry => entry.active)?.id
  const selectedYearId = yearOverride && yearOverride.external === yearId ? yearOverride.id : preferredYearId ?? yearId
  const year = years.find((entry) => entry.id === selectedYearId) ?? years.find((entry) => entry.active) ?? years[0]
  const sectionResponse = useRemote<Section[]>(year ? `/sections?year_id=${year.id}` : undefined)
  const sections = sectionResponse.data ?? []
  const section = sections.find((entry) => entry.id === sectionId) ?? sections[0]
  const roster = useRemote<Student[]>(paginate && section ? `/sections/${section.id}/students` : undefined)
  const studentCount = roster.data?.length
  function refreshDetails() { setDetailRevision(value => value + 1) }
  function refreshRoster() { roster.refresh(); refreshDetails() }
  const yearPicker = (showIcon = true, disabled = false, onSelection?: () => void) => year && (
    <Dropdown label={<>{showIcon && <CalendarDays size={16} aria-hidden="true" />}School year</>} value={year.id} animateSelection
      disabled={disabled}
      onChange={value => {
        setYearOverride({ external: yearId, id: Number(value) })
        setSectionId(undefined)
        onSelection?.()
      }}
      options={years.map(entry => ({ value: entry.id, label: entry.name }))} />
  )
  const sectionPickerProps = {
    sections, value: section?.id, loading: sectionResponse.busy, onChange: (value: string) => setSectionId(Number(value)),
  }
  const sectionPicker = <SectionPicker {...sectionPickerProps} searchable />
  const yearLoading = schoolYears.busy && !schoolYears.data
  const sectionLoading = sectionResponse.busy && !sectionResponse.data
  const yearStatus = (yearLoading || schoolYears.error)
    ? <RemoteStatus busy={yearLoading} error={schoolYears.error} onRetry={schoolYears.refresh} /> : null
  const sectionStatus = (sectionLoading || sectionResponse.error)
    ? <RemoteStatus busy={sectionLoading} error={sectionResponse.error} onRetry={sectionResponse.refresh} /> : null
  const setupData = { years, year, sections, section, yearPicker, yearStatus, sectionPicker: <SectionPicker {...sectionPickerProps} />,
    sectionStatus, onSection: setSectionId, refreshYears: schoolYears.refresh, refreshSections: sectionResponse.refresh,
    refreshRoster, refreshDetails }
  function sectionContent(rosterView: RosterView, term = 1) {
    const loading = yearLoading || sectionLoading || (roster.busy && !roster.data)
    const pending = <LoadingStatus>{yearLoading ? 'Loading school years…' : sectionLoading ? 'Loading sections…' : 'Loading learners…'}</LoadingStatus>
    const empty = !schoolYears.busy && !schoolYears.error && !sectionResponse.busy && !sectionResponse.error &&
      <Empty title={year ? 'No sections available' : 'No school years yet'}>
        {registrar ? 'Add a school year and its sections in School Year & Class Setup.' : 'Contact the administrator to check your section assignment.'}
      </Empty>
    return <div className="rr-section-content">
      <div className="rr-section-result" key={`${year?.id ?? ''}:${section?.id ?? ''}`}>
        {!loading && sectionStatus}
        {!loading && year && section
          ? <SectionWorkspace view={rosterView} section={section} year={year} years={years} registrar={registrar}
            refresh={refreshRoster} revision={detailRevision} roster={roster} paginate={paginate} term={term} />
          : <div className="rr-roster-layout">
            <LearnerTablePanel view={rosterView}>{loading ? pending : empty}</LearnerTablePanel>
          </div>}
      </div>
    </div>
  }
  return (
    <div className={`rr-page rr-page--${pageLayout}`}>
      {view !== 'forms' && (view === 'setup' || !yearLoading) && yearStatus}
      {view === 'setup' ? (
        <SchoolSetup registrar={registrar} {...setupData} />
      ) : view === 'forms' ? (
        <FormsWorkflow key={year?.id} year={year} sections={sections} yearPicker={yearPicker} yearStatus={yearStatus}
          sectionStatus={sectionStatus} registrar={registrar} />
      ) : view === 'grades' && year ? (
        <GradeWorkspace key={`${year.id}:${section?.id ?? ''}`} section={section} filters={<>{yearPicker()}{sectionPicker}</>}>
          {term => sectionContent('grades', term)}
        </GradeWorkspace>
      ) : <>
        {(year || showMasterlistUpload) && <section className="panel rr-selectors">
          {year && <>{yearPicker()}{sectionPicker}</>}
          {(showMasterlistUpload || (paginate && year)) && <div className="rr-header-tools">
            {showMasterlistUpload && <button type="button" className="rr-button rr-button--secondary"
              aria-haspopup="dialog" onClick={() => setHeaderDialogOpen(true)}>
              <Upload size={16} aria-hidden="true" /> Upload masterlist
            </button>}
            {paginate && year && <span className="rr-badge rr-student-count" data-pending={studentCount === undefined}
              aria-hidden={studentCount === undefined}>
              <UsersRound size={15} aria-hidden="true" /> {studentCount ?? '—'} {studentCount === 1 ? 'student' : 'students'}
            </span>}
          </div>}
        </section>}
        {showMasterlistUpload && headerDialogOpen && <SetupDialog tile={masterlistTile} registrar={registrar} onClose={() => setHeaderDialogOpen(false)} {...setupData} />}
        {sectionContent(view)}
      </>}
    </div>
  )
}
