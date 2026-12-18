import { useRef, useState } from 'react'
import { CheckCircle2, CircleAlert, Ellipsis, Search } from 'lucide-react'
import { Button, Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { ApiError, api, type User } from './api'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import type { Year } from './Records'
import { filterStaffDirectory, invitationSentMessage, type StaffDirectoryEntry } from './staffDirectoryData'
import { useRemote } from './useRemote'
import './records.css'

const gradeOptions = [
  { value: 'all', label: 'All grade levels' },
  ...[7, 8, 9, 10].map(grade => ({ value: String(grade), label: `Grade ${grade}` })),
  { value: 'unassigned', label: 'Unassigned' },
]

export function StaffDirectory({ years, currentUserId }: { years: Year[]; currentUserId: User['id'] }) {
  const directory = useRemote<StaffDirectoryEntry[]>('/staff/directory')
  const [query, setQuery] = useState('')
  const [grade, setGrade] = useState('all')
  const [selectedYearId, setSelectedYearId] = useState<number>()
  const [pendingId, setPendingId] = useState<StaffDirectoryEntry['id']>()
  const [notice, setNotice] = useState<{ success: boolean; message: string }>()
  const [deleteTarget, setDeleteTarget] = useState<StaffDirectoryEntry>()
  const inFlight = useRef(false)
  const yearId = years.some(year => year.id === selectedYearId) ? selectedYearId : undefined
  const results = filterStaffDirectory(directory.data ?? [], query, grade, yearId)
  const isCurrentUser = (person: StaffDirectoryEntry) => String(person.id) === String(currentUserId)

  async function runAction(person: StaffDirectoryEntry, action: 'resend' | 'delete') {
    const deleting = action === 'delete'
    if (inFlight.current || (deleting ? isCurrentUser(person) : !person.can_resend)) return
    inFlight.current = true
    setPendingId(person.id)
    setNotice(undefined)
    try {
      const id = encodeURIComponent(String(person.id))
      if (deleting) {
        await api(`/staff/${id}`, { method: 'DELETE' })
        setDeleteTarget(undefined)
        directory.refresh()
      } else {
        await api(`/staff/invitations/${id}/resend`, { method: 'POST' })
      }
      setNotice({ success: true, message: deleting ? 'Staff account deleted.' : invitationSentMessage })
    } catch (error) {
      setNotice({ success: false, message: error instanceof Error ? error.message : 'Couldn’t complete the account action.' })
      if (error instanceof ApiError && [404, 409, 502].includes(error.status)) {
        if (deleting && error.status === 404) setDeleteTarget(undefined)
        directory.refresh()
      }
    } finally {
      setPendingId(undefined)
      inFlight.current = false
    }
  }

  const noticeContent = notice && <div className={`rr-notice rr-notice--${notice.success ? 'success' : 'error'}`} role={notice.success ? 'status' : 'alert'}>
    {notice.success ? <CheckCircle2 size={18} aria-hidden="true" /> : <CircleAlert size={18} aria-hidden="true" />}
    <strong>{notice.message}</strong>
  </div>

  return <section className="rr-page" aria-labelledby="staff-directory-title">
    <div className="panel rr-panel">
      <header className="panel-heading rr-staff-heading">
        <div>
          <h2 id="staff-directory-title">Grade Level Advisers</h2>
          <p>Find staff by academic year, grade, or section and manage their accounts.</p>
        </div>
        <Dropdown className="rr-staff-year" aria-label="Academic year" value={yearId ?? 'all'} disabled={!years.length}
          options={[{ value: 'all', label: 'All academic years' }, ...years.map(year => ({ value: year.id, label: year.name }))]}
          onChange={value => {
            setSelectedYearId(value === 'all' ? undefined : Number(value))
            if (value !== 'all' && grade === 'unassigned') setGrade('all')
          }} />
      </header>
      <div className="rr-staff-filters">
        <label className="picker-field">
          <span className="rr-search">
            <Search size={16} aria-hidden="true" />
            <input type="search" aria-label="Search staff" value={query} onChange={event => setQuery(event.target.value)} placeholder="Name, email, or section" />
          </span>
        </label>
        <Dropdown aria-label="Grade level" value={grade} onChange={setGrade}
          options={yearId === undefined ? gradeOptions : gradeOptions.filter(option => option.value !== 'unassigned')} />
      </div>
      {directory.error && <div className="rr-retry">
        <p className="notice error" role="alert">{directory.error}</p>
        <button type="button" className="rr-button rr-button--secondary" onClick={directory.refresh}>Retry</button>
      </div>}
      {!deleteTarget && noticeContent}
      {!directory.data && directory.busy ? <LoadingStatus>Loading staff…</LoadingStatus> : directory.data && (
        <div className="rr-table-scroll" tabIndex={0} role="region" aria-label="Staff assignments and invitations">
          <table className="rr-table rr-staff-table">
            <thead>
              <tr>
                <th scope="col">Adviser name</th>
                <th scope="col">Email</th>
                <th scope="col">Grade level</th>
                <th scope="col">Section</th>
                <th scope="col">Status</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {results.map((person, index) => <tr key={person.id}>
                <th scope="row"><span className="rr-staff-name">
                  {person.name}{person.role === 'registrar' && <span className="rr-badge">Admin</span>}
                </span></th>
                <td>{person.email}</td>
                <td>{person.sections.length ? [...new Set(person.sections.map(section => section.grade_level))]
                  .sort((a, b) => a - b).map(level => `Grade ${level}`).join(', ') : '—'}</td>
                <td>{person.sections.length ? <ul>
                  {[...new Set(person.sections.map(section => section.name))].map(name => <li key={name}>{name}</li>)}
                </ul> : 'Unassigned'}</td>
                <td><span className={`rr-badge ${person.status === 'active' ? 'rr-staff-active' : 'rr-badge--orange'}`}>
                  {person.status === 'active' ? 'Active' : 'Pending'}
                </span></td>
                <td>
                  <MenuTrigger>
                    <Button className="icon-button rr-staff-actions" aria-label={`Actions for ${person.name}`}
                      isDisabled={directory.busy || pendingId !== undefined} aria-busy={pendingId === person.id}>
                      <Ellipsis size={19} aria-hidden="true" />
                    </Button>
                    <Popover className="picker-popover" placement={index === results.length - 1 ? 'top end' : 'bottom end'} shouldFlip>
                      <Menu className="picker-list" onAction={action => {
                        if (action === 'resend') void runAction(person, 'resend')
                        if (action === 'delete' && !isCurrentUser(person)) {
                          setNotice(undefined)
                          setDeleteTarget(person)
                        }
                      }}>
                        <MenuItem id="resend" className="picker-option" isDisabled={!person.can_resend}>Resend activation email</MenuItem>
                        <MenuItem id="delete" className="picker-option rr-staff-danger" isDisabled={isCurrentUser(person)}>Delete account</MenuItem>
                      </Menu>
                    </Popover>
                  </MenuTrigger>
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
      )}
      {directory.data && !results.length && <p className="rr-staff-empty" role="status">
        {directory.data.length ? 'No staff match these filters.' : 'No staff accounts found.'}
      </p>}
      {deleteTarget && <Modal title="Delete staff account?"
        description={`Delete ${deleteTarget.name} (${deleteTarget.email}) and remove their section assignments? Student records and audit history will be kept.`}
        onClose={() => setDeleteTarget(undefined)} busy={pendingId !== undefined} footer={dismiss => <>
          <button type="button" className="button secondary" onClick={dismiss} disabled={pendingId !== undefined} autoFocus>Cancel</button>
          <button type="button" className="button secondary rr-staff-danger" disabled={pendingId !== undefined}
            onClick={() => void runAction(deleteTarget, 'delete')}>
            {pendingId === undefined ? 'Delete account' : 'Deleting…'}
          </button>
        </>}>
        {noticeContent}
      </Modal>}
    </div>
  </section>
}
