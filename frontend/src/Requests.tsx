import { lazy, Suspense, useEffect, useId, useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowRight, CheckCircle2, ClipboardList, Eye, FileText, Plus, Search } from 'lucide-react'
import { api, apiBlob } from './api'
import { FilePreviewModal } from './components/FilePreviewModal'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import { sf10ReviewTarget } from './sf10Review'

const Sf10ReviewDialog = lazy(() => import('./Records').then(module => ({ default: module.Sf10ReviewDialog })))

const requestStatuses = ['Pending', 'Processing', 'Ready for Release', 'Released', 'On Hold'] as const
type Status = typeof requestStatuses[number]
type Receipt = { ticket: string; status: Status }
export type RequestItem = Receipt & {
  id: number; lrn: string; full_name: string; level_requested: string; last_school_year: string
  purpose: string; receiving_school: string; source: string; created_at: string
  released_at: string | null; releasing_staff: string | null; recipient: string | null
}
type EventItem = { status: Status; created_at: string; staff_name: string | null }
type ReleaseEntry = { id: number; released_at: string; releasing_staff: string | null; recipient: string | null }
const nextStatuses: Record<Status, Status[]> = {
  Pending: ['Processing', 'On Hold'],
  Processing: ['Ready for Release', 'On Hold'],
  'Ready for Release': ['Released', 'On Hold'],
  Released: [],
  'On Hold': ['Processing'],
}

export function StatusPill({ status }: { status: Status }) {
  return <span className={`status-pill status-${status.toLowerCase().replaceAll(' ', '-')}`}>{status}</span>
}

function localDate(value: string) {
  const timestamp = /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}Z`
  return new Intl.DateTimeFormat('en-PH', {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Manila',
  }).format(new Date(timestamp))
}

export function ReleaseAudit() {
  const [page, setPage] = useState(0)
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ page: number; attempt: number; rows?: ReleaseEntry[]; error?: string }>()
  const pageSize = 20
  const current = result?.page === page && result.attempt === attempt ? result : undefined
  const rows = current?.rows

  useEffect(() => {
    const request = new AbortController()
    void api<ReleaseEntry[]>(`/release-audit?offset=${page * pageSize}&limit=${pageSize + 1}`, { signal: request.signal })
      .then(rows => { if (!request.signal.aborted) setResult({ page, attempt, rows }) })
      .catch(error => {
        if (!request.signal.aborted) setResult({ page, attempt, error: (error as Error).message })
      })
    return () => request.abort()
  }, [page, attempt])

  return (
    <section className="panel request-queue" aria-label="SF10 release audit">
      {!current ? <div className="empty-state" role="status"><p>Loading release log…</p></div>
        : current.error ? <div className="notice error" role="alert">{current.error}
          <button type="button" className="button text" onClick={() => setAttempt(value => value + 1)}>Retry</button>
        </div>
        : rows?.length ? <div className="release-audit-scroll">
          <table className="release-audit-table">
            <thead><tr><th scope="col">Release date</th><th scope="col">Releasing staff member</th><th scope="col">Recipient</th></tr></thead>
            <tbody>{rows.slice(0, pageSize).map(entry => <tr key={entry.id}>
              <td><time dateTime={entry.released_at}>{localDate(entry.released_at)}</time></td>
              <td>{entry.releasing_staff ?? '—'}</td><td>{entry.recipient ?? '—'}</td>
            </tr>)}</tbody>
          </table>
        </div> : <div className="empty-state" role="status">
          <ClipboardList size={26} aria-hidden="true" /><h3>No SF10 releases yet</h3>
          <p>Release details appear here automatically when a request is marked Released.</p>
        </div>}
      {(page > 0 || (rows?.length ?? 0) > pageSize) && <div className="pagination">
        <button type="button" className="button secondary" disabled={!page || !current} onClick={() => setPage(value => value - 1)}>Previous</button>
        <span>Page {page + 1}</span>
        <button type="button" className="button secondary" disabled={(rows?.length ?? 0) <= pageSize} onClick={() => setPage(value => value + 1)}>Next</button>
      </div>}
    </section>
  )
}

export function IntakeForm({ staff = false, onCreated, onSubmittingChange, onReceiptChange, formId }: {
  staff?: boolean
  onCreated?: (item: RequestItem) => void
  onSubmittingChange?: (busy: boolean) => void
  onReceiptChange?: (visible: boolean) => void
  formId?: string
}) {
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const data = Object.fromEntries(new FormData(event.currentTarget).entries())
    setBusy(true)
    onSubmittingChange?.(true)
    setError('')
    try {
      const options = { method: 'POST', body: JSON.stringify({ ...data, level_requested: 'JHS' }) }
      if (staff) {
        const request = await api<RequestItem>('/requests', options)
        onCreated?.(request)
      } else {
        setReceipt(await api<Receipt>('/public/requests', options))
        onReceiptChange?.(true)
      }
    } catch (issue) {
      setError((issue as Error).message)
    } finally {
      setBusy(false)
      onSubmittingChange?.(false)
    }
  }

  if (receipt) return (
    <div className="receipt" role="status">
      <CheckCircle2 size={32} />
      <h2>Request received</h2>
      <p>Save this reference number and provide it to the administrator when following up.</p>
      <strong>{receipt.ticket}</strong>
      <button className="button secondary" onClick={() => { setReceipt(null); onReceiptChange?.(false) }}>Submit another request</button>
    </div>
  )

  return (
    <form id={formId} className="intake-form" onSubmit={submit}>
      <label className="full-field">Learner’s full name<input name="full_name" maxLength={160} autoComplete="name" required /></label>
      <label>Learner Reference Number<input name="lrn" inputMode="numeric" pattern="[0-9]{12}" maxLength={12} placeholder="12 digits" required /></label>
      <label>Last school year attended<input name="last_school_year" pattern="[0-9]{4}-[0-9]{4}" placeholder="2025-2026" maxLength={9} required /></label>
      <label>Level requested<input value="Junior High School (JHS)" disabled /></label>
      <label>Receiving school<input name="receiving_school" maxLength={160} required /></label>
      {staff && <Dropdown className="full-field" label="Request source" name="source" defaultValue="Walk-in" disabled={busy}
        options={[{ value: 'Walk-in', label: 'Walk-in' }, { value: 'Letter', label: 'Letter' }]} />}
      <label className="full-field">Purpose<textarea name="purpose" rows={3} maxLength={500} required /></label>
      {error && <p className="notice error full-field" role="alert">{error}</p>}
      {!formId && <button className="button primary full-field" disabled={busy} aria-busy={busy}>{busy ? 'Submitting…' : staff ? 'Log request' : 'Submit request'} <ArrowRight size={16} /></button>}
    </form>
  )
}

function RequestIntakeDialog({ staff = false, onClose, onCreated }: {
  staff?: boolean
  onClose: () => void
  onCreated?: (item: RequestItem) => void
}) {
  const [busy, setBusy] = useState(false)
  const [submitted, setSubmitted] = useState(false)
  const formId = useId()
  return (
    <Modal title={staff ? 'Log an SF10 request' : 'Request an SF10'}
      description={staff ? 'Record a walk-in or letter request in the release queue.' : 'Submit a request for a Junior High School permanent academic record.'}
      onClose={onClose} busy={busy} wide
      footer={dismiss => <>
        <button type="button" className={`button ${submitted ? 'primary' : 'secondary'}`} disabled={busy} onClick={dismiss}>
          {submitted ? 'Done' : 'Cancel'}
        </button>
        {!submitted && <button type="submit" form={formId} className="button primary" disabled={busy} aria-busy={busy}>
          {busy ? 'Submitting…' : staff ? 'Log request' : 'Submit request'} <ArrowRight size={16} aria-hidden="true" />
        </button>}
      </>}>
      <IntakeForm staff={staff} onCreated={onCreated} onSubmittingChange={setBusy}
        onReceiptChange={setSubmitted} formId={formId} />
    </Modal>
  )
}

function Ticket({ item, onBack, onUpdate }: { item: RequestItem; onBack: () => void; onUpdate: (item: RequestItem) => void }) {
  const [error, setError] = useState('')
  const [history, setHistory] = useState<EventItem[]>([])
  const [target, setTarget] = useState<Status | ''>('')
  const [recipient, setRecipient] = useState('')
  const [busy, setBusy] = useState(false)
  const [sf10Review, setSf10Review] = useState<{ enrollmentId?: number }>()
  const [preview, setPreview] = useState<{ blob: Blob }>()
  useEffect(() => {
    const controller = new AbortController()
    api<EventItem[]>(`/requests/${item.id}/history`, { signal: controller.signal }).then(setHistory).catch((issue: Error) => {
      if (!controller.signal.aborted) setError(issue.message)
    })
    return () => controller.abort()
  }, [item.id, item.status])

  async function run(action: () => Promise<void>) {
    setError('')
    setBusy(true)
    try { await action() } catch (issue) { setError((issue as Error).message) } finally { setBusy(false) }
  }

  async function openPdfPreview() {
    const blob = await apiBlob(`/requests/${item.id}/pdf`)
    setPreview({ blob })
  }

  function previewTicket() {
    void run(async () => {
      try {
        await openPdfPreview()
      } catch (issue) {
        const review = sf10ReviewTarget(issue)
        if (!review) throw issue
        setSf10Review(review)
      }
    })
  }

  function update(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!target) return
    void run(async () => {
      const result = await api<RequestItem>(`/requests/${item.id}`, {
        method: 'PATCH', body: JSON.stringify({ status: target, ...(target === 'Released' ? { recipient } : {}) }),
      })
      setTarget('')
      setRecipient('')
      onUpdate(result)
    })
  }

  return (
    <section className="panel ticket">
      <button className="button text" onClick={onBack}><ArrowLeft size={16} /> Back to queue</button>
      <div className="panel-heading">
        <div><p className="eyebrow">{item.ticket}</p><h2>{item.full_name}</h2></div>
        <StatusPill status={item.status} />
      </div>
      <dl className="ticket-details">
        <div><dt>LRN</dt><dd>{item.lrn}</dd></div>
        <div><dt>Level / last school year</dt><dd>{item.level_requested} · {item.last_school_year}</dd></div>
        <div><dt>Receiving school</dt><dd>{item.receiving_school}</dd></div>
        <div><dt>Intake</dt><dd>{item.source} · {localDate(item.created_at)}</dd></div>
        <div className="full-field"><dt>Purpose</dt><dd>{item.purpose}</dd></div>
      </dl>
      <button className="button secondary" type="button" aria-haspopup="dialog" disabled={busy} onClick={previewTicket}>
        <Eye size={16} aria-hidden="true" /> Preview SF10 PDF
      </button>
      {sf10Review && <Suspense fallback={<p className="muted" role="status">Opening grade review…</p>}>
        <Sf10ReviewDialog enrollmentId={sf10Review.enrollmentId} learnerName={item.full_name}
          onClose={() => setSf10Review(undefined)} openPdfPreview={openPdfPreview} />
      </Suspense>}
      {preview && <FilePreviewModal title="SF10 preview" name={`SF10-${item.ticket}.pdf`}
        mime="application/pdf" file={preview} onClose={() => setPreview(undefined)} />}
      {nextStatuses[item.status].length > 0 && (
        <form className="ticket-update" onSubmit={update}>
          <Dropdown label="Move request to" value={target} onChange={value => setTarget(value as Status | '')}
            placeholder="Select a status" required disabled={busy}
            options={nextStatuses[item.status].map(status => ({ value: status, label: status }))} />
          {target === 'Released' && <label>Recipient<input value={recipient} onChange={(event) => setRecipient(event.target.value)} maxLength={160} required /></label>}
          <button className="button primary" disabled={!target || busy}>Update status</button>
        </form>
      )}
      {item.released_at && <p className="notice success">Released {localDate(item.released_at)} by {item.releasing_staff} to {item.recipient}.</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      <h3>Activity</h3>
      <ul className="ticket-history">{history.map((event, index) => <li key={`${event.created_at}-${index}`}>
        <StatusPill status={event.status} /><span>{localDate(event.created_at)} · {event.staff_name ?? 'Online intake'}</span>
      </li>)}</ul>
    </section>
  )
}

export function Requests() {
  const [rows, setRows] = useState<RequestItem[]>([])
  const [filter, setFilter] = useState<Status | ''>('')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<RequestItem | null>(null)
  const [adding, setAdding] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const pageSize = 20
  const query = search.trim()

  useEffect(() => {
    if (selected) return
    const controller = new AbortController()
    const params = new URLSearchParams({ offset: String(page * pageSize), limit: String(pageSize + 1), q: query })
    if (filter) params.set('status', filter)
    setLoading(true)
    setError('')
    const timer = window.setTimeout(async () => {
      try {
        const items = await api<RequestItem[]>(`/requests?${params}`, { signal: controller.signal })
        if (!controller.signal.aborted) setRows(items)
      } catch (issue) {
        if (!controller.signal.aborted) setError((issue as Error).message)
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }, query ? 250 : 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [selected, filter, page, query, revision])

  if (selected) return <Ticket key={selected.id} item={selected} onBack={() => setSelected(null)} onUpdate={setSelected} />

  const filtered = Boolean(query || filter)
  return (
    <section className="panel request-queue" aria-label="Release queue">
      <div className="panel-heading">
        <div><h2>Release queue</h2><p>Review and fulfill online, walk-in, and letter requests.</p></div>
        <button className="button primary" type="button" aria-haspopup="dialog" onClick={() => setAdding(true)}><Plus size={17} /> Log request</button>
      </div>
      <div className="queue-controls">
        <label className="search-field"><Search size={16} aria-hidden="true" />
          <input type="search" value={search} onChange={(event) => { setSearch(event.target.value); setPage(0) }}
            maxLength={160} placeholder="Name, LRN or ticket" aria-label="Find a release request" />
        </label>
        <Dropdown aria-label="Filter by status" value={filter} onChange={value => { setPage(0); setFilter(value as Status | '') }}
          options={[{ value: '', label: 'All statuses' }, ...requestStatuses.map(status => ({ value: status, label: status }))]} />
      </div>
      {loading ? <div className="empty-state" role="status"><p>Loading requests…</p></div> : error ? (
        <div className="notice error" role="alert">{error} <button className="button text" onClick={() => setRevision((value) => value + 1)}>Retry</button></div>
      ) : rows.length === 0 ? (
        <div className="empty-state" role="status">
          <ClipboardList size={26} aria-hidden="true" />
          <h3>{filtered ? 'No matching requests' : 'No requests yet'}</h3>
          <p>{filtered ? 'Try another search or status.' : 'New requests will appear here as soon as they are submitted.'}</p>
        </div>
      ) : (
        <div className="queue-list">{rows.slice(0, pageSize).map((item) => (
          <button className="queue-row" key={item.id} onClick={() => setSelected(item)}>
            <span className="tile-icon lavender"><FileText size={17} /></span>
            <span className="queue-title"><strong>{item.full_name}</strong><small>{item.ticket} · {item.source}</small></span>
            <StatusPill status={item.status} /><ArrowRight size={16} />
          </button>
        ))}</div>
      )}
      {(page > 0 || rows.length > pageSize) && <div className="pagination">
        <button className="button secondary" disabled={page === 0 || loading} onClick={() => setPage((value) => value - 1)}>Previous</button>
        <span>Page {page + 1}</span>
        <button className="button secondary" disabled={rows.length <= pageSize || loading} onClick={() => setPage((value) => value + 1)}>Next</button>
      </div>}
      {adding && <RequestIntakeDialog staff onClose={() => setAdding(false)}
        onCreated={(item) => { setAdding(false); setSelected(item) }} />}
    </section>
  )
}
