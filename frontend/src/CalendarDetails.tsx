import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { BookOpen, Check, ClipboardList, Clock3, Pencil, Plus, X } from 'lucide-react'
import { api, cachedStaffRead, refreshStaffRead } from './api'
import { CalendarAttachment } from './CalendarAttachment'
import { FileDropzone, type FileUploadState } from './components/FileDropzone'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import type { UploadProgress } from './fileUpload'
import type { TaskStatus } from './TaskBoard'

type Lesson = {
  assignments: string[]
  title: string
  description: string
  attachment_name: string | null
  attachment_type: string | null
  attachment_size?: number | null
}

type Section = 'assignments' | 'lesson'
type EditMode = { section: Section; action: 'add' | 'edit' }
const statusLabels: Record<TaskStatus, string> = {
  not_started: 'Pending', in_progress: 'In progress', in_review: 'In review', completed: 'Completed',
}

function DetailsSection({ label, icon, children }: {
  label: string; icon: ReactNode; children: ReactNode
}) {
  return (
    <section className="calendar-details-section" aria-label={label}>
      <header className="calendar-section-head">
        <span className="calendar-section-icon" aria-hidden="true">{icon}</span>
        <h4>{label}</h4>
      </header>
      {children}
    </section>
  )
}

function message(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

export function CalendarDetails({ title, subtitle, classDetails, description, path, onClose, onEdit, complete, modal = false }: {
  title: string
  subtitle: string
  classDetails?: string
  description?: string
  path: string
  onClose: () => void
  onEdit: () => void
  modal?: boolean
  complete?: { done: boolean; status: TaskStatus; busy: boolean; error: string; toggle: () => void }
}) {
  const [lesson, setLesson] = useState(() => {
    const cached = cachedStaffRead<Lesson>(path)
    return cached?.fresh ? cached.data : undefined
  })
  const [editing, setEditing] = useState<EditMode | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [busy, setBusy] = useState(false)
  const [remove, setRemove] = useState(false)
  const [attachment, setAttachment] = useState<File>()
  const [upload, setUpload] = useState<FileUploadState>()
  const close = useRef<HTMLButtonElement>(null)
  const lessonEdit = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef<HTMLButtonElement>(null)

  useEffect(() => { close.current?.focus({ preventScroll: true }) }, [])

  useEffect(() => {
    if (editing || !returnFocus.current) return
    const trigger = returnFocus.current
    const available = trigger.isConnected && !trigger.disabled
    const fallback = trigger.closest('.calendar-section-actions')?.querySelector<HTMLButtonElement>('button:not(:disabled)')
    const target = available ? trigger : fallback ?? close.current
    target?.focus({ preventScroll: true })
    returnFocus.current = null
  }, [editing])

  useEffect(() => {
    const request = new AbortController()
    void api<Lesson>(path, { signal: request.signal }).then(result => {
      if (!request.signal.aborted) setLesson(result)
    }).catch(error => { if (!request.signal.aborted) setLoadError(message(error)) })
    return () => request.abort()
  }, [path, attempt])

  function chooseAttachment(file?: File) {
    setAttachment(file)
    setUpload(undefined)
    setActionError('')
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !lesson || !editing) return
    setActionError('')
    const fields = new FormData(event.currentTarget)
    const text = (name: string) => String(fields.get(name) ?? '').trim()
    const lines = text('assignments').split(/\r?\n/).map(line => line.trim()).filter(Boolean)
    const assignments = editing.section !== 'assignments' ? lesson.assignments
      : editing.action === 'add' ? [...lesson.assignments, ...lines] : lines
    const file = editing.section === 'lesson' ? attachment : undefined
    if (editing.section === 'assignments' && editing.action === 'add' && !lines.length) {
      setActionError('Enter at least one assignment.')
      return
    }
    if (assignments.length > 30 || assignments.some(line => line.length > 300)) {
      setActionError('Enter up to 30 assignments, with no more than 300 characters on each line.')
      return
    }
    if (file && file.size > 10 * 1024 * 1024) {
      setActionError('Lesson plan files must be 10 MB or smaller.')
      return
    }
    const payload = new FormData()
    payload.set('details', JSON.stringify({
      assignments,
      title: editing.section === 'lesson' ? text('title') : lesson.title,
      description: editing.section === 'lesson' ? text('description') : lesson.description,
      remove_attachment: editing.section === 'lesson' && remove && !file,
    }))
    if (file) payload.set('file', file)
    setBusy(true)
    const reportProgress = file
      ? (progress: UploadProgress) => setUpload({ file, progress, processing: 'Saving lesson plan…' })
      : undefined
    reportProgress?.({ phase: 'preparing' })
    try {
      setLesson(await api<Lesson>(path, { method: 'PUT', body: payload, onUploadProgress: reportProgress }))
      setUpload(undefined)
      setEditing(null)
    } catch (error) {
      setUpload(current => current && { ...current, outcome: 'failed' })
      setActionError(message(error))
    } finally {
      setBusy(false)
    }
  }

  const mime = lesson?.attachment_type
  const name = lesson?.attachment_name
  const attachmentPath = path.replace(/(\?|$)/, '/attachment$1')
  const hasPlan = Boolean(lesson?.title || lesson?.description || name)

  function sectionActions(section: Section, empty: boolean, addDisabled: boolean, emptyText: string) {
    function open(action: EditMode['action'], trigger: HTMLButtonElement) {
      returnFocus.current = trigger
      setRemove(false)
      chooseAttachment()
      setEditing({ section, action })
    }

    return (
      <footer className="calendar-section-footer" hidden={editing?.section === section}>
        {empty && <p>{emptyText}</p>}
        <div className="calendar-section-actions">
          <button type="button" className="calendar-detail-action" disabled={empty || !!editing} ref={section === 'lesson' ? lessonEdit : undefined}
            aria-label={section === 'assignments' ? 'Edit assignments' : 'Edit lesson plan'}
            onClick={event => open('edit', event.currentTarget)}>Edit</button>
          <button type="button" className="calendar-detail-action calendar-add-action" disabled={addDisabled || !!editing}
            aria-label={section === 'assignments' ? 'Add assignments' : hasPlan ? 'Add lesson attachment' : 'Add lesson plan'}
            onClick={event => open('add', event.currentTarget)}>Add <Plus size={14} aria-hidden="true" /></button>
        </div>
      </footer>
    )
  }

  function sectionEditor(section: Section) {
    if (!lesson || editing?.section !== section) return null
    const adding = editing.action === 'add'
    return (
      <form className="planner-form calendar-detail-form" onSubmit={save}>
        <fieldset className="planner-form-fields" disabled={busy}>
          {section === 'assignments' ? (
            <label>{adding ? 'New assignments' : 'Tasks & assignments'}
              <textarea name="assignments" rows={4} autoFocus required={adding}
                defaultValue={adding ? '' : lesson.assignments.join('\n')} placeholder="Enter one task or assignment per line" />
            </label>
          ) : <>
            <label>Lesson plan title<input name="title" defaultValue={lesson.title} maxLength={120} autoFocus={!adding || !hasPlan} /></label>
            <label>Lesson plan description<textarea name="description" rows={4} defaultValue={lesson.description} maxLength={4000} /></label>
            <FileDropzone label={name ? 'Replace attachment' : 'Attach lesson plan'} accept=".pdf,.png,.jpg,.jpeg,.docx"
              formats="PDF, PNG, JPG, or DOCX · Up to 10 MB" file={attachment} upload={upload} retry="submit"
              onFile={chooseAttachment} disabled={busy} autoFocus={adding && hasPlan} required={adding && hasPlan}
              help="PDF and images can be previewed; Word files can be downloaded." />
            {name && <label className="planner-check-label"><input type="checkbox" checked={remove} onChange={event => setRemove(event.target.checked)} /> Remove {name}</label>}
          </>}
        </fieldset>
        {actionError && <p className="planner-error" role="alert">{actionError}</p>}
        <div className="planner-form-actions">
          <button type="button" className="planner-button" disabled={busy} onClick={() => { setEditing(null); setActionError('') }}>Cancel</button>
          <button type="submit" className="planner-button planner-primary" disabled={busy} aria-busy={busy}>
            {busy ? 'Saving…' : section === 'assignments' ? 'Save assignments' : 'Save lesson plan'}
          </button>
        </div>
      </form>
    )
  }

  const detailsSubtitle = classDetails ? `${subtitle} · ${classDetails}` : subtitle
  const editClass = classDetails && <button type="button" className={modal ? 'button secondary' : 'calendar-detail-action calendar-class-edit'}
    disabled={busy} onClick={onEdit} aria-label="Edit recurring class" title={modal ? undefined : 'Edit recurring class'}>
    <Pencil size={modal ? 14 : 11} aria-hidden="true" /> {modal && 'Edit recurring class'}
  </button>
  const body = (
      <div className="calendar-details-body">
        {!classDetails && <div className="calendar-entry-actions">
          {complete && <span className="calendar-entry-status" data-status={complete.status}>
            {complete.done ? <Check size={15} aria-hidden="true" /> : <Clock3 size={15} aria-hidden="true" />}
            {statusLabels[complete.status]}
          </span>}
          <div className="planner-controls">
            <button type="button" className="calendar-detail-action" disabled={busy} onClick={onEdit} aria-label={complete ? 'Edit task' : 'Edit entry'}>
              <Pencil size={14} aria-hidden="true" /> {complete ? 'Edit task' : 'Edit'}
            </button>
            {complete && <button type="button" className="calendar-detail-action" disabled={busy}
              aria-disabled={complete.busy} onClick={() => { if (!complete.busy) complete.toggle() }}>
              <Check size={15} aria-hidden="true" /> {complete.done ? 'Reopen' : 'Complete'}
            </button>}
          </div>
        </div>}
        {description && <p className="calendar-entry-note">{description}</p>}
        {complete?.error && <p className="planner-error" role="alert">{complete.error}</p>}
        {loadError && <div className="planner-error" role="alert">{loadError}
          <button type="button" className="planner-text-button" onClick={() => {
            refreshStaffRead(path)
            setLoadError('')
            setAttempt(current => current + 1)
          }}>Try again</button>
        </div>}
        {!lesson && !loadError && <LoadingStatus>Loading entry details…</LoadingStatus>}
        {lesson && <>
          <DetailsSection label="Tasks & assignments"  icon={<ClipboardList size={19} />}>
            {editing?.section !== 'assignments' && lesson.assignments.length > 0 &&
              <ul className="calendar-assignments">{lesson.assignments.map((task, index) => <li key={index}>{task}</li>)}</ul>}
            {sectionActions('assignments', !lesson.assignments.length, lesson.assignments.length >= 30, 'No assignments added yet.')}
            {sectionEditor('assignments')}
          </DetailsSection>
          <DetailsSection label="Lesson plan" icon={<BookOpen size={19} />}>
            {editing?.section !== 'lesson' && <>
              {lesson.title && <strong>{lesson.title}</strong>}
              {lesson.description && <p className="lesson-description">{lesson.description}</p>}
              {name && mime && <CalendarAttachment path={attachmentPath} name={name} mime={mime} size={lesson.attachment_size}
                disabled={!!editing} onModify={shouldRemove => {
                  returnFocus.current = lessonEdit.current
                  setRemove(shouldRemove)
                  chooseAttachment()
                  setEditing({ section: 'lesson', action: 'edit' })
                }} />}
            </>}
            {sectionActions('lesson', !hasPlan, Boolean(name), 'No lesson plan added yet.')}
            {sectionEditor('lesson')}
            {!editing && actionError && <p className="planner-error" role="alert">{actionError}</p>}
          </DetailsSection>
        </>}
      </div>
  )

  if (modal) return (
    <Modal title={title} description={detailsSubtitle}
      className="planner-shell calendar-entry-dialog" onClose={onClose} busy={busy} footer={editClass}>
      {body}
    </Modal>
  )

  return (
    <aside className="planner-panel calendar-details" aria-label="Calendar entry details"
      onKeyDown={event => {
        if (event.key !== 'Escape' || busy) return
        if (event.target instanceof Element && event.target.closest('dialog[open]')) return
        event.stopPropagation()
        onClose()
      }}>
      <header className="calendar-details-head">
        <div className="calendar-details-heading">
          <div className="calendar-details-title"><h3>{title}</h3>{editClass}</div>
          <p>{detailsSubtitle}</p>
        </div>
        <button ref={close} className="planner-icon" type="button" aria-label="Close entry details" disabled={busy} onClick={onClose}><X size={19} /></button>
      </header>
      {body}
    </aside>
  )
}
