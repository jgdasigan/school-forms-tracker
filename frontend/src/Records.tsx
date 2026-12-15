import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  ArrowDownToLine, ArrowRight, ArrowUpRight, BookOpen, CalendarDays, CheckCircle2, ChevronRight,
  CircleAlert, ClipboardList, FileSpreadsheet, Files, GraduationCap, ListChecks,
  LockKeyhole, Plus, Search, Settings2, Upload, UsersRound,
} from 'lucide-react'
import { ApiError, api, download, type User } from './api'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import './records.css'

type View = 'records' | 'setup' | 'promotion' | 'grades' | 'forms'
type Year = { id: number; name: string; active: boolean; start_year: number }
type Section = { id: number; year_id: number; grade_level: number; name: string; adviser_id?: number | null }
type Student = { id: number; lrn: string; full_name: string; status: string; locked: boolean; start_term: number }
type FinalGrade = { subject: string; grade: number }
type Grade = FinalGrade & { term: number }
type Attendance = { term: number; school_days: number; days_present: number }
type MonthlyAttendance = Attendance & { month: number }
type StudentDetail = Student & {
  student?: { sex: string | null; birth_date: string | null }
  grades: Grade[]
  attendance: Attendance[]
  monthly_attendance: MonthlyAttendance[]
  finals: FinalGrade[]
  general_average: number | null
  promotion_eligible: boolean | null
}
type GradeDraft = { subject: string; grade: string; fixed?: boolean }
type Notice = { kind: 'success' | 'error'; message: string; details?: string[] }
type FormType = 'sf9' | 'sf10'

const sectionChoices = (sections: Section[]) => sections.map(({ id, grade_level, name }) => ({ value: id, label: `Grade ${grade_level} – ${name}` }))

const terms = [1, 2, 3]
const monthFormat = new Intl.DateTimeFormat('en-PH', { month: 'long', timeZone: 'UTC' })
const months = Array.from({ length: 12 }, (_, index) => ({
  month: index + 1, name: monthFormat.format(new Date(Date.UTC(2026, index, 1))),
}))
const gradeLevels = [7, 8, 9, 10]
const subjects = [
  'Filipino', 'English', 'Mathematics', 'Science', 'Araling Panlipunan',
  'Values Education', 'MAPEH', 'Technology and Livelihood Education',
]
const formTypes: FormType[] = ['sf9', 'sf10']
const adviserFormTypes: FormType[] = ['sf9']
const statusNames: Record<string, string> = {
  enrolled: 'Enrolled', active: 'Enrolled', pending: 'Pending review', incomplete: 'Incomplete',
  promoted: 'Promoted', retained: 'Retained', completed: 'Completed', graduated: 'Completed',
  transferred: 'Transferred',
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

function failure(error: unknown): Notice {
  if (error instanceof ApiError && error.detail && typeof error.detail === 'object' && 'errors' in error.detail) {
    const report = error.detail as { message?: string; error_count?: number; errors: { row: number; field: string; message: string; sheet?: string }[] }
    if (Array.isArray(report.errors) && report.errors.every((issue) => issue && typeof issue.row === 'number')) {
      const details = report.errors.map(({ row, field, message, sheet }) => `${sheet ? `${sheet} · ` : ''}Row ${row} · ${field.replaceAll('_', ' ')}: ${message}`)
      const unlisted = (report.error_count ?? details.length) - details.length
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

function useRemote<T>(path: string | undefined, revision: number) {
  const [state, setState] = useState<{ path?: string; data?: T; error?: string; busy: boolean }>({ busy: false })
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setState((previous) => ({ path, data: previous.path === path ? previous.data : undefined, busy: true }))
    api<T>(path, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setState({ path, data, busy: false }) },
      (error: unknown) => {
        if (!controller.signal.aborted) setState((previous) => ({ ...previous, error: errorText(error), busy: false }))
      },
    )
    return () => controller.abort()
  }, [path, revision])
  return path && path === state.path ? state : { data: undefined, error: undefined, busy: Boolean(path) }
}

function useAction() {
  const inFlight = useRef(false)
  const [notice, setNotice] = useState<Notice>()
  const [pending, setPending] = useState<string>()
  async function run(label: string, operation: () => Promise<Notice | void>) {
    if (inFlight.current) return
    inFlight.current = true
    setNotice(undefined)
    setPending(label)
    try {
      const result = await operation()
      if (result) setNotice(result)
    } catch (error) {
      setNotice(failure(error))
    } finally {
      inFlight.current = false
      setPending(undefined)
    }
  }
  return { notice, pending, run, clearNotice: () => setNotice(undefined) }
}

function successful(message: string): Notice { return { kind: 'success', message } }

function NoticeBox({ notice }: { notice?: Notice }) {
  if (!notice) return null
  const Icon = notice.kind === 'error' ? CircleAlert : CheckCircle2
  return (
    <div className={`rr-notice rr-notice--${notice.kind}`} role={notice.kind === 'error' ? 'alert' : 'status'}>
      <Icon aria-hidden="true" size={18} />
      <div>
        <strong>{notice.message}</strong>
        {Boolean(notice.details?.length) && <ul>{notice.details?.map((message, index) => <li key={`${index}-${message}`}>{message}</li>)}</ul>}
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
  return busy ? <p className="rr-loading" role="status">Loading…</p> : null
}

function Panel({ title, description, icon, children }: { title: string; description?: string; icon: ReactNode; children: ReactNode }) {
  return (
    <section className="panel rr-panel">
      <div className="rr-panel-heading">
        <span className="rr-panel-icon">{icon}</span>
        <div><h2>{title}</h2>{description && <p>{description}</p>}</div>
      </div>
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

function UploadButton({ label, busy, onFile }: { label: string; busy: boolean; onFile: (file: File) => void }) {
  return (
    <label className={`rr-button rr-upload${busy ? ' rr-button--disabled' : ''}`}>
      <Upload size={16} aria-hidden="true" /> {label}
      <input type="file" accept=".xlsx" disabled={busy} onChange={(event) => {
        const file = event.currentTarget.files?.[0]
        event.currentTarget.value = ''
        if (file) onFile(file)
      }} />
    </label>
  )
}

function StudentStatus({ student }: { student: Student }) {
  const status = student.status?.toLowerCase()
  return (
    <span className="rr-student-status">
      <span className={`rr-badge ${status === 'retained' || status === 'incomplete' ? 'rr-badge--orange' : ''}`}>
        {statusNames[status] ?? student.status ?? 'Enrolled'}
      </span>
      {student.locked && <span className="rr-badge rr-badge--neutral"><LockKeyhole size={12} aria-hidden="true" /> Locked</span>}
    </span>
  )
}

function StudentList({ students, selected, onSelect, promotion }: {
  students: Student[]; selected?: number; onSelect: (id: number) => void; promotion: boolean
}) {
  const [query, setQuery] = useState('')
  const search = query.trim().toLowerCase()
  const filtered = students.filter((student) =>
    student.full_name.toLowerCase().includes(search) || String(student.lrn).includes(search),
  )
  if (!students.length) return <Empty title="No learners in this section">Upload a masterlist in <a className="rr-inline-link" href="#/setup">School Year &amp; Class Setup</a> to add learners.</Empty>
  return (
    <>
      <label className="rr-search">
        <Search size={17} aria-hidden="true" />
        <input type="search" aria-label="Search learners by name or LRN" placeholder="Search by name or LRN" value={query} onChange={(event) => setQuery(event.target.value)} />
      </label>
      {filtered.length ? (
        <div className="rr-table-scroll">
          <table className="rr-table">
            <thead><tr><th scope="col">Learner</th><th scope="col">Status</th><th scope="col">Action</th></tr></thead>
            <tbody>{filtered.map((student) => (
                <tr key={student.id} data-selected={selected === student.id}>
                  <td><strong>{student.full_name}</strong><small>LRN {student.lrn}</small>
                    {student.start_term > 1 && <small className="rr-flag">Enrolled from Term {student.start_term}</small>}
                  </td>
                  <td><StudentStatus student={student} /></td>
                  <td><button className="rr-button rr-button--text" type="button" aria-expanded={selected === student.id} onClick={() => onSelect(student.id)}>
                    {promotion ? 'Review' : 'Open record'}<ChevronRight size={16} aria-hidden="true" />
                  </button></td>
                </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <Empty title="No matching learners">Try another name or LRN.</Empty>}
    </>
  )
}

function MasterlistActions({ section, refresh, action }: { section: Section; refresh: () => void; action: SetupAction }) {
  const path = `/sections/${section.id}`
  const busy = Boolean(action.pending)
  return (
    <div className="rr-setup-actions">
      <button className="rr-button rr-button--secondary" type="button" disabled={busy}
        onClick={() => void action.run('downloading', () => download(`${path}/masterlist-template`, `RAPID-masterlist-${section.id}.xlsx`))}>
        <ArrowDownToLine size={16} aria-hidden="true" /> Blank template
      </button>
      <button className="rr-button rr-button--secondary" type="button" disabled={busy}
        onClick={() => void action.run('downloading', () => download(`${path}/masterlist`, `RAPID-masterlist-${section.id}.xlsx`))}>
        <ArrowDownToLine size={16} aria-hidden="true" /> Download roster
      </button>
      <UploadButton label="Upload Excel" busy={busy} onFile={file => void action.run('importing', async () => {
        const result = await api<{ created: number; unchanged: number; profiles_updated?: number }>(`${path}/masterlist`, { method: 'POST', body: fileBody(file) })
        refresh()
        return successful(`Masterlist imported: ${result.created} added, ${result.unchanged} unchanged.${result.profiles_updated ? ` ${result.profiles_updated} learner profiles updated.` : ''}`)
      })} />
    </div>
  )
}

function GradeImport({ section, term, onTermChange, refresh }: {
  section: Section; term: number; onTermChange: (term: number) => void; refresh: () => void
}) {
  const action = useAction()
  const busy = Boolean(action.pending)
  const path = `/sections/${section.id}`
  return (
    <Panel title="Grades and attendance upload" description="Upload the ECR workbook for the selected term’s grades, or use the RAPID template for grades and SF2 attendance. Re-upload a corrected workbook to apply revisions." icon={<FileSpreadsheet size={20} aria-hidden="true" />}>
      <div className="rr-buttons">
        <Dropdown aria-label="Grading period" value={term} disabled={busy} onChange={value => onTermChange(Number(value))}
          options={terms.map(value => ({ value, label: `Term ${value}` }))} />
        <button className="rr-button rr-button--secondary" type="button" disabled={busy}
          onClick={() => void action.run('downloading', () => download(`${path}/grade-template?term=${term}`, `RAPID-grades-${section.id}-term-${term}.xlsx`))}>
          <ArrowDownToLine size={16} aria-hidden="true" /> Download pre-filled template
        </button>
        <UploadButton label="Upload grades and attendance" busy={busy} onFile={file => void action.run('importing', async () => {
          const result = await api<{ students: number; grades: number; attendance: number; monthly_attendance?: number }>(
            `${path}/grades/import?term=${term}`, { method: 'POST', body: fileBody(file) },
          )
          refresh()
          return successful(`Term ${term} import saved: ${result.students} learners, ${result.grades} grades, ${result.attendance} term and ${result.monthly_attendance ?? 0} monthly attendance entries.`)
        })} />
      </div>
      <NoticeBox notice={action.notice} />
    </Panel>
  )
}

function FormDownloads({ registrar, section, detail }: { registrar: boolean } & ({ section: Section; detail?: never } | { detail: StudentDetail; section?: never })) {
  const action = useAction()
  return <>
    <div className="rr-buttons">
      {(registrar ? formTypes : adviserFormTypes).map(form => {
        const label = `${form.toUpperCase()}–JHS PDF`
        const target = section ? `sections/${section.id}` : form === 'sf9' ? detail.id : encodeURIComponent(detail.lrn)
        const filename = `RAPID-${form.toUpperCase()}${section ? `-section-${section.id}` : ''}.pdf`
        return <button className="rr-button rr-button--secondary" type="button" key={form}
          disabled={Boolean(action.pending)} aria-busy={action.pending === form}
          onClick={() => void action.run(form, () => download(`/forms/${form}/${target}`, filename))}>
          <ArrowDownToLine size={16} aria-hidden="true" /> {label}
        </button>
      })}
    </div>
    <NoticeBox notice={action.notice} />
  </>
}

function termData(detail: StudentDetail, term: number) {
  const grades = detail.grades.filter((grade) => grade.term === term)
  const attendance = detail.attendance.find((entry) => entry.term === term)
  const monthly = detail.monthly_attendance.filter((entry) => entry.term === term)
  return { grades, attendance, monthly }
}

function gradeDrafts(grades: FinalGrade[], names: string[] = subjects, fixed = false): GradeDraft[] {
  const existing = new Map(grades.map(({ subject, grade }) => [subject, grade]))
  return [...new Set([...names, ...existing.keys()])].map((subject) => ({
    subject, grade: existing.has(subject) ? String(existing.get(subject)) : '', fixed,
  }))
}

function readGrades(drafts: GradeDraft[]) {
  const filled = drafts.filter(({ grade }) => grade.trim() !== '')
  if (filled.some(({ subject }) => !subject.trim())) throw new Error('Enter a subject for each grade.')
  const grades = filled.map(({ subject, grade }) => ({ subject: subject.trim(), grade: Number(grade) }))
  if (grades.some(({ grade }) => !Number.isFinite(grade) || grade < 0 || grade > 100)) throw new Error('Grades must be between 0 and 100.')
  if (new Set(grades.map(({ subject }) => subject.toLowerCase())).size !== grades.length) throw new Error('Enter each subject only once.')
  return grades
}

function GradeFields({ rows, onChange, disabled }: { rows: GradeDraft[]; onChange: (rows: GradeDraft[]) => void; disabled: boolean }) {
  return (
    <div className="rr-grades">
      <div className="rr-grade-labels" aria-hidden="true"><span>Subject</span><span>Grade</span></div>
      {rows.map((row, index) => (
        <div className="rr-grade-row" key={index}>
          <input aria-label={`Subject ${index + 1}`} type="text" placeholder="Subject name" value={row.subject} readOnly={row.fixed} disabled={disabled} maxLength={100}
            onChange={(event) => onChange(rows.map((item, position) => position === index ? { ...item, subject: event.target.value } : item))} />
          <input aria-label={`Grade for ${row.subject || `subject ${index + 1}`}`} type="number" min="0" max="100" step=".01" inputMode="decimal" placeholder="—" value={row.grade} disabled={disabled}
            onChange={(event) => onChange(rows.map((item, position) => position === index ? { ...item, grade: event.target.value } : item))} />
        </div>
      ))}
      {!disabled && <button className="rr-button rr-button--text" type="button" onClick={() => onChange([...rows, { subject: '', grade: '' }])}><Plus size={16} aria-hidden="true" /> Add subject</button>}
    </div>
  )
}

function TermEditor({ detail, term, refresh, action }: { detail: StudentDetail; term: number; refresh: () => void; action: ReturnType<typeof useAction> }) {
  const current = termData(detail, term)
  const [grades, setGrades] = useState(() => gradeDrafts(current.grades, [...subjects, ...detail.grades.map(({ subject }) => subject)], true))
  const [schoolDays, setSchoolDays] = useState(current.attendance?.school_days == null ? '' : String(current.attendance.school_days))
  const [daysPresent, setDaysPresent] = useState(current.attendance?.days_present == null ? '' : String(current.attendance.days_present))
  const [monthly, setMonthly] = useState<Partial<Record<number, { school_days: string; days_present: string }>>>(() =>
    Object.fromEntries(current.monthly.map((entry) => [entry.month, {
      school_days: String(entry.school_days), days_present: String(entry.days_present),
    }])))
  const availableMonths = months.filter(({ month }) => !detail.monthly_attendance.some((entry) => entry.term !== term && entry.month === month))
  const disabled = detail.locked || Boolean(action.pending)
  function editMonth(month: number, field: 'school_days' | 'days_present', value: string) {
    setMonthly((previous) => ({
      ...previous,
      [month]: { ...(previous[month] ?? { school_days: '', days_present: '' }), [field]: value },
    }))
  }
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('saving', async () => {
      if ((schoolDays === '') !== (daysPresent === '')) throw new Error('Provide school days and days present together.')
      if (Number(daysPresent) > Number(schoolDays)) throw new Error('Days present cannot exceed the number of school days.')
      const entered = readGrades(grades)
      const previousGrades = new Map(current.grades.map(({ subject, grade }) => [subject, grade]))
      const enteredSubjects = new Set(entered.map(({ subject }) => subject))
      const edits = [
        ...entered.filter(({ subject, grade }) => previousGrades.get(subject) !== grade),
        ...current.grades.filter(({ subject }) => !enteredSubjects.has(subject)).map(({ subject }) => ({ subject, grade: null })),
      ]
      const attendance = schoolDays === '' ? null : { school_days: Number(schoolDays), days_present: Number(daysPresent) }
      const attendanceChanged = attendance?.school_days !== current.attendance?.school_days || attendance?.days_present !== current.attendance?.days_present
      const monthlyAttendance = availableMonths.flatMap(({ month, name }) => {
        const draft = monthly[month]
        if (!draft || (!draft.school_days && !draft.days_present)) return []
        if (!draft.school_days || !draft.days_present || Number(draft.days_present) > Number(draft.school_days)) {
          throw new Error(`${name}: enter both attendance totals. Days present cannot exceed school days.`)
        }
        return [{ month, school_days: Number(draft.school_days), days_present: Number(draft.days_present) }]
      })
      const previousMonthly = current.monthly.map(({ month, school_days, days_present }) => ({ month, school_days, days_present }))
      const monthlyChanged = JSON.stringify(monthlyAttendance) !== JSON.stringify(previousMonthly)
      if (!edits.length && !attendanceChanged && !monthlyChanged) {
        return successful(`No changes to save for Term ${term}.`)
      }
      await api(`/enrollments/${detail.id}/terms/${term}`, jsonBody('PUT', {
        grades: edits, ...(attendanceChanged ? { attendance } : {}), ...(monthlyChanged ? { monthly_attendance: monthlyAttendance } : {}),
      }))
      refresh()
      return successful(`Term ${term} grades and attendance saved.`)
    })
  }
  return (
    <form className="rr-form" onSubmit={save}>
      <GradeFields rows={grades} onChange={setGrades} disabled={disabled} />
      <div className="rr-field-row">
        <label>School days<input type="number" min="0" max="366" step="1" value={schoolDays} disabled={disabled} onChange={(event) => setSchoolDays(event.target.value)} /></label>
        <label>Days present<input type="number" min="0" max="366" step="1" value={daysPresent} disabled={disabled} onChange={(event) => setDaysPresent(event.target.value)} /></label>
      </div>
      {schoolDays !== '' && daysPresent !== '' && Number(schoolDays) >= Number(daysPresent) && <p className="rr-help">Days absent: {Number(schoolDays) - Number(daysPresent)}</p>}
      <details className="rr-disclosure">
        <summary>Monthly SF2 attendance ({current.monthly.length})</summary>
        <p className="rr-help">Enter monthly data for the SF9 attendance columns. Leave out months in other terms.</p>
        {availableMonths.map(({ month, name }) => (
          <div className="rr-field-row" key={month}>
            <label>{name} school days<input type="number" min="0" max="31" step="1" value={monthly[month]?.school_days ?? ''} disabled={disabled}
              onChange={(event) => editMonth(month, 'school_days', event.target.value)} /></label>
            <label>{name} days present<input type="number" min="0" max="31" step="1" value={monthly[month]?.days_present ?? ''} disabled={disabled}
              onChange={(event) => editMonth(month, 'days_present', event.target.value)} /></label>
          </div>
        ))}
      </details>
      {!detail.locked && <div><button className="rr-button" type="submit" disabled={Boolean(action.pending)} aria-busy={action.pending === 'saving'}>{action.pending ? 'Saving…' : `Save term ${term}`}</button></div>}
    </form>
  )
}

function LearnerGradeEditor({ detail, term, refresh }: { detail: StudentDetail; term: number; refresh: () => void }) {
  const editorAction = useAction()
  const current = termData(detail, term)
  const recordedSubjects = new Set(current.grades.map(({ subject }) => subject))
  const missing = subjects.filter((subject) => !recordedSubjects.has(subject))
  const failing = current.grades.filter(({ grade }) => grade < 75)
  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn} · Term ${term}`} icon={<BookOpen size={20} aria-hidden="true" />}>
      <StudentStatus student={detail} />
      {detail.locked && <p className="rr-help">This record is locked. Term grades and attendance are read-only.</p>}
      {term < detail.start_term ? <p className="rr-help">This learner joined in Term {detail.start_term}; select that term or a later one to review grades.</p> : <>
        {missing.length > 0 && <p className="rr-flag">Missing term grades: {missing.join(', ')}.</p>}
        {failing.length > 0 && <p className="rr-flag">Below 75: {failing.map(({ subject, grade }) => `${subject} (${displayGrade.format(grade)})`).join(', ')}.</p>}
        <TermEditor key={JSON.stringify([term, current, detail.grades.map(({ subject }) => subject)])} detail={detail} term={term} refresh={refresh} action={editorAction} />
      </>}
      <NoticeBox notice={editorAction.notice} />
    </Panel>
  )
}

function MasterlistProfile({ detail, registrar }: { detail: StudentDetail; registrar: boolean }) {
  const finals = new Map(detail.finals.map(({ subject, grade }) => [subject, grade]))
  const rows = new Map(gradeReview(detail).map(({ subject, recorded }) => [subject, recorded]))
  for (const subject of finals.keys()) if (!rows.has(subject)) rows.set(subject, new Map())
  const gradeLabel = (grade?: number) => grade == null ? '—' : displayGrade.format(grade)

  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn}`} icon={<BookOpen size={20} aria-hidden="true" />}>
      <StudentStatus student={detail} />
      {(detail.student?.birth_date || detail.student?.sex) && <dl className="rr-term-summary">
        {detail.student.birth_date && <div><dt>Birth date</dt><dd>{detail.student.birth_date}</dd></div>}
        {detail.student.sex && <div><dt>Sex</dt><dd>{detail.student.sex}</dd></div>}
      </dl>}
      {rows.size ? <>
        <div className="rr-table-scroll"><table className="rr-table">
          <thead><tr><th scope="col">Subject</th>{terms.map(term => <th key={term} scope="col">Term {term}</th>)}<th scope="col">Final</th></tr></thead>
          <tbody>{[...rows].map(([subject, recorded]) => <tr key={subject}>
            <th scope="row">{subject}</th>{terms.map(term => <td key={term}>{gradeLabel(recorded.get(term))}</td>)}<td>{gradeLabel(finals.get(subject))}</td>
          </tr>)}</tbody>
        </table></div>
        {detail.general_average != null && <p className="rr-help">General average: <strong>{gradeLabel(detail.general_average)}</strong></p>}
      </> : <p className="rr-help">No grades are recorded for this school year.</p>}
      <FormDownloads registrar={registrar} detail={detail} />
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

function PromotionReview({ detail, section, year, years, refresh }: {
  detail: StudentDetail; section: Section; year: Year; years: Year[]; refresh: () => void
}) {
  const action = useAction()
  const [explicit, setExplicit] = useState(detail.start_term > 1)
  const [finalGrades, setFinalGrades] = useState(() => gradeDrafts(detail.finals, [...subjects, ...detail.grades.map(({ subject }) => subject)]))
  const [confirmedAverage, setConfirmedAverage] = useState('')
  const [confirmedPlacement, setConfirmedPlacement] = useState('')
  const [targetSection, setTargetSection] = useState('')
  const [destinationRevision, setDestinationRevision] = useState(0)
  const review = gradeReview(detail)
  const hasIncomplete = !review.length || review.some(({ estimated }) => estimated === null)
  const requiresConfirmed = detail.start_term > 1 || hasIncomplete
  const canPlace = detail.locked && detail.status === 'active' && detail.promotion_eligible !== null
  const completion = canPlace && detail.promotion_eligible && section.grade_level === 10
  const targetGrade = section.grade_level + Number(detail.promotion_eligible === true)
  const nextYear = years.find((entry) => entry.start_year === year.start_year + 1)
  const destination = useRemote<Section[]>(canPlace && !completion && nextYear ? `/sections?year_id=${nextYear.id}` : undefined, destinationRevision)
  const sectionOptions = (destination.data ?? []).filter((entry) => entry.grade_level === targetGrade)
  const selectedTarget = sectionOptions.some((entry) => String(entry.id) === targetSection) ? targetSection : ''
  function lockRecord(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('locking', async () => {
      const grades = explicit ? readGrades(finalGrades) : []
      if (explicit && !grades.length) throw new Error('Enter at least one final grade before locking.')
      await api(`/enrollments/${detail.id}/lock`, jsonBody('POST', {
        ...(explicit ? { finals: grades } : {}),
        ...(confirmedAverage !== '' ? { general_average: Number(confirmedAverage) } : {}),
        ...(confirmedPlacement ? { promotion_eligible: confirmedPlacement === 'eligible' } : {}),
      }))
      refresh()
      return successful('Final grades locked.')
    })
  }
  function advance(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('transferring', async () => {
      if (!completion && !selectedTarget) throw new Error('Select a destination section.')
      await api(`/enrollments/${detail.id}/promote`, jsonBody('POST', completion ? {} : { section_id: Number(selectedTarget) }))
      setTargetSection('')
      refresh()
      return successful(completion ? 'Grade 10 completion recorded.' : 'Learner transferred to the selected section.')
    })
  }
  return (
    <Panel title={detail.full_name} description={`LRN ${detail.lrn} · Grade ${section.grade_level} – ${section.name}`} icon={<ListChecks size={20} aria-hidden="true" />}>
      <div className="rr-editor-top"><StudentStatus student={detail} /></div>
      <div className="rr-term-summary">
        {terms.map((term) => {
          const current = termData(detail, term)
          return <div key={term}>
            <strong>Term {term}</strong>
            {term < detail.start_term ? <small>Not enrolled</small> : <>
              <small>{current.grades.length ? `${current.grades.length} subject grades` : 'No grades entered'}</small>
              <small>{current.attendance ? `${current.attendance.days_present}/${current.attendance.school_days} days present`
                : current.monthly.length ? `${current.monthly.length} months of attendance recorded` : 'No attendance entered'}</small>
            </>}
          </div>
        })}
      </div>
      {!detail.locked && review.length > 0 && <div className="rr-table-scroll">
        <table className="rr-table rr-review-table">
          <thead><tr><th scope="col">Subject</th>{terms.map((term) => <th scope="col" key={term}>T{term}</th>)}<th scope="col">Provisional final</th></tr></thead>
          <tbody>{review.map(({ subject, recorded, estimated }) => <tr key={subject}>
            <th scope="row">{subject}</th>
            {terms.map((term) => {
              const grade = recorded.get(term)
              return <td key={term}>{grade == null ? '—' : grade < 75 ? <span className="rr-flag">{displayGrade.format(grade)}</span> : displayGrade.format(grade)}</td>
            })}
            <td>{estimated === null ? <span className="rr-flag">Incomplete</span> : estimated < 75
              ? <span className="rr-flag">{displayGrade.format(estimated)} · Below 75</span> : displayGrade.format(estimated)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      {detail.finals.length > 0 && <div className="rr-finals"><h3>Final grades</h3><dl>
        {detail.finals.map(({ subject, grade }) => <div key={subject}><dt>{subject}</dt><dd>{displayGrade.format(grade)}</dd></div>)}
        {detail.general_average !== null && <div><dt>General average</dt><dd>{displayGrade.format(detail.general_average)}</dd></div>}
        {detail.promotion_eligible !== null && <div><dt>Placement decision</dt><dd>{detail.promotion_eligible ? 'Eligible to advance' : 'Retain at current grade'}</dd></div>}
      </dl></div>}
      <NoticeBox notice={action.notice} />
      {!detail.locked && (
        <form className="rr-form" onSubmit={lockRecord}>
          <p className="rr-help">Review all term entries before locking. Locking makes grades and attendance read-only.</p>
          {requiresConfirmed
            ? <p className="rr-flag rr-help">Confirmed final grades are required because this record does not have three grades per subject.</p>
            : <p className="rr-help">Without confirmed finals, RAPID averages the three terms. By default, every subject final must be at least 75 to advance.</p>}
          <label className="rr-checkbox"><input type="checkbox" checked={explicit} onChange={(event) => setExplicit(event.target.checked)} /> Enter final grades manually</label>
          {explicit && <GradeFields rows={finalGrades} onChange={setFinalGrades} disabled={Boolean(action.pending)} />}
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
          <div><button className="rr-button" type="submit" disabled={Boolean(action.pending) || (requiresConfirmed && !explicit)} aria-busy={action.pending === 'locking'}><LockKeyhole size={16} aria-hidden="true" /> {action.pending ? 'Locking…' : 'Lock final grades'}</button></div>
        </form>
      )}
      {canPlace && (
        <form className="rr-form" onSubmit={advance}>
          {completion ? <p className="rr-help">This learner is eligible to complete junior high school. No destination section is needed.</p>
            : !nextYear ? <p className="rr-help">Create the following school year and its Grade {targetGrade} sections in School Year &amp; Class Setup.</p>
              : <>
                <Dropdown label={`Destination section · ${nextYear.name}`} value={selectedTarget} required
                  disabled={Boolean(action.pending) || destination.busy || !sectionOptions.length} onChange={setTargetSection}
                  placeholder={`Select a Grade ${targetGrade} section`} options={sectionChoices(sectionOptions)} />
                <RemoteStatus busy={destination.busy} error={destination.error} onRetry={() => setDestinationRevision((value) => value + 1)} />
                {!destination.busy && !destination.error && !sectionOptions.length && <p className="rr-help">No Grade {targetGrade} sections have been set up for {nextYear.name}.</p>}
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

const displayGrade = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })

function SectionWorkspace({ view, section, year, years, registrar, refresh, revision }: {
  view: Exclude<View, 'setup'>; section: Section; year: Year; years: Year[]; registrar: boolean; refresh: () => void; revision: number
}) {
  const [selected, setSelected] = useState<number>()
  const [term, setTerm] = useState(1)
  const detailPanel = useRef<HTMLDivElement>(null)
  const roster = useRemote<Student[]>(`/sections/${section.id}/students`, revision)
  const detail = useRemote<StudentDetail>(selected == null ? undefined : `/enrollments/${selected}`, revision)
  const promotion = view === 'promotion'
  useEffect(() => {
    if (selected == null) return
    detailPanel.current?.focus({ preventScroll: true })
    detailPanel.current?.scrollIntoView({ block: 'nearest' })
  }, [selected])
  return (
    <>
      {view === 'grades' && <GradeImport section={section} term={term} onTermChange={setTerm} refresh={refresh} />}
      {view === 'forms' && <Panel title="Batch PDFs" description="Generate print-ready forms for the selected section." icon={<Files size={20} aria-hidden="true" />}>
        <FormDownloads registrar={registrar} section={section} />
        {registrar && <p className="rr-help">The SF10 batch requires locked history for every learner.</p>}
      </Panel>}
      <div className={`rr-roster-layout${selected != null ? ' rr-roster-layout--selected' : ''}`}>
        <Panel title={promotion ? 'Learners to review' : view === 'forms' ? 'Individual PDFs' : 'Section learners'} description={`${year.name} · Grade ${section.grade_level} – ${section.name}${roster.data ? ` · ${roster.data.length} learners` : ''}`} icon={<UsersRound size={20} aria-hidden="true" />}>
          <RemoteStatus busy={roster.busy && !roster.data} error={roster.error} onRetry={refresh} />
          {roster.data && <StudentList students={roster.data} selected={selected} promotion={promotion} onSelect={(id) => setSelected(id === selected ? undefined : id)} />}
        </Panel>
        {selected != null && (
          <div className="rr-detail" ref={detailPanel} tabIndex={-1} role="region" aria-label="Selected learner record">
            <RemoteStatus busy={detail.busy && !detail.data} error={detail.error} onRetry={refresh} />
            {detail.data && <>
              {view === 'promotion' && <PromotionReview key={selected} detail={detail.data} section={section} year={year} years={years} refresh={refresh} />}
              {view === 'grades' && <LearnerGradeEditor key={`${selected}-${term}`} detail={detail.data} term={term} refresh={refresh} />}
              {view === 'records' && <MasterlistProfile key={selected} detail={detail.data} registrar={registrar} />}
              {view === 'forms' && <Panel title={detail.data.full_name} description={`LRN ${detail.data.lrn}`} icon={<Files size={20} aria-hidden="true" />}>
                <FormDownloads key={selected} registrar={registrar} detail={detail.data} />
              </Panel>}
            </>}
          </div>
        )}
      </div>
    </>
  )
}

type SetupAction = ReturnType<typeof useAction>

function SetupSection({ title, children }: { title: string; children: ReactNode }) {
  return <section className="rr-setup-section"><h3>{title}</h3>{children}</section>
}

function SetupEmpty({ children }: { children: ReactNode }) {
  return <div className="rr-setup-empty"><p className="rr-help">{children}</p></div>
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
        <label>School year<input name="school_year" required placeholder="2026-2027" /></label>
        <label className="rr-checkbox rr-year-active"><input name="active" type="checkbox" /> Set as active year</label>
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

function SectionSetup({ formId, year, sections, sectionStatus, revision, refresh, action }: {
  formId: string; year: Year; sections: Section[]; sectionStatus: ReactNode; revision: number; refresh: () => void; action: SetupAction
}) {
  const staff = useRemote<User[]>('/staff', revision)
  const advisers = (staff.data ?? []).filter((member) => member.role === 'adviser')
  const [name, setName] = useState('')
  const [grade, setGrade] = useState(7)
  const [adviser, setAdviser] = useState('')
  function createSection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run('creating section', async () => {
      if (!name.trim()) throw new Error('Enter a section name.')
      await api('/sections', jsonBody('POST', { year_id: year.id, grade_level: grade, name: name.trim(), adviser_id: adviser ? Number(adviser) : null }))
      setName('')
      setAdviser('')
      refresh()
      return successful('Section created.')
    })
  }
  return (
    <>
      <RemoteStatus busy={staff.busy && !staff.data} error={staff.error} onRetry={refresh} />
      <SetupSection title="Add a section">
        <form id={formId} className="rr-form" onSubmit={createSection}>
          <div className="rr-field-row">
            <Dropdown label="Grade level" value={grade} onChange={value => setGrade(Number(value))}
              options={gradeLevels.map(value => ({ value, label: `Grade ${value}` }))} />
            <label>Section name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} placeholder="e.g. Sampaguita" /></label>
          </div>
          <Dropdown label="Adviser" value={adviser} onChange={setAdviser}
            options={[{ value: '', label: 'No adviser assigned' }, ...advisers.map(member => ({ value: member.id, label: member.name }))]} />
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
                const adviserId = value ? Number(value) : null
                void action.run('assigning', async () => {
                  await api(`/sections/${section.id}/adviser`, jsonBody('PUT', { adviser_id: adviserId }))
                  refresh()
                  return successful(`Adviser assignment updated for ${section.name}.`)
                })
              }}
              options={[{ value: '', label: 'Unassigned' }, ...advisers.map(member => ({ value: member.id, label: member.name }))]} />
          </li>
        ))}</ul> : <SetupEmpty>No sections have been added for this school year.</SetupEmpty>}
      </SetupList>}
    </>
  )
}

function StaffCreation({ formId, refresh, action }: { formId: string; refresh: () => void; action: SetupAction }) {
  function createStaff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    void action.run('creating staff', async () => {
      const member = await api<User>('/staff', jsonBody('POST', {
        name: String(fields.get('name')).trim(),
        email: String(fields.get('email')).trim(),
        password: fields.get('password'),
        role: fields.get('role'),
      }))
      form.reset()
      refresh()
      return successful(`${member.name} can now sign in as ${member.role === 'adviser' ? 'an adviser' : 'a registrar'}.`)
    })
  }
  return (
    <form id={formId} className="rr-form" onSubmit={createStaff}>
      <div className="rr-field-row">
        <label>Full name<input name="name" required maxLength={120} /></label>
        <label>School email<input name="email" type="email" required autoComplete="off" /></label>
        <Dropdown label="Role" name="role" defaultValue="adviser" disabled={Boolean(action.pending)}
          options={[{ value: 'adviser', label: 'Adviser' }, { value: 'registrar', label: 'Registrar' }]} />
        <div className="rr-setup-field">
          <label>Password<input name="password" type="password" required minLength={12} maxLength={128} autoComplete="new-password" aria-describedby={`${formId}-password`} /></label>
          <small id={`${formId}-password`} className="rr-help">At least 12 characters.</small>
        </div>
      </div>
    </form>
  )
}

function HistoryImportActions({ refresh, action }: { refresh: () => void; action: SetupAction }) {
  return (
    <>
      <button className="rr-button rr-button--secondary" type="button" disabled={Boolean(action.pending)} onClick={() => void action.run('downloading', () => download('/history/template', 'RAPID-prior-final-grades.xlsx'))}><ArrowDownToLine size={16} aria-hidden="true" /> Download template</button>
      <UploadButton label="Upload Excel workbook" busy={Boolean(action.pending)} onFile={(file) => void action.run('importing', async () => {
        const result = await api<{ created: number }>('/history/import', { method: 'POST', body: fileBody(file) })
        refresh()
        return successful(`Prior final grades imported: ${result.created} learner records created.`)
      })} />
    </>
  )
}

function HistorySetup({ formId, year, sections, refresh, action }: {
  formId: string; year?: Year; sections: Section[]; refresh: () => void; action: SetupAction
}) {
  const [lrn, setLrn] = useState('')
  const [name, setName] = useState('')
  const [sectionId, setSectionId] = useState('')
  const [status, setStatus] = useState('active')
  const [rows, setRows] = useState(() => gradeDrafts([]))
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
      refresh()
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
              <label>Learner name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} /></label>
              <label>Learner reference number<input required inputMode="numeric" pattern="[0-9]{12}" maxLength={12} value={lrn} onChange={(event) => setLrn(event.target.value)} /></label>
              <Dropdown label="Historical section" required value={section?.id ?? ''}
                placeholder="Select a section" options={sectionChoices(sections)}
                onChange={value => { setSectionId(value); setStatus('active') }} />
              <Dropdown label="Historical placement" value={status} onChange={setStatus} options={[
                { value: 'active', label: 'Not recorded' }, { value: 'promoted', label: 'Promoted' },
                { value: 'retained', label: 'Retained' },
                ...(section?.grade_level === 10 ? [{ value: 'completed', label: 'Completed Grade 10' }] : []),
              ]} />
            </div>
          </SetupSection>
          <SetupSection title="Final grades">
            <GradeFields rows={rows} onChange={setRows} disabled={Boolean(action.pending)} />
          </SetupSection>
        </form>
      )}
    </>
  )
}

type TemplateStatus = { configured: boolean; page_count: number | null }

function TemplateSetup({ formId, revision, refresh, action }: {
  formId: string; revision: number; refresh: () => void; action: SetupAction
}) {
  const templates = useRemote<Record<FormType, TemplateStatus>>('/forms/templates', revision)
  const [kind, setKind] = useState<FormType>('sf9')
  const [template, setTemplate] = useState<File>()
  const [mapping, setMapping] = useState('')
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    void action.run('uploading', async () => {
      if (!template) throw new Error('Choose an official form template.')
      let parsed: unknown
      try { parsed = JSON.parse(mapping) } catch { throw new Error('Enter a valid JSON field mapping.') }
      if (!parsed || typeof parsed !== 'object' || !('fields' in parsed) || !Array.isArray(parsed.fields) || !parsed.fields.length) {
        throw new Error('The mapping must be a JSON object with at least one field in its fields array.')
      }
      const body = new FormData()
      body.append('template', template)
      body.append('mapping', mapping)
      await api(`/forms/templates/${kind}`, { method: 'POST', body })
      form.reset()
      setTemplate(undefined)
      setMapping('')
      refresh()
      return successful(`Official ${kind.toUpperCase()} template saved.`)
    })
  }
  return (
    <>
      <RemoteStatus busy={templates.busy && !templates.data} error={templates.error} onRetry={refresh} />
      {templates.data && <SetupSection title="Current templates">
        <ul className="rr-template-status">{formTypes.map((form) => {
          const status = templates.data?.[form]
          return <li key={form}><strong>{form.toUpperCase()}</strong><span className={`rr-badge${status?.configured ? '' : ' rr-badge--neutral'}`}>{status?.configured ? `Configured · ${status.page_count} ${status.page_count === 1 ? 'page' : 'pages'}` : 'Not configured'}</span></li>
        })}</ul>
      </SetupSection>}
      <SetupSection title="Template details">
        <form id={formId} className="rr-form" onSubmit={save}>
          <div className="rr-field-row">
            <Dropdown label="Form" value={kind} onChange={value => setKind(value as FormType)}
              options={formTypes.map(value => ({ value, label: value.toUpperCase() }))} />
            <label>Official blank PDF<input type="file" accept=".pdf,application/pdf" required onChange={(event) => setTemplate(event.target.files?.[0])} /></label>
          </div>
          <label>Field mapping (JSON)<textarea required rows={4} value={mapping} onChange={(event) => setMapping(event.target.value)}
            placeholder={'{"fields":[{"path":"student.full_name","page":1,"x":72,"y":680}]}'}
            aria-describedby="rr-template-help" /></label>
          <p id="rr-template-help" className="rr-help">Enter the PDF page and coordinates for each field.</p>
          <details className="rr-disclosure">
            <summary>Mapping format and examples</summary>
            <p className="rr-help">Pages start at 1. Measure x and y in PDF points from the lower-left of the visible, upright page. The y value is the text baseline; larger values place text higher. Available paths include <code>student.full_name</code>, <code>student.lrn</code>, <code>subjects_by_key.english.final_grade</code>, and for SF10, <code>history_by_grade_level.7.school_year</code>.</p>
          </details>
        </form>
      </SetupSection>
    </>
  )
}

const setupTiles = [
  { id: 'years', title: 'School years', description: 'Create school years and choose the active year.', icon: CalendarDays, tone: 'lavender', registrar: true },
  { id: 'sections', title: 'Sections and advisers', description: 'Set up Grade 7–10 sections, assign advisers, and create staff accounts.', icon: UsersRound, tone: 'peach', registrar: true },
  { id: 'masterlist', title: 'Class masterlist', description: 'Upload an Excel roster to create or update learner profiles by LRN.', icon: FileSpreadsheet, tone: 'lavender', registrar: false },
  { id: 'history', title: 'Prior final grades', description: 'Import or enter previous years’ final grades for permanent SF10 records.', icon: BookOpen, tone: 'mint', registrar: true },
] as const

const templateTile = { id: 'templates', title: 'Official form templates' } as const
type SetupTile = typeof setupTiles[number] | typeof templateTile
const setupDialogCopy = {
  years: [
    { title: 'Add a school year', description: 'Create a school year or set a saved year as active.', submit: 'Create school year', pending: 'creating', busyLabel: 'Creating…', icon: Plus },
  ],
  sections: [
    { label: 'Class sections', title: 'Manage class sections', description: 'Add Grade 7–10 sections and assign their advisers.', submit: 'Create section', pending: 'creating section', busyLabel: 'Creating…', icon: Plus },
    { label: 'Staff accounts', title: 'Add a staff account', description: 'Create a sign-in for an adviser or registrar.', submit: 'Create staff account', pending: 'creating staff', busyLabel: 'Creating…', icon: Plus },
  ],
  history: [
    { label: 'Import Excel', title: 'Import prior final grades', description: 'Add historical grades to SF10 records from an Excel workbook.' },
    { label: 'Enter manually', title: 'Enter prior final grades', description: 'Add a learner’s final grades for a previous school year.', submit: 'Save prior grades', pending: 'saving', busyLabel: 'Saving…', icon: CheckCircle2 },
  ],
  masterlist: [
    { title: 'Upload a class masterlist', description: 'Select a class and upload its Excel masterlist. RAPID matches learner profiles by their 12-digit LRN.' },
  ],
  templates: [
    { title: 'Upload an official form template', description: 'Choose SF9 or SF10 and provide the blank PDF with its field mapping.', submit: 'Save official template', pending: 'uploading', busyLabel: 'Uploading…', icon: Upload },
  ],
} as const

type SetupData = {
  years: Year[]
  year?: Year
  sections: Section[]
  section?: Section
  yearPicker: ReactNode
  yearStatus: ReactNode
  sectionPicker: ReactNode
  sectionStatus: ReactNode
  revision: number
  refresh: () => void
}

function SetupDialog({ tile, onClose, years, year, sections, section, yearPicker, yearStatus, sectionPicker, sectionStatus, revision, refresh }: SetupData & {
  tile: SetupTile
  onClose: () => void
}) {
  const action = useAction()
  const [alternate, setAlternate] = useState(false)
  const formId = useId()
  const alternateFormId = `${formId}-alternate`
  const busy = Boolean(action.pending)
  const screens = setupDialogCopy[tile.id]
  const heading = (alternate && screens[1]) || screens[0]
  const importing = tile.id === 'history' && !alternate
  const hasForm = 'submit' in heading && (tile.id !== 'sections' || alternate || !!year) &&
    (tile.id !== 'history' || sections.length > 0)
  const SubmitIcon = 'icon' in heading ? heading.icon : null
  const yearControls = yearPicker && <fieldset className="rr-setup-context" disabled={busy}>{yearPicker}</fieldset>
  const selectionStatus = year ? sectionStatus : yearStatus
  return (
    <Modal title={heading.title} description={heading.description}
      onClose={onClose} busy={busy} wide
      footer={dismiss => <>
        {(busy || action.notice) && <div className="rr-setup-feedback">
          {busy ? <p className="rr-loading" role="status">Working…</p> : <NoticeBox notice={action.notice} />}
        </div>}
        <div className="rr-setup-actions">
          {importing && <HistoryImportActions refresh={refresh} action={action} />}
          <button type="button" className="button secondary" onClick={dismiss} disabled={busy}>Done</button>
          {tile.id === 'masterlist' && section && <MasterlistActions section={section} refresh={refresh} action={action} />}
          {hasForm && <button className="rr-button" type="submit" form={alternate ? alternateFormId : formId}
            disabled={busy} aria-busy={action.pending === heading.pending}>
            {SubmitIcon && <SubmitIcon size={16} aria-hidden="true" />} {action.pending === heading.pending ? heading.busyLabel : heading.submit}
          </button>}
        </div>
      </>}>
      <div className="rr-setup-modal-body">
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
        {tile.id === 'years' && <YearSetup formId={formId} years={years} yearStatus={yearStatus} refresh={refresh} action={action} />}
        {tile.id === 'sections' && <>
          <div className="rr-setup-mode" hidden={alternate}>
            {yearControls}
            {year
              ? <SectionSetup key={year.id} formId={formId} year={year} sections={sections} sectionStatus={sectionStatus} revision={revision} refresh={refresh} action={action} />
              : yearStatus || <SetupEmpty>Create a school year to start adding sections.</SetupEmpty>}
          </div>
          <div className="rr-setup-mode" hidden={!alternate}>
            <StaffCreation formId={alternateFormId} refresh={refresh} action={action} />
          </div>
        </>}
        {tile.id === 'masterlist' && <>
          {year && <fieldset className="rr-setup-context rr-setup-context--class" disabled={busy}>
            {yearPicker}{sectionPicker}
          </fieldset>}
          {selectionStatus}
          {!section && !selectionStatus && <SetupEmpty>{year
            ? 'No sections are available for this school year.'
            : 'A school year and section are required to upload a masterlist.'}</SetupEmpty>}
          {section && <p className="rr-help">Upload the ECR workbook with its INPUT DATA sheet or use the blank RAPID template. Re-uploading updates profiles by LRN without adding duplicate learners.</p>}
        </>}
        {tile.id === 'history' && <>
          <div className="rr-setup-mode" hidden={alternate}>
            <ol className="rr-import-steps">
              <li><strong>Download the Excel template</strong><p>Use the workbook provided below so the column headers match.</p></li>
              <li><strong>Enter prior final grades</strong><p>Use the section IDs listed under Sections and advisers.</p></li>
              <li><strong>Upload the completed workbook</strong><p>Review the import result here before closing the dialog.</p></li>
            </ol>
          </div>
          <div className="rr-setup-mode" hidden={!alternate}>
            {yearControls}
            {selectionStatus}
            {(sections.length > 0 || !selectionStatus) && <HistorySetup key={year?.id} formId={alternateFormId}
              year={year} sections={sections} refresh={refresh} action={action} />}
          </div>
        </>}
        {tile.id === 'templates' && <TemplateSetup formId={formId} revision={revision} refresh={refresh} action={action} />}
      </div>
    </Modal>
  )
}

function SchoolSetup({ registrar, ...props }: SetupData & { registrar: boolean }) {
  const [selected, setSelected] = useState<SetupTile>()
  return (
    <>
      <div className="rr-setup-grid">
        {setupTiles.filter(tile => registrar || !tile.registrar).map((tile) => {
          const Icon = tile.icon
          const titleId = `setup-${tile.id}-title`
          const descriptionId = `setup-${tile.id}-description`
          return (
            <button key={tile.id} type="button" className="panel rr-setup-tile" aria-haspopup="dialog"
              aria-labelledby={titleId} aria-describedby={descriptionId} onClick={() => setSelected(tile)}>
              <span className={`tile-icon ${tile.tone}`}><Icon size={21} aria-hidden="true" /></span>
              <ArrowUpRight className="rr-setup-arrow" size={17} aria-hidden="true" />
              <strong id={titleId}>{tile.title}</strong>
              <span id={descriptionId}>{tile.description}</span>
            </button>
          )
        })}
      </div>
      {selected && <SetupDialog key={selected.id} tile={selected} onClose={() => setSelected(undefined)} {...props} />}
    </>
  )
}

export function Records({ user, view, yearId, onChange }: { user: User; view: View; yearId?: number; onChange?: () => void }) {
  const [revision, setRevision] = useState(0)
  const [yearOverride, setYearOverride] = useState<{ external?: number; id: number }>()
  const [sectionId, setSectionId] = useState<number>()
  const [templateOpen, setTemplateOpen] = useState(false)
  const registrar = user.role === 'registrar'
  const canManageTemplates = view === 'forms' && registrar
  const canAccess = view !== 'promotion' || registrar
  const schoolYears = useRemote<Year[]>(canAccess ? '/years' : undefined, revision)
  const years = schoolYears.data ?? []
  const selectedYearId = yearOverride && yearOverride.external === yearId ? yearOverride.id : yearId
  const year = years.find((entry) => entry.id === selectedYearId) ?? years.find((entry) => entry.active) ?? years[0]
  const sectionResponse = useRemote<Section[]>(year ? `/sections?year_id=${year.id}` : undefined, revision)
  const sections = sectionResponse.data ?? []
  const section = sections.find((entry) => entry.id === sectionId) ?? sections[0]
  function retry() { setRevision((value) => value + 1) }
  function refresh() { retry(); onChange?.() }
  const yearPicker = year && (
    <Dropdown label={<><CalendarDays size={16} aria-hidden="true" /> School year</>} value={year.id}
      onChange={value => { setYearOverride({ external: yearId, id: Number(value) }); setSectionId(undefined) }}
      options={years.map(entry => ({ value: entry.id, label: `${entry.name}${entry.active ? ' · Active' : ''}` }))} />
  )
  const sectionPicker = <Dropdown className="rr-section-picker" label={<><UsersRound size={16} aria-hidden="true" /> Grade level &amp; section</>}
    value={section?.id ?? ''} disabled={!sections.length}
    onChange={value => setSectionId(Number(value))} placeholder={sectionResponse.busy ? 'Loading sections…' : 'No sections available'}
    options={sectionChoices(sections)} />
  const yearLoading = schoolYears.busy && !schoolYears.data
  const sectionLoading = sectionResponse.busy && !sectionResponse.data
  const yearStatus = (yearLoading || schoolYears.error)
    ? <RemoteStatus busy={yearLoading} error={schoolYears.error} onRetry={retry} /> : null
  const sectionStatus = (sectionLoading || sectionResponse.error)
    ? <RemoteStatus busy={sectionLoading} error={sectionResponse.error} onRetry={retry} /> : null
  const setupData = { years, year, sections, section, yearPicker, yearStatus, sectionPicker, sectionStatus, revision, refresh }
  return (
    <div className="rr-page">
      {!canAccess ? <Empty title="Registrar access required" standalone>Only registrars can use this workflow.</Empty> : <>
        {yearStatus}
        {view === 'setup' ? (
          <SchoolSetup registrar={registrar} {...setupData} />
        ) : <>
          {(year || canManageTemplates) && <header className="panel rr-selectors">
            {year && <>{yearPicker}{sectionPicker}</>}
            {canManageTemplates && <button type="button" className="rr-button rr-button--secondary rr-template-trigger"
              aria-haspopup="dialog" onClick={() => setTemplateOpen(true)}>
              <Settings2 size={16} aria-hidden="true" /> Official form templates
            </button>}
          </header>}
          {canManageTemplates && templateOpen && <SetupDialog tile={templateTile} onClose={() => setTemplateOpen(false)} {...setupData} />}
          {sectionStatus}
          {year && section
            ? <SectionWorkspace key={`${view}-${section.id}`} view={view} section={section} year={year} years={years} registrar={registrar} refresh={refresh} revision={revision} />
            : !schoolYears.busy && !schoolYears.error && !sectionResponse.busy && !sectionResponse.error &&
              <Empty title={year ? 'No sections available' : 'No school years yet'} standalone>{registrar ? 'Add a school year and its sections in School Year & Class Setup.' : 'Contact the registrar to check your section assignment.'}</Empty>}
        </>}
      </>}
    </div>
  )
}
