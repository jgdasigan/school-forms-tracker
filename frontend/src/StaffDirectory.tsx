import { lazy, Suspense, useRef, useState } from 'react'
import { CheckCircle2, CircleAlert, Ellipsis, Search, UserRoundPlus } from 'lucide-react'
import { Button, Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { ApiError, api, type User } from './api'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import type { Year } from './Records'
import { StaffAssignmentsDialog } from './StaffAssignmentsDialog'
import { filterStaffDirectory, groupStaffSections, invitationSentMessage, type StaffDirectoryEntry } from './staffDirectoryData'
import { useRemote, type RemoteResource } from './useRemote'
import './records.css'

const AdviserAccountDialog = lazy(() => import('./Records').then(module => ({ default: module.AdviserAccountDialog })))

const gradeOptions = [
  { value: 'all', label: 'All grade levels' },
  ...[7, 8, 9, 10].map(grade => ({ value: String(grade), label: `Grade ${grade}` })),
  { value: 'unassigned', label: 'Unassigned' },
]

function StaffAssignmentCells({ person }: { person: StaffDirectoryEntry }) {
  const [selectedGrade, setSelectedGrade] = useState<number>()
  const [selectedSection, setSelectedSection] = useState<string>()
  const grades = groupStaffSections(person.sections)
  const assignment = grades.find(({ gradeLevel }) => gradeLevel === selectedGrade) ?? grades[0]
  if (!assignment) return <><td>—</td><td>Unassigned</td></>

  const { gradeLevel, sectionNames } = assignment
  const sectionName = selectedSection && sectionNames.includes(selectedSection) ? selectedSection : sectionNames[0]

  return <>
    <td>{grades.length > 1 ? <Dropdown compact
      aria-label={`View grade level for ${person.name}`}
      value={gradeLevel} options={grades.map(grade => ({ value: grade.gradeLevel, label: `Grade ${grade.gradeLevel}` }))}
      onChange={value => {
        setSelectedGrade(Number(value))
        setSelectedSection(undefined)
      }} />
      : `Grade ${gradeLevel}`}</td>
    <td>{sectionNames.length > 1 ? <Dropdown compact
      aria-label={`View Grade ${gradeLevel} section for ${person.name}`}
      value={sectionName} options={sectionNames.map(name => ({ value: name, label: name }))}
      onChange={setSelectedSection} />
      : sectionName}</td>
  </>
}

export function StaffDirectory({ schoolYears, currentUserId }: { schoolYears: RemoteResource<Year[]>; currentUserId: User['id'] }) {
  const directory = useRemote<StaffDirectoryEntry[]>('/staff/directory')
  const years = schoolYears.data ?? []
  const [query, setQuery] = useState('')
  const [grade, setGrade] = useState('all')
  const [selectedYearId, setSelectedYearId] = useState<number>()
  const [pendingId, setPendingId] = useState<StaffDirectoryEntry['id']>()
  const [notice, setNotice] = useState<{ success: boolean; message: string }>()
  const [deleteTarget, setDeleteTarget] = useState<StaffDirectoryEntry>()
  const [assignmentTarget, setAssignmentTarget] = useState<StaffDirectoryEntry>()
  const [addingAdviser, setAddingAdviser] = useState(false)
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
  const yearStatus = schoolYears.error ? <div className="rr-retry">
    <p className="notice error" role="alert">{schoolYears.error}</p>
    <button className="rr-button rr-button--secondary" type="button" onClick={schoolYears.refresh}>Retry</button>
  </div> : schoolYears.busy && !schoolYears.data ? <LoadingStatus>Loading school years…</LoadingStatus> : null

  return <section className="rr-page" aria-labelledby="staff-directory-title">
    <div className="panel rr-panel">
      <header className="panel-heading rr-staff-heading">
        <div>
          <h2 id="staff-directory-title">Grade Level Advisers</h2>
          <p>Find staff by academic year, grade, or section and manage their accounts.</p>
        </div>
        <button className="rr-button rr-staff-add" type="button" aria-haspopup="dialog" disabled={pendingId !== undefined}
          onClick={() => setAddingAdviser(true)}>
          <UserRoundPlus size={16} aria-hidden="true" /> Add adviser account
        </button>
      </header>
      <div className="rr-staff-filters">
        <label className="picker-field rr-staff-search">
          <span className="rr-search">
            <Search size={16} aria-hidden="true" />
            <input type="search" aria-label="Search staff" value={query} onChange={event => setQuery(event.target.value)} placeholder="Name, email, or section" />
          </span>
        </label>
        <Dropdown className="rr-staff-grade" aria-label="Grade level" value={grade} onChange={setGrade}
          options={yearId === undefined ? gradeOptions : gradeOptions.filter(option => option.value !== 'unassigned')} />
        <Dropdown className="rr-staff-year" aria-label="Academic year" value={yearId ?? 'all'} disabled={!years.length}
          options={[{ value: 'all', label: 'All academic years' }, ...years.map(year => ({ value: year.id, label: year.name }))]}
          onChange={value => {
            setSelectedYearId(value === 'all' ? undefined : Number(value))
            if (value !== 'all' && grade === 'unassigned') setGrade('all')
          }} />
      </div>
      {directory.error && <div className="rr-retry">
        <p className="notice error" role="alert">{directory.error}</p>
        <button type="button" className="rr-button rr-button--secondary" onClick={directory.refresh}>Retry</button>
      </div>}
      {!deleteTarget && noticeContent}
      {!directory.data && directory.busy ? <LoadingStatus>Loading advisers…</LoadingStatus> : directory.data && (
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
                <StaffAssignmentCells key={`${yearId ?? 'all'}:${grade}`} person={person} />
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
                        if (action === 'assign') setAssignmentTarget(person)
                        if (action === 'resend') void runAction(person, 'resend')
                        if (action === 'delete' && !isCurrentUser(person)) {
                          setNotice(undefined)
                          setDeleteTarget(person)
                        }
                      }}>
                        <MenuItem id="assign" className="picker-option">Assign grade level &amp; section</MenuItem>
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
        {directory.data.length ? 'No advisers match these filters.' : 'No advisers accounts found.'}
      </p>}
      {addingAdviser && <Suspense fallback={<LoadingStatus>Loading account form…</LoadingStatus>}>
        <AdviserAccountDialog years={years} preferredYearId={yearId} yearStatus={yearStatus} onClose={() => setAddingAdviser(false)}
          onStaffChange={directory.refresh} />
      </Suspense>}
      {assignmentTarget && <StaffAssignmentsDialog person={assignmentTarget} years={years} preferredYearId={yearId} yearStatus={yearStatus}
        onChange={directory.refresh} onClose={() => setAssignmentTarget(undefined)} />}
      {deleteTarget && <Modal title="Delete staff account?"
        description={`Delete ${deleteTarget.name} (${deleteTarget.email}) and remove their section assignments? Student records and audit history will be kept.`}
        descriptionPlacement="body"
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
