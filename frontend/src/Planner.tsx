import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { CalendarDays, Check, ChevronLeft, ChevronRight, Clock3, ListTodo, Plus, Repeat2 } from 'lucide-react'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown, MultiDropdown } from './components/Pickers'
import { DatePicker, TimePicker } from './components/DateTimePickers'
import { ApiError, api, cachedStaffRead, refreshStaffRead } from './api'
import { TaskBoard, taskColumns, taskPriorities, taskStatus, type Task, type TaskStatus } from './TaskBoard'
import { CalendarDetails } from './CalendarDetails'
import './planner.css'
import './calendar.css'

const colors = ['lavender', 'mint', 'peach', 'blue', 'rose'] as const
const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const weekdayOptions = weekdays.map((label, value) => ({ label, value }))
const endpoints = { schedule: 'schedules', event: 'events', task: 'tasks' } as const
const shortDateFormat = new Intl.DateTimeFormat('en-PH', { month: 'short', day: 'numeric', timeZone: 'UTC' })
const shortWeekdayFormat = new Intl.DateTimeFormat('en-PH', { weekday: 'short', timeZone: 'UTC' })
const detailDateFormat = new Intl.DateTimeFormat('en-PH', { weekday: 'long', month: 'long', day: 'numeric', timeZone: 'UTC' })
const fullDateFormat = new Intl.DateTimeFormat('en-PH', { dateStyle: 'full', timeZone: 'UTC' })
const manilaDateFormat = new Intl.DateTimeFormat('en-PH', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Manila',
})

type Color = typeof colors[number]
type Kind = keyof typeof endpoints
type Item = { id: number; title: string; notes: string }
type Schedule = Item & {
  class_name: string; color: Color; weekday: number; weekdays?: number[]; start_time: string; end_time: string
  effective_start: string; effective_end: string
}
type Event = Item & { color: Color; event_date: string; start_time: string | null; end_time: string | null }
type Occurrence =
  | { kind: 'schedule'; day: string; item: Schedule }
  | { kind: 'event'; day: string; item: Event }
  | { kind: 'task'; day: string; item: Task }
type ClassOccurrence = Extract<Occurrence, { kind: 'schedule' }>
type TimedOccurrence = Exclude<Occurrence, { kind: 'task' }>
type CalendarSelection = { kind: 'occurrence'; key: string } | { kind: 'task'; item: Task }
type Overview = { upcoming: TimedOccurrence[]; tasks: Task[] }
type EditorState =
  | { kind: Kind; day: string; item?: undefined; initialStatus?: TaskStatus }
  | { kind: 'schedule'; day: string; item: Schedule }
  | { kind: 'event'; day: string; item: Event }
  | { kind: 'task'; day: string; item: Task }

function manilaClock() {
  const parts = manilaDateFormat.formatToParts(new Date())
  const get = (type: Intl.DateTimeFormatPartTypes) => parts.find(part => part.type === type)?.value ?? ''
  return { day: `${get('year')}-${get('month')}-${get('day')}`, minutes: Number(get('hour')) * 60 + Number(get('minute')) }
}

// Date values represent school days. Use UTC only for date arithmetic and formatting.
const asDate = (day: string) => new Date(`${day}T00:00:00Z`)
const dateKey = (day: Date) => day.toISOString().slice(0, 10)
const weekdayIndex = (day: string) => (asDate(day).getUTCDay() + 6) % 7
const shortDate = (day: string) => shortDateFormat.format(asDate(day))
const scheduleWeekdays = (item: Schedule) => item.weekdays ?? [item.weekday]

function addDays(day: string, count: number) {
  const date = asDate(day)
  date.setUTCDate(date.getUTCDate() + count)
  return dateKey(date)
}

function dateSpan(day: string, count: number) {
  return Array.from({ length: count }, (_, n) => addDays(day, n))
}

function weekStart(day: string) {
  return addDays(day, -asDate(day).getUTCDay())
}

function toMinutes(value: string) {
  const [hours, minutes] = value.split(':').map(Number)
  return hours * 60 + minutes
}

function formatTime(minutes: number) {
  const hours = Math.floor(minutes / 60)
  const remainder = minutes % 60
  return `${hours % 12 || 12}:${String(remainder).padStart(2, '0')} ${hours < 12 ? 'AM' : 'PM'}`
}

function occurrenceTime(occurrence: Occurrence) {
  if (occurrence.kind === 'task') return ''
  const { start_time, end_time } = occurrence.item
  return start_time && end_time ? `${formatTime(toMinutes(start_time))} – ${formatTime(toMinutes(end_time))}` : 'All day'
}

function occurrenceColor(occurrence: Occurrence) {
  return occurrence.item.color ?? 'lavender'
}

const occurrenceKey = (occurrence: Occurrence) => `${occurrence.kind}-${occurrence.item.id}-${occurrence.day}`

function errorText(reason: unknown) {
  return reason instanceof Error ? reason.message : 'Something went wrong. Please try again.'
}

function usePlannerData<T>(path: string | null, revision = 0) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{
    path: string; revision: number; attempt: number
    latest?: { path: string; data: T }; error?: string
  }>()
  useEffect(() => {
    if (!path) return
    const request = new AbortController()
    api<T>(path, { signal: request.signal })
      .then(data => {
        if (!request.signal.aborted) setResult({ path, revision, attempt, latest: { path, data } })
      })
      .catch(reason => {
        const unavailable = reason instanceof ApiError && [401, 403, 404].includes(reason.status)
        if (!request.signal.aborted) setResult(previous => ({
          path, revision, attempt, latest: unavailable ? undefined : previous?.latest, error: errorText(reason),
        }))
      })
    return () => request.abort()
  }, [path, revision, attempt])
  const samePath = result?.path === path
  const settled = samePath && result.revision === revision && result.attempt === attempt
  const cached = path ? cachedStaffRead<T>(path) : undefined
  const latest = path && cached ? { path, data: cached.data } : result?.latest
  return {
    data: latest?.path === path ? latest?.data : undefined,
    latest,
    error: settled ? result.error : undefined,
    loading: !!path && !settled && !cached?.fresh,
    retry: () => {
      if (path) refreshStaffRead(path)
      setAttempt(current => current + 1)
    },
  }
}

function useCalendarWeek(today: string, revision: number, enabled = true) {
  const [selection, setSelection] = useState({ day: today, previous: today })
  const start = weekStart(selection.day)
  const calendar = usePlannerData<Occurrence[]>(enabled ? `/planner/calendar?start=${start}&end=${addDays(start, 6)}` : null, revision)
  // Keep the selected date and its rows together until the next week is ready.
  const loadedStart = calendar.latest && new URLSearchParams(calendar.latest.path.split('?')[1]).get('start')
  const displayedStart = loadedStart || start
  const displayedDay = displayedStart === start ? selection.day : addDays(displayedStart, asDate(selection.previous).getUTCDay())
  const week = dateSpan(displayedStart, 7)
  const direction = displayedStart === weekStart(selection.previous) ? undefined
    : displayedDay < selection.previous ? 'previous' as const : 'next' as const

  function selectDay(next: string | ((day: string) => string)) {
    setSelection(current => {
      const day = typeof next === 'function' ? next(current.day) : next
      return !day || day === current.day ? current : { day, previous: displayedDay }
    })
  }

  return { calendar, selectedDay: selection.day, displayedDay, week, direction, selectDay }
}

function LoadError({ error, retry }: { error: string; retry: () => void }) {
  return (
    <div className="planner-error" role="alert">
      <span>{error}</span><button type="button" className="planner-text-button" onClick={retry}>Try again</button>
    </div>
  )
}

type Slot = { occurrence: TimedOccurrence; start: number; end: number; duration: number; lane: number; lanes: number }
const minimumSlotMinutes = 26

function layoutSlots(occurrences: Occurrence[]) {
  const timed = occurrences.flatMap(occurrence => {
    if (occurrence.kind === 'task' || !occurrence.item.start_time || !occurrence.item.end_time) return []
    const start = toMinutes(occurrence.item.start_time)
    const actualEnd = toMinutes(occurrence.item.end_time)
    const end = Math.min(24 * 60, Math.max(actualEnd, start + minimumSlotMinutes))
    return [{ occurrence, start, end, duration: actualEnd - start, lane: 0, lanes: 1 }]
  }).sort((a, b) => a.start - b.start || b.end - a.end)
  let laneEnds: number[] = []
  let cluster: Slot[] = []
  let clusterEnd = 0
  const finishCluster = () => {
    for (const slot of cluster) slot.lanes = laneEnds.length
    cluster = []
    laneEnds = []
  }
  for (const slot of timed) {
    if (slot.start >= clusterEnd) finishCluster()
    const available = laneEnds.findIndex(end => end <= slot.start)
    slot.lane = available < 0 ? laneEnds.length : available
    laneEnds[slot.lane] = slot.end
    cluster.push(slot)
    clusterEnd = Math.max(...laneEnds)
  }
  finishCluster()
  return timed
}

function CalendarItem({ occurrence, onOpen, active, compact = false }: {
  occurrence: Occurrence; onOpen: (occurrence: Occurrence, trigger: HTMLButtonElement) => void; active: boolean; compact?: boolean
}) {
  const detail = occurrenceTime(occurrence)
  const className = occurrence.kind === 'schedule' ? occurrence.item.class_name : ''
  const task = occurrence.kind === 'task' ? occurrence.item : undefined
  const descriptionId = task?.notes ? `calendar-notes-${occurrenceKey(occurrence)}` : undefined
  return (
    <button type="button" className={`planner-calendar-item${compact ? ' planner-calendar-item-compact' : ''}${task ? ' calendar-task-tile' : ''}`}
      data-planner-color={occurrenceColor(occurrence)}
      data-completed={task?.completed ?? false}
      title={task ? undefined : [occurrence.item.title, className, detail].filter(Boolean).join(' · ')}
      aria-label={`View ${occurrence.item.title}, ${[className, detail, shortDate(occurrence.day)].filter(Boolean).join(', ')}`}
      aria-describedby={descriptionId}
      aria-expanded={active}
      onClick={event => onOpen(occurrence, event.currentTarget)}>
      {!task && <span className="calendar-tile-label">{className || 'Event'}</span>}
      <strong>{occurrence.item.title}</strong>
      {descriptionId && <span className="calendar-task-description" id={descriptionId}>{task?.notes}</span>}
      {!compact && <span className="calendar-tile-time"><Clock3 size={11} /> {detail}</span>}
    </button>
  )
}

function WeekCalendar({ week, clock, selectedDay, occurrences, activeKey, direction, onSelect, onOpen, onAdd }: {
  week: string[]; clock: ReturnType<typeof manilaClock>; selectedDay: string; occurrences: Occurrence[]; activeKey?: string
  direction?: 'previous' | 'next'
  onSelect: (day: string) => void; onOpen: (occurrence: Occurrence, trigger: HTMLButtonElement) => void; onAdd: (day: string) => void
}) {
  const byDay = new Map(week.map(day => [day, [] as Occurrence[]]))
  for (const occurrence of occurrences) byDay.get(occurrence.day)?.push(occurrence)
  const columns = week.map(day => {
    const items = byDay.get(day) ?? []
    const slots = layoutSlots(items)
    const timedMinutes = slots.reduce((total, { duration }) => total + duration, 0)
    return {
      day, slots, count: items.length, timedMinutes,
      allDay: items.filter(occurrence => occurrence.kind === 'task' || !occurrence.item.start_time),
    }
  })
  const hourHeight = 86
  let firstHour = 7
  let lastHour = 17
  for (const { slots } of columns) {
    for (const { start, end } of slots) {
      firstHour = Math.min(firstHour, Math.floor(start / 60))
      lastHour = Math.max(lastHour, Math.ceil(end / 60))
    }
  }
  const height = (lastHour - firstHour) * hourHeight
  const currentColumn = week.indexOf(clock.day)
  const currentY = (clock.minutes / 60 - firstHour) * hourHeight
  const showCurrentTime = currentColumn !== -1 && currentY >= 0 && currentY < height
  const tile = (occurrence: Occurrence, compact = false) => <CalendarItem key={occurrenceKey(occurrence)}
    occurrence={occurrence} onOpen={onOpen} active={activeKey === occurrenceKey(occurrence)} compact={compact} />
  return (
    <div className="planner-week-scroll" role="region" aria-label="Weekly calendar, Manila time" tabIndex={0}>
      <div key={week[0]} className="planner-week-table" data-week-motion={direction}>
        <div className="calendar-sticky-rows">
        <div className="planner-week-grid planner-week-head">
          <span className="planner-gutter-label calendar-zone"><strong></strong><small></small></span>
          {columns.map(({ day, count, timedMinutes }) => (
            <div className="planner-week-day" key={day} data-selected={day === selectedDay}>
              <button type="button" className="planner-week-day-button" aria-label={fullDateFormat.format(asDate(day))}
                aria-pressed={day === selectedDay} aria-current={day === clock.day ? 'date' : undefined} onClick={() => onSelect(day)}>
                <strong>{shortWeekdayFormat.format(asDate(day))} {Number(day.slice(8))}</strong>
                <span>{count} {count === 1 ? 'entry' : 'entries'}{timedMinutes > 0 && ` · ${Math.floor(timedMinutes / 60) ? `${Math.floor(timedMinutes / 60)}h ` : ''}${timedMinutes % 60 ? `${timedMinutes % 60}m` : ''}`}</span>
              </button>
              <button type="button" className="planner-icon planner-day-add" aria-label={`Add event on ${shortDate(day)}`} onClick={() => onAdd(day)}><Plus size={14} /></button>
            </div>
          ))}
        </div>
        <div className="planner-week-grid planner-all-day">
          <span className="planner-gutter-label">All day</span>
          {columns.map(({ day, allDay }) => (
            <div className="planner-all-day-column" key={day}>
              {allDay.map(occurrence => tile(occurrence, true))}
            </div>
          ))}
        </div>
        </div>
        <div className="planner-week-grid calendar-hours-grid" style={{ height }}>
          <div className="planner-hours">
            {Array.from({ length: lastHour - firstHour }, (_, i) => (
              <span key={i} style={{ top: i * hourHeight }}>{(firstHour + i) % 12 || 12} {firstHour + i < 12 ? 'AM' : 'PM'}</span>
            ))}
            {showCurrentTime && <span className="calendar-now-label" style={{ top: currentY }}>{formatTime(clock.minutes)}</span>}
          </div>
          {columns.map(({ day, slots }) => (
            <div className="planner-time-column" key={day} data-today={day === clock.day} style={{ backgroundSize: `100% ${hourHeight}px` }}>
              {slots.map(({ occurrence, start, end, lane, lanes }) => (
                <div className="planner-slot" key={occurrenceKey(occurrence)} style={{
                  top: (start / 60 - firstHour) * hourHeight,
                  height: (end - start) / 60 * hourHeight,
                  left: `${lane * 100 / lanes}%`,
                  width: `${100 / lanes}%`,
                }}>
                  {tile(occurrence)}
                </div>
              ))}
            </div>
          ))}
          {showCurrentTime && <div className="calendar-now-line" aria-hidden="true" style={{
            top: currentY, '--today-offset': `${currentColumn * 100 / 7}%`,
          } as React.CSSProperties} />}
        </div>
      </div>
    </div>
  )
}

function TaskList({ tasks, today, pending, activeTaskId, onOpen, onToggle }: {
  tasks: Task[]; today: string; pending: number | null; activeTaskId?: number; onOpen: (task: Task) => void
  onToggle: (task: Task) => void
}) {
  if (!tasks.length) return <div className="empty-state" role="status"><p>No tasks to show.</p></div>
  return (
    <ul className="planner-task-list">
      {tasks.map(task => (
        <li className="planner-task" key={task.id} data-completed={task.completed}>
          <button type="button" className="planner-task-check" role="checkbox" aria-checked={task.completed}
            aria-label={`Complete ${task.title}`} disabled={pending !== null} onClick={() => onToggle(task)}>
            {task.completed && <Check size={14} />}
          </button>
          <button type="button" className="planner-task-text" aria-expanded={task.id === activeTaskId} onClick={() => onOpen(task)}>
            <strong>{task.title}</strong>
            <span data-overdue={!task.completed && !!task.due_date && task.due_date < today}>
              {task.due_date ? `Due ${shortDate(task.due_date)}` : 'No deadline'}
            </span>
          </button>
        </li>
      ))}
    </ul>
  )
}

function ItemEditor({ edit, onClose, onSaved }: { edit: EditorState; onClose: () => void; onSaved: (day?: string) => void }) {
  const formId = useId()
  const { kind, day, item } = edit
  const schedule = edit.kind === 'schedule' ? edit.item : undefined
  const event = edit.kind === 'event' ? edit.item : undefined
  const task = edit.kind === 'task' ? edit.item : undefined
  const initialStatus = task ? taskStatus(task) : 'initialStatus' in edit ? edit.initialStatus : undefined
  const [hasTime, setHasTime] = useState(event ? event.start_time !== null : true)
  const [busy, setBusy] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [error, setError] = useState('')
  const label = kind === 'schedule' ? 'recurring class' : kind
  const description = {
    schedule: 'Set the subject, section, and weekly schedule.',
    event: 'Choose a date and time or make this an all-day event.',
    task: 'Organize your work and optionally show the deadline on your calendar.',
  }[kind]
  const path = `/planner/${endpoints[kind]}${item ? `/${item.id}` : ''}`

  async function submit(formEvent: FormEvent<HTMLFormElement>) {
    formEvent.preventDefault()
    if (busy) return
    setError('')
    const data = new FormData(formEvent.currentTarget)
    const text = (name: string) => String(data.get(name) ?? '').trim()
    const startTime = text('start_time').slice(0, 5)
    const endTime = text('end_time').slice(0, 5)
    const effectiveStart = text('effective_start')
    const effectiveEnd = text('effective_end')
    const dueDate = text('due_date')
    const title = text('title')
    if (!title || (kind === 'schedule' && !text('class_name'))) {
      setError(kind === 'schedule' ? 'Enter a subject and class name.' : 'Enter a title.')
      return
    }
    if ((kind === 'schedule' || (kind === 'event' && hasTime)) && (!startTime || !endTime || endTime <= startTime)) {
      setError(!startTime || !endTime ? 'Enter a start and end time.' : 'End time must be after start time.')
      return
    }
    if (kind === 'schedule' && effectiveEnd < effectiveStart) {
      setError('Last date must be on or after the first date.')
      return
    }
    const repeatDays = data.getAll('weekdays').map(Number).sort((a, b) => a - b)
    let firstOccurrence: string | undefined
    if (kind === 'schedule') {
      if (!repeatDays.length) {
        setError('Select at least one day for the class to repeat.')
        return
      }
      const firstDates = repeatDays.map(weekday => addDays(effectiveStart, (weekday - weekdayIndex(effectiveStart) + 7) % 7))
      if (firstDates.some(date => date > effectiveEnd)) {
        setError('The dates must include at least one occurrence of every selected weekday.')
        return
      }
      firstOccurrence = firstDates.sort()[0]
    }
    const details = kind === 'schedule' ? {
      class_name: text('class_name'), color: text('color'), weekdays: repeatDays,
      start_time: startTime, end_time: endTime, effective_start: effectiveStart, effective_end: effectiveEnd,
    } : kind === 'event' ? {
      color: text('color'), event_date: text('event_date'),
      start_time: hasTime ? startTime : null, end_time: hasTime ? endTime : null,
    } : {
      due_date: dueDate || null, status: text('status'), priority: text('priority'), show_on_calendar: data.has('show_on_calendar'),
      color: text('color'),
    }
    setBusy(true)
    try {
      await api<unknown>(path, { method: item ? 'PUT' : 'POST',
        body: JSON.stringify({ title, notes: text('notes'), ...details }) })
      onSaved(kind === 'event' ? text('event_date') : kind === 'schedule' && !item ? firstOccurrence : undefined)
    } catch (reason) {
      setError(errorText(reason))
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    setError('')
    setBusy(true)
    try {
      await api<void>(path, { method: 'DELETE' })
      onSaved()
    } catch (reason) {
      setError(errorText(reason))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal className="planner-shell" title={`${item ? 'Edit' : 'Add'} ${label}`} description={description} onClose={onClose} busy={busy}
      footer={dismiss => confirmDelete ? <>
        <button type="button" className="button secondary" disabled={busy} onClick={() => setConfirmDelete(false)}>Keep {label}</button>
        <button type="button" className="button secondary planner-danger" disabled={busy} aria-busy={busy} onClick={remove}>{busy ? 'Deleting…' : 'Delete'}</button>
      </> : <>
        {item && <button type="button" className="button text modal-delete" disabled={busy} onClick={() => setConfirmDelete(true)}>Delete</button>}
        <button type="button" className="button secondary" disabled={busy} onClick={dismiss}>Cancel</button>
        <button type="submit" form={formId} className="button primary" disabled={busy} aria-busy={busy}>{busy ? 'Saving…' : 'Save'}</button>
      </>}>
      {confirmDelete && <div className="planner-delete-confirm" role="status">
        <p>{kind === 'schedule' ? 'Delete this recurring class and all its occurrences?' : `Delete this ${label}?`}</p>
      </div>}
      <form id={formId} className="planner-form" hidden={confirmDelete} onSubmit={submit}>
        <fieldset className="planner-form-fields" disabled={busy}>
          <label>{kind === 'schedule' ? 'Subject' : 'Title'}<input name="title" defaultValue={item?.title} maxLength={120} required /></label>
          {kind === 'schedule' && <>
            <div className="planner-field-row">
              <label>Class or section<input name="class_name" defaultValue={schedule?.class_name} maxLength={120} required /></label>
              <MultiDropdown label="Repeats every" name="weekdays" defaultValue={schedule ? scheduleWeekdays(schedule) : [weekdayIndex(day)]}
                options={weekdayOptions} required disabled={busy} />
            </div>
            <div className="planner-field-row">
              <DatePicker label="First date" name="effective_start" defaultValue={schedule?.effective_start ?? day} required disabled={busy} />
              <DatePicker label="Last date" name="effective_end" defaultValue={schedule?.effective_end} required disabled={busy} />
            </div>
          </>}
          {kind === 'event' && <>
            <DatePicker label="Date" name="event_date" defaultValue={event?.event_date ?? day} required disabled={busy} />
            <label className="planner-check-label"><input type="checkbox" checked={!hasTime} onChange={e => setHasTime(!e.target.checked)} /> All-day event</label>
          </>}
          {kind !== 'task' && <>
            <div className="planner-field-row" hidden={kind === 'event' && !hasTime}>
              <TimePicker label="Starts" name="start_time" required={hasTime} disabled={busy || !hasTime} defaultValue={(schedule?.start_time ?? event?.start_time)?.slice(0, 5) ?? '08:00'} />
              <TimePicker label="Ends" name="end_time" required={hasTime} disabled={busy || !hasTime} defaultValue={(schedule?.end_time ?? event?.end_time)?.slice(0, 5) ?? '09:00'} />
            </div>
          </>}
          {kind === 'task' && <>
            <div className="planner-field-row">
              <Dropdown label="Status" name="status" defaultValue={initialStatus ?? 'not_started'}
                options={taskColumns.map(column => ({ value: column.status, label: column.label }))} disabled={busy} />
              <Dropdown label="Priority" name="priority" defaultValue={task?.priority ?? 'normal'} options={taskPriorities} disabled={busy} />
            </div>
            <DatePicker label="Deadline (optional)" name="due_date" defaultValue={task?.due_date ?? ''} disabled={busy} />
            <label className="planner-check-label"><input type="checkbox" name="show_on_calendar" defaultChecked={task?.show_on_calendar ?? true} /> Show deadline on calendar</label>
          </>}
          <fieldset className="calendar-color-picker">
            <legend>Calendar color</legend>
            <div className="calendar-swatches">
              {colors.map(color => <label key={color} title={color[0].toUpperCase() + color.slice(1)} data-planner-color={color}>
                <input type="radio" name="color" value={color} defaultChecked={color === ((schedule?.color ?? event?.color ?? task?.color) || 'lavender')}
                  aria-label={color[0].toUpperCase() + color.slice(1)} />
                <Check size={16} aria-hidden="true" />
              </label>)}
            </div>
          </fieldset>
          <label>{kind === 'task' ? 'Description (optional)' : 'Notes (optional)'}<textarea name="notes" rows={3} maxLength={1000} defaultValue={item?.notes} /></label>
        </fieldset>
      </form>
      {error && <p className="planner-error modal-error" role="alert">{error}</p>}
    </Modal>
  )
}

function ScheduleList({ today, revision, onClose, onAdd, onEdit }: {
  today: string; revision: number; onClose: () => void; onAdd: () => void; onEdit: (item: Schedule) => void
}) {
  const { data, error, loading, retry } = usePlannerData<Schedule[]>('/planner/schedules', revision)
  return (
    <Modal title="Recurring classes" description="Manage classes that repeat weekly between their first and last dates." onClose={onClose}
      footer={dismiss => <>
        <button type="button" className="button secondary" onClick={dismiss}>Done</button>
        <button type="button" className="button primary" onClick={onAdd}><Plus size={17} aria-hidden="true" /> Add recurring class</button>
      </>}>
      <div className="planner-schedule-list">
        {error && <LoadError error={error} retry={retry} />}
        {loading && !data && <LoadingStatus>Loading classes…</LoadingStatus>}
        {!loading && !error && !data?.length && <div className="modal-empty empty-state">
          <CalendarDays size={23} aria-hidden="true" /><h3>No recurring classes yet</h3><p>Add a class to put it on your weekly calendar.</p>
        </div>}
        {data?.map(item => (
          <button type="button" key={item.id} className="planner-schedule-row" onClick={() => onEdit(item)} data-planner-color={item.color}>
            <span className="planner-color-dot" aria-hidden="true" />
            <span><strong>{item.title} · {item.class_name}</strong>
              <span>{scheduleWeekdays(item).map(day => weekdays[day]).join(', ')} · {formatTime(toMinutes(item.start_time))} – {formatTime(toMinutes(item.end_time))}</span>
              <span>{item.effective_start} to {item.effective_end}{item.effective_end < today ? ' · Ended' : ''}</span>
            </span>
            <ChevronRight size={16} aria-hidden="true" />
          </button>
        ))}
      </div>
    </Modal>
  )
}

function ClassDetails({ occurrence, onClose, onEdit, modal }: {
  occurrence: ClassOccurrence; onClose: () => void; onEdit: () => void; modal?: boolean
}) {
  const { item, day } = occurrence
  return <CalendarDetails title={item.title} subtitle={detailDateFormat.format(asDate(day))}
    classDetails={`${item.class_name} · ${occurrenceTime(occurrence)}`} description={item.notes}
    path={`/planner/lessons/schedule/${item.id}?day=${day}`} onClose={onClose} onEdit={onEdit} modal={modal} />
}

export function Planner({ view = 'calendar' }: { view?: 'calendar' | 'tasks' }) {
  const [clock, setClock] = useState(manilaClock)
  const today = clock.day
  const [revision, setRevision] = useState(0)
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [scheduleOpen, setScheduleOpen] = useState(false)
  const [agendaRequested, setAgendaRequested] = useState(false)
  const [pendingTask, setPendingTask] = useState<number | null>(null)
  const [taskError, setTaskError] = useState('')
  const [selection, setSelection] = useState<CalendarSelection>()
  const detailTrigger = useRef<HTMLElement>(null)
  const datePicker = useRef<HTMLButtonElement>(null)
  const agenda = useRef<HTMLDetailsElement>(null)
  const { calendar, selectedDay, displayedDay, week, direction, selectDay } = useCalendarWeek(today, revision, view === 'calendar')
  const taskPath = view === 'tasks' ? '/planner/tasks' : agendaRequested ? '/planner/tasks?open_only=true' : null
  const tasks = usePlannerData<Task[]>(taskPath, revision)
  const occurrences = calendar.latest?.data ?? []
  const selectedOccurrenceKey = selection?.kind === 'occurrence' ? selection.key : undefined
  const active = occurrences.find(occurrence => occurrenceKey(occurrence) === selectedOccurrenceKey)
  const activeTask = selection?.kind === 'task' ? selection.item : undefined
  const activeKey = activeTask?.due_date
    ? occurrenceKey({ kind: 'task', item: activeTask, day: activeTask.due_date })
    : selectedOccurrenceKey

  useEffect(() => {
    if (view !== 'calendar') return
    const timer = window.setInterval(() => setClock(manilaClock()), 15000)
    return () => window.clearInterval(timer)
  }, [view])

  function changeDay(day: string | ((day: string) => string)) {
    if (!day) return
    if (typeof day === 'function' || weekStart(day) !== week[0]) setSelection(undefined)
    selectDay(day)
  }

  function closeDetails() {
    setSelection(undefined)
    if (detailTrigger.current?.isConnected) detailTrigger.current.focus({ preventScroll: true })
    else datePicker.current?.focus({ preventScroll: true })
  }

  function openOccurrence(occurrence: Occurrence, trigger: HTMLButtonElement) {
    changeDay(occurrence.day)
    if (occurrence.kind === 'task') {
      openTask(occurrence.item, trigger)
      return
    }
    detailTrigger.current = trigger
    setSelection({ kind: 'occurrence', key: occurrenceKey(occurrence) })
  }

  function openTask(task: Task, trigger?: HTMLButtonElement) {
    detailTrigger.current = trigger ?? agenda.current?.querySelector('summary') ?? null
    if (agenda.current) agenda.current.open = false
    setSelection({ kind: 'task', item: task })
    setTaskError('')
  }

  function showEditor(next: EditorState) {
    if (agenda.current) agenda.current.open = false
    setEditor(next)
  }

  function saved(day?: string) {
    setEditor(null)
    if (day && view === 'calendar') changeDay(day)
    setRevision(current => current + 1)
  }

  async function changeTask(task: Task, endpoint: 'completion' | 'status', change: { completed: boolean } | { status: TaskStatus }) {
    if (pendingTask !== null) return
    setPendingTask(task.id)
    setTaskError('')
    try {
      const updated = await api<Task>(`/planner/tasks/${task.id}/${endpoint}`, {
        method: 'PATCH', body: JSON.stringify(change),
      })
      setSelection(current => current?.kind === 'task' && current.item.id === updated.id
        ? { kind: 'task', item: updated } : current)
      setRevision(current => current + 1)
    } catch (reason) {
      setTaskError(errorText(reason))
    } finally {
      setPendingTask(null)
    }
  }

  function openScheduleEditor(item?: Schedule) {
    setScheduleOpen(false)
    setEditor({ kind: 'schedule', day: selectedDay, item })
  }

  const taskPanel = (
    <section className="planner-panel planner-tasks" aria-label="Tasks">
      <div className="planner-mini-header">
        <div className="planner-task-heading"><ListTodo size={17} aria-hidden="true" /><h3>Open tasks</h3></div>
        <button type="button" className="planner-icon" aria-label="Add task" onClick={() => showEditor({ kind: 'task', day: selectedDay })}><Plus size={18} /></button>
      </div>
      {tasks.error && <LoadError error={tasks.error} retry={tasks.retry} />}
      {taskError && <p className="planner-error" role="alert">{taskError}</p>}
      {tasks.loading && !tasks.data && <LoadingStatus>Loading tasks…</LoadingStatus>}
      {tasks.data && <TaskList tasks={tasks.data} today={today} pending={tasks.loading ? -1 : pendingTask}
        activeTaskId={activeTask?.id} onOpen={openTask}
        onToggle={task => void changeTask(task, 'completion', { completed: !task.completed })} />}
    </section>
  )

  return (
    <section className={`planner-shell planner-shell--${view === 'tasks' ? 'board' : 'calendar'}`} aria-label={view === 'calendar' ? 'Teacher planner' : 'Task Board workspace'}>
      <header className="planner-page-header">
        <div><h2>{view === 'calendar' ? 'My Calendar' : 'Task Board'}</h2>
          <p>{view === 'calendar' ? 'Plan your classes, events, and deadlines in one place.' : 'Organize your tasks by status and keep track of deadlines.'}</p>
        </div>
        <div className="planner-controls">
          {view === 'calendar' && <button type="button" className="planner-button" onClick={() => setScheduleOpen(true)}><Repeat2 size={17} /> Add recurring classes</button>}
          <button type="button" className="planner-button planner-primary" onClick={() => showEditor({ kind: view === 'calendar' ? 'event' : 'task', day: selectedDay })}>
            <Plus size={18} /> {view === 'calendar' ? 'New event' : 'Create task'}
          </button>
        </div>
      </header>
      {view === 'calendar' ? (
        <div className="calendar-workspace" data-entry-open={Boolean(activeTask || active)}>
          <section className="planner-panel planner-week" aria-label="Calendar week">
            <header className="planner-week-header">
              <div><h3>{shortDate(week[0])} – {shortDate(week[6])}, {week[6].slice(0, 4)}</h3>
                <span>Weekly schedule</span>
              </div>
              <div className="planner-controls">
                <div className="calendar-date-nav" role="group" aria-label="Week navigation">
                  <button type="button" className="planner-icon" aria-label="Previous week" onClick={() => changeDay(day => addDays(day, -7))}><ChevronLeft size={18} /></button>
                  <DatePicker triggerRef={datePicker} className="calendar-date-picker" aria-label="Jump to date" value={selectedDay} onChange={changeDay} required />
                  <button type="button" className="planner-icon" aria-label="Next week" onClick={() => changeDay(day => addDays(day, 7))}><ChevronRight size={18} /></button>
                </div>
                <button type="button" className="planner-button calendar-today" onClick={() => changeDay(today)}>Today</button>
                <details ref={agenda} className="calendar-agenda" onToggle={event => {
                  if (event.currentTarget.open) setAgendaRequested(true)
                }} onKeyDown={event => {
                  if (event.key !== 'Escape' || !event.currentTarget.open) return
                  event.currentTarget.open = false
                  event.currentTarget.querySelector('summary')?.focus()
                }}>
                  <summary className="planner-button"><ListTodo size={16} /> Open tasks</summary>
                  {taskPanel}
                </details>
              </div>
            </header>
            {calendar.error && <LoadError error={calendar.error} retry={calendar.retry} />}
            <div className="planner-week-content">
              <WeekCalendar week={week} clock={clock} selectedDay={displayedDay} occurrences={occurrences} activeKey={activeKey} direction={direction}
                onSelect={changeDay} onOpen={openOccurrence} onAdd={day => showEditor({ kind: 'event', day })} />
              {calendar.loading && !calendar.data && <LoadingStatus><span>Loading week…</span></LoadingStatus>}
            </div>
          </section>
          {active?.kind === 'event' && <CalendarDetails key={occurrenceKey(active)} title={active.item.title}
            subtitle={`${detailDateFormat.format(asDate(active.day))} · ${occurrenceTime(active)}`}
            path={`/planner/lessons/event/${active.item.id}`}
            onClose={closeDetails} onEdit={() => showEditor(active)} />}
          {active?.kind === 'schedule' && <ClassDetails key={occurrenceKey(active)} occurrence={active} onClose={closeDetails} onEdit={() => {
            closeDetails()
            showEditor(active)
          }} />}
          {activeTask && <CalendarDetails key={`task-${activeTask.id}`} title={activeTask.title}
            subtitle={activeTask.due_date ? `Due ${detailDateFormat.format(asDate(activeTask.due_date))}` : 'No deadline'}
            description={activeTask.notes} path={`/planner/lessons/task/${activeTask.id}`} onClose={closeDetails}
            onEdit={() => {
              closeDetails()
              showEditor({ kind: 'task', day: activeTask.due_date ?? displayedDay, item: activeTask })
            }} complete={{
              done: activeTask.completed, busy: pendingTask !== null || tasks.loading,
              status: taskStatus(activeTask), error: taskError,
              toggle: () => void changeTask(activeTask, 'completion', { completed: !activeTask.completed }),
            }} />}
        </div>
      ) : <>
        {tasks.error && <LoadError error={tasks.error} retry={tasks.retry} />}
        {taskError && <p className="planner-error" role="alert">{taskError}</p>}
        {tasks.loading && !tasks.data && <LoadingStatus>Loading tasks…</LoadingStatus>}
        {tasks.data && <TaskBoard tasks={tasks.data} today={today} weekEnd={addDays(today, 6)} formatDate={shortDate}
          busy={tasks.loading || pendingTask !== null}
          onAdd={initialStatus => setEditor({ kind: 'task', day: today, initialStatus })}
          onEdit={item => setEditor({ kind: 'task', day: item.due_date ?? today, item })}
          onMove={(task, status) => void changeTask(task, 'status', { status })} />}
      </>}
      {scheduleOpen && <ScheduleList today={today} revision={revision} onClose={() => setScheduleOpen(false)}
        onAdd={() => openScheduleEditor()} onEdit={openScheduleEditor} />}
      {editor && <ItemEditor edit={editor} onClose={() => setEditor(null)} onSaved={saved} />}
    </section>
  )
}

function PlannerAgendaEntry({ occurrence, onOpen, showDate = false }: {
  occurrence: Occurrence; onOpen: (occurrence: Occurrence) => void; showDate?: boolean
}) {
  const timed = occurrence.kind === 'task' ? undefined : occurrence.item
  const clock = timed?.start_time ? formatTime(toMinutes(timed.start_time)) : occurrence.kind === 'task' ? 'Due' : 'All day'
  const minutes = timed?.start_time && timed.end_time ? toMinutes(timed.end_time) - toMinutes(timed.start_time) : 0
  const duration = [minutes >= 60 ? `${Math.floor(minutes / 60)}h` : '', minutes % 60 ? `${minutes % 60}m` : ''].filter(Boolean).join(' ')
  const label = occurrence.kind === 'schedule' ? 'Class' : occurrence.kind === 'event' ? 'Event' : 'Task'
  const detail = occurrence.kind === 'schedule' ? `${occurrence.item.class_name} · ${occurrenceTime(occurrence)}`
    : occurrence.kind === 'event' ? occurrenceTime(occurrence)
    : taskColumns.find(column => column.status === taskStatus(occurrence.item))?.label

  return (
    <li>
      <button type="button" className="planner-agenda-entry" aria-haspopup="dialog" onClick={() => onOpen(occurrence)}>
        <span className="planner-agenda-time">
          <strong>{showDate ? shortDate(occurrence.day) : clock}</strong>
          {(showDate || duration) && <small>{showDate ? clock : duration}</small>}
        </span>
        <span className="planner-agenda-card" data-planner-color={occurrenceColor(occurrence)}>
          <span className="planner-agenda-label">{label}</span>
          <strong>{occurrence.item.title}</strong>
          {detail && <small>{detail}</small>}
        </span>
      </button>
    </li>
  )
}

function PreviewTaskDetails({ task, onClose, onEdit }: { task: Task; onClose: () => void; onEdit: () => void }) {
  const status = taskColumns.find(column => column.status === taskStatus(task))?.label
  const priority = taskPriorities.find(option => option.value === (task.priority ?? 'normal'))?.label

  return (
    <Modal title={task.title} description="Task details" onClose={onClose}
      footer={<button type="button" className="button secondary" onClick={onEdit}>Edit task</button>}>
      <dl className="planner-task-details">
        <div><dt>Status</dt><dd>{status}</dd></div>
        <div><dt>Due date</dt><dd>{task.due_date ? <time dateTime={task.due_date}>{detailDateFormat.format(asDate(task.due_date))}</time> : 'No deadline'}</dd></div>
        <div><dt>Priority</dt><dd>{priority}</dd></div>
        {task.notes && <div className="planner-task-details-note"><dt>Description</dt><dd>{task.notes}</dd></div>}
      </dl>
    </Modal>
  )
}

export function PlannerPreview() {
  const [today] = useState(() => manilaClock().day)
  const [taskDetails, setTaskDetails] = useState<Extract<Occurrence, { kind: 'task' }>>()
  const [classDetails, setClassDetails] = useState<ClassOccurrence>()
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [revision, setRevision] = useState(0)
  const { calendar, displayedDay, week, direction, selectDay } = useCalendarWeek(today, revision)
  const overview = usePlannerData<Overview>('/planner/overview', revision)
  const tasks = overview.data?.tasks ?? []
  const loadingTasks = overview.loading && !overview.data
  const openTaskIds = new Set(tasks.map(task => task.id))
  const occurrences = calendar.latest?.data ?? []
  const dayEntries = occurrences.filter(entry => entry.day === displayedDay)
  const agendaEntries = dayEntries.filter(entry => entry.kind !== 'task' || !openTaskIds.has(entry.item.id))
  const next = !dayEntries.length && displayedDay === today ? overview.data?.upcoming.find(entry => entry.day > today) : undefined

  function moveWeek(direction: 'previous' | 'next') {
    selectDay(day => addDays(day, direction === 'previous' ? -7 : 7))
  }

  function openEntry(occurrence: Occurrence) {
    if (occurrence.kind === 'task') setTaskDetails(occurrence)
    else if (occurrence.kind === 'schedule') setClassDetails(occurrence)
    else setEditor(occurrence)
  }

  return (
    <section className="panel planner-preview" aria-labelledby="planner-preview-title">
      <header className="panel-heading"><h2 id="planner-preview-title">My Calendar</h2></header>
      <div className="planner-preview-week" role="group" aria-label="Planner week">
        <button type="button" className="planner-preview-week-arrow" aria-label="Previous planner week"
          onClick={() => moveWeek('previous')}><ChevronLeft size={16} aria-hidden="true" /></button>
        <div key={week[0]} className="planner-preview-days" role="group" aria-label="Choose a planner day" data-week-motion={direction}>
          {week.map(day => {
            const count = occurrences.filter(entry => entry.day === day).length
            return (
              <button type="button" key={day} aria-pressed={day === displayedDay} aria-current={day === today ? 'date' : undefined}
                aria-label={`${fullDateFormat.format(asDate(day))}${count ? `, ${count} ${count === 1 ? 'entry' : 'entries'}` : ''}`}
                onClick={() => selectDay(day)}>
                <span>{shortWeekdayFormat.format(asDate(day))}</span>
                <strong>{Number(day.slice(8))}</strong>
              </button>
            )
          })}
        </div>
        <button type="button" className="planner-preview-week-arrow" aria-label="Next planner week"
          onClick={() => moveWeek('next')}><ChevronRight size={16} aria-hidden="true" /></button>
      </div>
      <div className="planner-preview-sections">
        {(overview.error || loadingTasks || tasks.length > 0) && <div className="planner-preview-tasks">
          {tasks.length > 0 && <h3>Open tasks</h3>}
          {overview.error ? <LoadError error={overview.error} retry={overview.retry} /> : loadingTasks ? (
            <LoadingStatus>Loading tasks…</LoadingStatus>
          ) : (
            <ul className="planner-agenda">
              {tasks.map(task => {
                const overdue = Boolean(task.due_date && task.due_date < today)
                return (
                  <li key={task.id}>
                    <button type="button" className="planner-agenda-card planner-preview-task" data-planner-color={task.color ?? 'lavender'}
                      aria-haspopup="dialog" onClick={() => openEntry({ kind: 'task', item: task, day: task.due_date ?? displayedDay })}>
                      <span className="planner-preview-task-meta">
                        <span className="planner-agenda-label" data-overdue={overdue}>{overdue ? 'Overdue' : taskColumns.find(column => column.status === taskStatus(task))?.label}</span>
                        <small className="planner-preview-due">{task.due_date ? `Due ${shortDate(task.due_date)}` : 'No deadline'}</small>
                      </span>
                      <strong>{task.title}</strong>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>}
        <div className="planner-preview-day">
          <h3 className="sr-only" aria-live="polite">{displayedDay === today ? 'Today · ' : ''}{detailDateFormat.format(asDate(displayedDay))}</h3>
          {calendar.error && <LoadError error={calendar.error} retry={calendar.retry} />}
          {(calendar.loading && !calendar.latest) || loadingTasks ? (
            <LoadingStatus className="planner-preview-no-schedule">Loading schedule…</LoadingStatus>
          ) : agendaEntries.length ? (
            <ul className="planner-agenda">{agendaEntries.map(occurrence => <PlannerAgendaEntry key={occurrenceKey(occurrence)} occurrence={occurrence} onOpen={openEntry} />)}</ul>
          ) : !dayEntries.length && (calendar.latest || !calendar.error) && <>
            <p className="planner-preview-empty planner-preview-no-schedule">Nothing scheduled for this day.</p>
            {next && <ul className="planner-agenda" aria-label="Next on your calendar"><PlannerAgendaEntry occurrence={next} onOpen={openEntry} showDate /></ul>}
          </>}
        </div>
      </div>
      {taskDetails && <PreviewTaskDetails task={taskDetails.item} onClose={() => setTaskDetails(undefined)} onEdit={() => {
        setEditor(taskDetails)
        setTaskDetails(undefined)
      }} />}
      {classDetails && <ClassDetails modal occurrence={classDetails} onClose={() => setClassDetails(undefined)} onEdit={() => {
        setEditor(classDetails)
        setClassDetails(undefined)
      }} />}
      {editor && <ItemEditor edit={editor} onClose={() => setEditor(null)} onSaved={day => {
        setEditor(null)
        if (day) selectDay(day)
        setRevision(value => value + 1)
      }} />}
    </section>
  )
}
