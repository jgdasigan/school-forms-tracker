import { useState } from 'react'
import { CalendarDays, CheckCircle2, Circle, CircleDot, Flag, GripVertical, LayoutGrid, List, Pencil, Plus, Search, Timer } from 'lucide-react'
import { Dropdown } from './components/Pickers'
import './task-board.css'

export const taskColumns = [
  { status: 'not_started', label: 'Not Started', icon: Circle },
  { status: 'in_progress', label: 'In Progress', icon: Timer },
  { status: 'in_review', label: 'In Review', icon: CircleDot },
  { status: 'completed', label: 'Completed', icon: CheckCircle2 },
] as const

export const taskPriorities = [
  { value: 'low', label: 'Low' },
  { value: 'normal', label: 'Normal' },
  { value: 'high', label: 'High' },
  { value: 'urgent', label: 'Urgent' },
] as const

export type TaskStatus = typeof taskColumns[number]['status']
export type TaskPriority = typeof taskPriorities[number]['value']
export type Task = {
  id: number
  title: string
  notes: string
  due_date: string | null
  completed: boolean
  show_on_calendar: boolean
  color?: string
  status?: TaskStatus
  priority?: TaskPriority
}

export function taskStatus(task: Task): TaskStatus {
  return task.status ?? (task.completed ? 'completed' : 'not_started')
}

type DeadlineFilter = '' | 'overdue' | 'week' | 'undated'

export function TaskBoard({ tasks, today, weekEnd, formatDate, busy, onAdd, onEdit, onMove }: {
  tasks: Task[]
  today: string
  weekEnd: string
  formatDate: (date: string) => string
  busy: boolean
  onAdd: (status: TaskStatus) => void
  onEdit: (task: Task) => void
  onMove: (task: Task, status: TaskStatus) => void
}) {
  const [layout, setLayout] = useState<'board' | 'list'>('board')
  const [search, setSearch] = useState('')
  const [priority, setPriority] = useState<TaskPriority | ''>('')
  const [deadline, setDeadline] = useState<DeadlineFilter>('')
  const [dragged, setDragged] = useState<number | null>(null)
  const [target, setTarget] = useState<TaskStatus | null>(null)
  const query = search.trim().toLowerCase()
  const filtered = Boolean(query || priority || deadline)
  const visible = tasks.filter(task => {
    if (query && !task.title.toLowerCase().includes(query) && !task.notes.toLowerCase().includes(query)) return false
    if (priority && (task.priority ?? 'normal') !== priority) return false
    if (deadline === 'undated') return !task.due_date
    if (deadline === 'overdue') return !task.completed && !!task.due_date && task.due_date < today
    if (deadline === 'week') return !!task.due_date && task.due_date >= today && task.due_date <= weekEnd
    return true
  })

  function stopDragging() {
    setDragged(null)
    setTarget(null)
  }

  function card(task: Task) {
    const status = taskStatus(task)
    const level = task.priority ?? 'normal'
    const overdue = !task.completed && !!task.due_date && task.due_date < today
    const descriptionId = task.notes ? `task-board-notes-${task.id}` : undefined
    return (
      <li key={task.id}>
        <button type="button" className="task-card" aria-label={`Edit task: ${task.title}`}
          aria-describedby={descriptionId}
          aria-disabled={busy} data-dragging={dragged === task.id} draggable={layout === 'board' && !busy}
          onDragStart={event => {
            event.dataTransfer.effectAllowed = 'move'
            event.dataTransfer.setData('text/plain', String(task.id))
            setDragged(task.id)
          }}
          onDragEnd={stopDragging} onClick={() => { if (!busy) onEdit(task) }}>
          <span className="task-card-top">
            <span className="task-card-tools">
              {layout === 'board' && <GripVertical size={13} className="task-card-grip" aria-hidden="true" />}
              <span className="task-priority" data-priority={level}><Flag size={11} aria-hidden="true" />
                {taskPriorities.find(option => option.value === level)?.label} priority
              </span>
            </span>
            <Pencil size={14} className="task-card-edit" aria-hidden="true" />
          </span>
          <span className="task-card-body">
            <strong>{task.title}</strong>
            {descriptionId && <span className="task-card-notes" id={descriptionId}>{task.notes}</span>}
          </span>
          {(task.due_date || layout === 'list') && <span className="task-card-meta">
            {task.due_date && <span className="task-deadline" data-overdue={overdue}>
              <CalendarDays size={13} aria-hidden="true" />{overdue ? 'Overdue · ' : 'Due '}{formatDate(task.due_date)}
            </span>}
            {layout === 'list' && <span className="task-stage-label" data-stage={status}>
              {taskColumns.find(column => column.status === status)?.label}
            </span>}
          </span>}
        </button>
      </li>
    )
  }

  return (
    <div className="task-board">
      <div className="task-board-toolbar">
        <div className="task-board-switch" role="group" aria-label="Task layout">
          <button type="button" className="planner-button" aria-pressed={layout === 'board'} onClick={() => setLayout('board')}><LayoutGrid size={15} /> Board</button>
          <button type="button" className="planner-button" aria-pressed={layout === 'list'} onClick={() => setLayout('list')}><List size={16} /> List</button>
        </div>
        <label className="search-field">
          <Search size={16} aria-hidden="true" />
          <input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="Search tasks" aria-label="Search tasks" />
        </label>
        <div className="task-board-filters">
          <Dropdown aria-label="Filter by deadline" value={deadline} onChange={value => setDeadline(value as DeadlineFilter)}
            options={[
              { value: '', label: 'All deadlines' }, { value: 'overdue', label: 'Overdue' },
              { value: 'week', label: 'Next 7 days' }, { value: 'undated', label: 'No deadline' },
            ]} />
          <Dropdown aria-label="Filter by priority" value={priority} onChange={value => setPriority(value as TaskPriority | '')}
            options={[{ value: '', label: 'All priorities' }, ...taskPriorities]} />
        </div>
      </div>
      {layout === 'list' ? (
        <section className="panel task-list-panel" aria-label="Task list">
          {visible.length ? <ul className="task-cards">{visible.map(card)}</ul>
            : <div className="empty-state" role="status"><p>{filtered ? 'No matching tasks.' : 'No tasks yet.'}</p></div>}
        </section>
      ) : (
        <div className="task-columns">
          {taskColumns.map(({ status, label, icon: Icon }) => {
            const cards = visible.filter(task => taskStatus(task) === status)
            return (
              <section key={status} className="task-column" data-stage={status} data-drop-target={target === status}
                aria-label={label}
                onDragOver={event => {
                  if (dragged === null || busy) return
                  event.preventDefault()
                  event.dataTransfer.dropEffect = 'move'
                  setTarget(status)
                }}
                onDragLeave={event => {
                  if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setTarget(null)
                }}
                onDrop={event => {
                  if (dragged === null || busy) return
                  event.preventDefault()
                  const task = tasks.find(item => item.id === dragged)
                  stopDragging()
                  if (task && taskStatus(task) !== status) onMove(task, status)
                }}>
                <header className="task-column-header">
                  <Icon size={16} aria-hidden="true" />
                  <h3>{label}</h3>
                  <span className="task-column-count">{cards.length}</span>
                </header>
                <div className="task-column-body">
                  {cards.length ? <ul className="task-cards">{cards.map(card)}</ul>
                    : <div className="task-column-empty"><p>{filtered ? 'No matching tasks' : `No tasks yet`}</p></div>}
                </div>
                <footer className="task-column-footer">
                  <button type="button" className="planner-button" aria-label={`Add task to ${label}`} onClick={() => onAdd(status)}>
                    <Plus size={15} aria-hidden="true" /> Add task
                  </button>
                </footer>
              </section>
            )
          })}
        </div>
      )}
    </div>
  )
}
