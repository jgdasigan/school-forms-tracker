import { useEffect, useRef, useState, type ReactNode } from 'react'
import { api } from './api'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import type { Year } from './Records'
import type { StaffDirectoryEntry } from './staffDirectoryData'
import { useRemote } from './useRemote'

type Section = StaffDirectoryEntry['sections'][number] & { adviser_id: StaffDirectoryEntry['id'] | null }
type AssignmentEdit = { kind: 'replace' | 'remove'; sectionId: number }

const sectionLabel = (section: Section) => `Grade ${section.grade_level} – ${section.name}`

function SectionDataStatus({ sectionId }: { sectionId: number }) {
  const { data, busy, error, refresh } = useRemote<{ has_records: boolean }>(`/sections/${sectionId}/students?summary=true`)

  if (error) return <small className="rr-help">
    Could not check student data. <button className="rr-inline-link" type="button" onClick={refresh}>Retry</button>
  </small>
  if (busy && !data) return <small className="rr-help">Checking student data…</small>
  return <small className="rr-help">
    {data?.has_records === false ? 'No masterlist or student records yet.'
      : data?.has_records ? 'Student records available.' : 'Student data status unavailable.'}
  </small>
}

export function StaffAssignmentsDialog({ person, years, preferredYearId, yearStatus, onClose, onChange }: {
  person: StaffDirectoryEntry; years: Year[]; preferredYearId?: number; yearStatus?: ReactNode; onClose: () => void; onChange: () => void
}) {
  const [selectedYearId, setSelectedYearId] = useState(preferredYearId)
  const [edit, setEdit] = useState<AssignmentEdit>()
  const [sectionId, setSectionId] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<{ success: boolean; message: string }>()
  const inFlight = useRef(false)
  const editorHeading = useRef<HTMLHeadingElement>(null)
  const year = years.find(item => item.id === selectedYearId) ?? years.find(item => item.active) ?? years[0]
  const sections = useRemote<Section[]>(year ? `/sections?year_id=${year.id}` : undefined)
  const assigned = (sections.data ?? []).filter(section => String(section.adviser_id) === String(person.id))
  const available = (sections.data ?? []).filter(section => section.adviser_id == null)
  const original = assigned.find(section => section.id === edit?.sectionId)
  const replacement = available.find(section => String(section.id) === sectionId)
  const removing = original && edit?.kind === 'remove'
  const disabled = saving || sections.busy || Boolean(sections.error)

  useEffect(() => {
    if (edit) editorHeading.current?.focus()
  }, [edit])

  function resetEdit() {
    setEdit(undefined)
    setSectionId('')
  }

  function beginEdit(kind: AssignmentEdit['kind'], section: Section) {
    setEdit({ kind, sectionId: section.id })
    setSectionId('')
    setNotice(undefined)
  }

  async function saveAssignment() {
    const target = removing ? original : replacement
    if (!target || disabled || inFlight.current) return
    inFlight.current = true
    setSaving(true)
    setNotice(undefined)
    try {
      await api(`/sections/${target.id}/adviser`, {
        method: 'PUT',
        body: JSON.stringify({
          adviser_id: removing ? null : person.id,
          expected_adviser_id: target.adviser_id,
          ...(!removing && original ? { replace_section_id: original.id } : {}),
        }),
      })
      setNotice({ success: true, message: removing ? 'Assignment removed.' : original ? 'Assignment updated.' : 'Section assigned.' })
      resetEdit()
    } catch (error) {
      setNotice({ success: false, message: error instanceof Error ? error.message : 'Could not save the assignment.' })
    } finally {
      sections.refresh()
      onChange()
      setSaving(false)
      inFlight.current = false
    }
  }

  return <Modal title="Assign grade level & section" description={`Manage assignments for ${person.name}.`}
    wide busy={saving} onClose={onClose}
    footer={dismiss => <button className="button secondary" type="button" disabled={saving} onClick={dismiss}>Done</button>}>
    <div className="rr-setup-modal-body">
      {year ? <Dropdown label="School year" value={year.id} disabled={saving}
        options={years.map(item => ({ value: item.id, label: item.name }))}
        onChange={value => {
          setSelectedYearId(Number(value))
          setNotice(undefined)
          resetEdit()
        }} /> : yearStatus ?? <p className="rr-setup-empty rr-help" role="status">No school years are available.</p>}
      {notice && <p className={`notice ${notice.success ? 'success' : 'error'}`} role={notice.success ? 'status' : 'alert'}>{notice.message}</p>}
      {sections.error && <div className="rr-retry">
        <p className="notice error" role="alert">{sections.error}</p>
        <button className="rr-button rr-button--secondary" type="button" onClick={sections.refresh}>Retry</button>
      </div>}
      {sections.busy && !sections.data && <LoadingStatus>Loading sections…</LoadingStatus>}
      {sections.data && !sections.error && <>
        <section className="rr-setup-section">
          <h3>Current assignments</h3>
          {assigned.length ? <ul className="rr-setup-list rr-staff-assignment-list">
            {assigned.map(section => <li key={section.id}>
              <div className="rr-setup-field">
                <strong>{sectionLabel(section)}</strong>
                <SectionDataStatus sectionId={section.id} />
              </div>
              <div className="rr-staff-assignment-actions">
                <button className="rr-button rr-button--link" type="button" disabled={disabled || !available.length}
                  aria-label={`Edit assignment for ${sectionLabel(section)}`} onClick={() => beginEdit('replace', section)}>Edit</button>
                <button className="rr-button rr-button--link rr-staff-danger" type="button" disabled={disabled}
                  aria-label={`Remove assignment for ${sectionLabel(section)}`} onClick={() => beginEdit('remove', section)}>Remove</button>
              </div>
            </li>)}
          </ul> : <p className="rr-help">No sections assigned for this school year.</p>}
        </section>
        <section className="rr-setup-section">
          <h3 ref={editorHeading} tabIndex={-1}>{removing ? 'Remove assignment' : original ? 'Replace assignment' : 'Add an assignment'}</h3>
          {removing ? <p>Remove {sectionLabel(original)} from {person.name}? The section and its student records will be kept.</p>
            : <>
              {original && <p className="rr-help">Replacing {sectionLabel(original)}. Student records stay with their original section.</p>}
              <Dropdown label="Grade level & section" value={replacement?.id ?? ''} disabled={disabled || !available.length}
                placeholder={available.length ? 'Select an unassigned section' : 'No unassigned sections'}
                options={available.map(section => ({ value: section.id, label: sectionLabel(section) }))}
                onChange={setSectionId} />
              {replacement && <SectionDataStatus sectionId={replacement.id} />}
            </>}
          <div className="rr-staff-assignment-actions rr-staff-assignment-actions--end">
            {original && <button className="rr-button rr-button--secondary" type="button" disabled={saving} onClick={resetEdit}>Cancel</button>}
            <button type="button" className={removing ? 'rr-button rr-button--link rr-staff-danger' : 'rr-button rr-button--link'}
              disabled={disabled || (!removing && !replacement)} onClick={() => void saveAssignment()}>
              {saving ? 'Saving…' : removing ? 'Remove assignment' : original ? 'Save replacement' : 'Assign section'}
            </button>
          </div>
        </section>
      </>}
    </div>
  </Modal>
}
