import { lazy, Suspense, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ArrowRight, ArrowUpRight, Check, ClipboardList, Copy, Download, Eye, FileText, Plus, Search, X } from 'lucide-react'
import { api, apiBlob, ApiError, cachedStaffRead, download, refreshStaffRead } from './api'
import type { DateRange } from './components/DateTimePickers'
import { FilePreview, FilePreviewModal } from './components/FilePreviewModal'
import { LearnerMatchIndicator } from './components/LearnerMatchIndicator'
import { LoadingStatus } from './components/LoadingStatus'
import { Modal } from './components/Modal'
import { Dropdown } from './components/Pickers'
import { sf10ReviewTarget } from './sf10Review'
import { useRemote } from './useRemote'

const Sf10ReviewDialog = lazy(() => import('./Records').then(module => ({ default: module.Sf10ReviewDialog })))
const AuditDateRangePicker = lazy(() => import('./components/DateTimePickers').then(module => ({ default: module.DateRangePicker })))

const reviewStages = ['Pending', 'Processing'] as const
const releaseStages = [...reviewStages, 'Ready for Release', 'Released'] as const
const rejectedStages = [...reviewStages, 'Rejected'] as const
const requestStatuses = [...releaseStages, 'On Hold', 'Rejected'] as const
type Status = typeof requestStatuses[number]
type Receipt = { ticket: string; status: Status }
type RequestProgress = Receipt & { created_at: string; released_at: string | null }
type RequestStatusResult = RequestProgress & {
  lrn_last_four: string; masked_requester_name: string | null
  last_updated_at: string; pdf_available: boolean
}
export type RequestItem = RequestProgress & {
  id: number; lrn: string; full_name: string; level_requested: string; last_school_year: string
  purpose: string; receiving_school: string; requester_name: string | null; source: string
  releasing_staff: string | null; recipient: string | null; last_updated_at?: string | null
  allowed_statuses?: Status[]
}
type EventItem = { id: number; status: Status; created_at: string; staff_name: string | null; description: string | null }
type HistoryAction =
  | { mode: 'move'; initialStatus: Status }
  | { mode: 'edit' | 'delete'; entry: EventItem }
type ReleaseEntry = {
  id: number; ticket: string; released_at: string; releasing_staff: string | null
  recipient: string | null; recipient_contact: string | null; pdf_available: boolean
}
type ReleaseDelivery = { access_code: string }
const nextStatus: Partial<Record<Status, Status>> = {
  Pending: 'Processing',
  Processing: 'Ready for Release',
  'Ready for Release': 'Released',
  'On Hold': 'Processing',
}

export function StatusPill({ status }: { status: Status }) {
  return <span className={`status-pill status-${status.toLowerCase().replaceAll(' ', '-')}`}>{status}</span>
}

const requestDateTimeFormat = new Intl.DateTimeFormat('en-PH', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Manila',
})

function localDate(value: string) {
  const timestamp = /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}Z`
  return requestDateTimeFormat.format(new Date(timestamp))
}

function RequestRowMetadata({ item }: { item: RequestItem }) {
  const lastUpdated = item.last_updated_at ?? item.released_at ?? (item.status === 'Pending' ? item.created_at : null)
  return <span className="queue-row-metadata">
    <span><span className="sr-only">Request type: </span>{item.source} Request</span>
    <span>Submitted <time dateTime={item.created_at}>{localDate(item.created_at)}</time></span>
    <span>Last updated {lastUpdated ? <time dateTime={lastUpdated}>{localDate(lastUpdated)}</time> : '—'}</span>
  </span>
}

export function ReleaseAudit({ revision = 0, requestDetailsOpen = false, onOpenTicket }: {
  revision?: number; requestDetailsOpen?: boolean; onOpenTicket?: (id: number, trigger: HTMLButtonElement) => void
} = {}) {
  const headingId = useId()
  const [page, setPage] = useState(0)
  const [attempt, setAttempt] = useState(0)
  const [search, setSearch] = useState('')
  const [range, setRange] = useState<DateRange | null>(null)
  const [result, setResult] = useState<{ path: string; attempt: number; revision: number; rows?: ReleaseEntry[]; error?: string }>()
  const [timeline, setTimeline] = useState<ReleaseEntry>()
  const [preview, setPreview] = useState<ReleaseEntry>()
  const embedded = Boolean(onOpenTicket)
  const compact = embedded && requestDetailsOpen
  const pageSize = 20
  const query = search.trim()
  const params = new URLSearchParams({ offset: String(page * pageSize), limit: String(pageSize + 1) })
  if (query) params.set('q', query)
  if (range) {
    params.set('start', range.start)
    params.set('end', range.end)
  }
  const path = `/release-audit?${params}`
  const current = result?.path === path && result.attempt === attempt && result.revision === revision ? result : undefined
  const cached = cachedStaffRead<ReleaseEntry[]>(path)
  const rows = current?.rows ?? cached?.data

  useEffect(() => {
    const request = new AbortController()
    const timer = window.setTimeout(() => {
      void api<ReleaseEntry[]>(path, { signal: request.signal })
        .then(rows => { if (!request.signal.aborted) setResult({ path, attempt, revision, rows }) })
        .catch(error => {
          if (!request.signal.aborted) setResult({ path, attempt, revision, error: (error as Error).message })
        })
    }, query && !cachedStaffRead(path)?.fresh ? 250 : 0)
    return () => { window.clearTimeout(timer); request.abort() }
  }, [path, query, attempt, revision])

  return (
    <section className={`panel request-queue${embedded ? ' released-requests' : ''}`} aria-labelledby={headingId}>
      <header className="panel-heading release-audit-heading">
        <div>
          <h2 id={headingId}>{embedded ? 'Released requests' : 'Reports & Audit'}</h2>
          {!embedded && <p>Review completed SF10 releases, check who released and received each record, and open the released PDF when available.</p>}
        </div>
      </header>
      {!embedded && <div className="release-audit-controls">
        <label className="search-field"><Search size={16} aria-hidden="true" />
          <input type="search" value={search} maxLength={160} placeholder="Reference, staff, or recipient"
            aria-label="Search release records" onChange={event => { setSearch(event.target.value); setPage(0) }} />
        </label>
        <Suspense fallback={<LoadingStatus className="loading-status--compact">Loading date filter…</LoadingStatus>}>
          <AuditDateRangePicker label="Release date range" value={range} onChange={value => { setRange(value); setPage(0) }} />
        </Suspense>
        {range && <button type="button" className="button text" onClick={() => { setRange(null); setPage(0) }}>Clear dates</button>}
      </div>}
      {current?.error ? <div className="notice error" role="alert">{current.error}
          <button type="button" className="button text" onClick={() => { refreshStaffRead(path); setAttempt(value => value + 1) }}>Retry</button>
        </div>
        : !rows ? <LoadingStatus>Loading release log…</LoadingStatus>
        : rows.length ? <div className="release-audit-scroll">
          <table className="release-audit-table" data-compact={compact || undefined}>
            <thead><tr>{embedded && <th scope="col">Queue #</th>}<th scope="col" hidden={compact}>Reference</th><th scope="col">Release date</th>
              <th scope="col">Releasing staff member</th><th scope="col">Recipient</th>
              {embedded ? <th scope="col" hidden={compact}>Status</th> : <th scope="col">Recipient contact</th>}
              <th scope="col" hidden={compact}>Released file</th></tr></thead>
            <tbody>{rows.slice(0, pageSize).map(entry => <tr key={entry.id}>
              {embedded && <td className="queue-number">{entry.id}</td>}
              <td hidden={compact}>{onOpenTicket ? <button type="button" className="ticket-link" aria-label={`Open request ${entry.ticket}`}
                onClick={event => onOpenTicket(entry.id, event.currentTarget)}><span>{entry.ticket}</span></button>
                : <button type="button" className="ticket-link" aria-haspopup="dialog"
                  aria-label={`View request timeline for ${entry.ticket}`} onClick={() => setTimeline(entry)}>
                  <span>{entry.ticket}</span>
                </button>}</td>
              <td><time dateTime={entry.released_at}>{localDate(entry.released_at)}</time></td>
              <td>{entry.releasing_staff ?? '—'}</td><td>{entry.recipient ?? '—'}</td>
              {embedded ? <td hidden={compact}><StatusPill status="Released" /></td> : <td className="release-contact">{entry.recipient_contact ?? '—'}</td>}
              <td hidden={compact}>{entry.pdf_available ? <button type="button" className="ticket-link" aria-haspopup="dialog"
                aria-label={`View PDF for ${entry.ticket}`} onClick={() => setPreview(entry)}>
                <span>View PDF</span> <ArrowUpRight size={14} aria-hidden="true" />
              </button> : '—'}</td>
            </tr>)}</tbody>
          </table>
        </div> : <div className="empty-state" role="status">
          <ClipboardList size={26} aria-hidden="true" /><h3>{query || range ? 'No matching releases' : 'No releases yet'}</h3>
          <p>{query || range ? 'Try another search or date range.' : 'Release details appear here automatically when a request is marked Released.'}</p>
        </div>}
      {(page > 0 || (rows?.length ?? 0) > pageSize) && <div className="pagination">
        <button type="button" className="button secondary" disabled={!page || !rows} onClick={() => setPage(value => value - 1)}>Previous</button>
        <span>Page {page + 1}</span>
        <button type="button" className="button secondary" disabled={(rows?.length ?? 0) <= pageSize} onClick={() => setPage(value => value + 1)}>Next</button>
      </div>}
      {timeline && <ReleaseAuditTimeline key={timeline.id} entry={timeline} onClose={() => setTimeline(undefined)}
        onDeliveryPublished={() => setResult(current => current?.rows ? {
          ...current, rows: current.rows.map(row => row.id === timeline.id ? { ...row, pdf_available: true } : row),
        } : current)} />}
      {preview && <ReleaseAuditPreview entry={preview} onClose={() => setPreview(undefined)} />}
    </section>
  )
}

function TicketTimelineHeading({ ticket }: { ticket: string }) {
  return <h2 className="ticket-dialog-title">Request Timeline <span className="status-pill ticket-reference">{ticket}</span></h2>
}

function ReleaseAuditTimeline({ entry, onClose, onDeliveryPublished }: {
  entry: ReleaseEntry; onClose: () => void; onDeliveryPublished: () => void
}) {
  const [updated, setUpdated] = useState<RequestItem>()
  const { data, error, refresh } = useRemote<RequestItem>(`/requests/${entry.id}`)
  const item = updated ?? data
  if (item) return <Ticket item={item} layout="audit" onClose={onClose} onUpdate={setUpdated} onDeliveryPublished={onDeliveryPublished} />

  return <Modal title={`Request Timeline for ${entry.ticket}`} wide className="ticket-dialog" onClose={onClose}
    headerContent={<TicketTimelineHeading ticket={entry.ticket} />}>
    {error ? <p className="notice error" role="alert">
      {error}{' '}<button className="button text" type="button" onClick={refresh}>Retry</button>
    </p> : <LoadingStatus>Loading request details…</LoadingStatus>}
  </Modal>
}

function ReleaseAuditPreview({ entry, onClose }: { entry: ReleaseEntry; onClose: () => void }) {
  const [result, setResult] = useState<{ file: { blob: Blob }; code: string } | { error: string }>()
  const name = `SF10-${entry.ticket}.pdf`
  const title = 'Released SF10 preview'

  useEffect(() => {
    const request = new AbortController()
    const options = { signal: request.signal }
    void Promise.all([
      apiBlob(`/release-audit/${entry.id}/pdf`, options),
      api<ReleaseDelivery | null>(`/requests/${entry.id}/delivery`, options),
    ]).then(([blob, delivery]) => {
      if (!request.signal.aborted) {
        setResult(delivery ? { file: { blob }, code: delivery.access_code } : { error: 'Download details are no longer available.' })
      }
    }).catch((error: Error) => {
      if (!request.signal.aborted) setResult({ error: error.message })
    })
    return () => request.abort()
  }, [entry.id])

  const ready = result && 'file' in result ? result : undefined
  return <FilePreview name={name} mime="application/pdf" file={ready?.file} loadError={result && 'error' in result ? result.error : undefined}>
    {({ body, footer }) => <Modal title={title} className="attachment-preview-modal" onClose={onClose} footer={footer}
      headerContent={<>
        <div className="release-audit-preview-heading">
          <h2>{title}</h2>
          {ready && <span className="status-pill release-audit-code">Download code: <code>{ready.code}</code></span>}
        </div>
        <p>{name}</p>
      </>}>
      {body}
    </Modal>}
  </FilePreview>
}

function useCopyValue(value: string) {
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')

  async function copyValue() {
    try {
      await navigator.clipboard.writeText(value)
      setCopyState('copied')
    } catch {
      setCopyState('failed')
    }
  }

  return { copyState, copyValue }
}

function IntakeReceipt({ ticket, onReset }: { ticket: string; onReset: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null)
  const { copyState, copyValue } = useCopyValue(ticket)

  useEffect(() => { heading.current?.focus() }, [])

  return (
    <div className="receipt">
      <div className="receipt-header">
        <div className="receipt-heading">
          <svg className="receipt-check" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="10" />
            <path d="m9 12 2 2 4-4" pathLength="1" />
          </svg>
          <h2 ref={heading} tabIndex={-1}>Request received</h2>
        </div>
        <p>Save your reference number to check the status of your request.</p>
      </div>
      <div className="receipt-reference">
        <span>Reference number</span>
        <div className="receipt-reference-value">
          <strong>{ticket}</strong>
          <button type="button" className="receipt-copy" aria-label="Copy reference number"
            title={copyState === 'copied' ? 'Copied' : 'Copy reference number'} onClick={() => void copyValue()}>
            {copyState === 'copied' ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
          </button>
        </div>
      </div>
      <span className="sr-only" role="status">{copyState === 'copied' ? 'Reference number copied.' : ''}</span>
      {copyState === 'failed' && <p role="status">Couldn’t copy automatically. You can select and copy the number above.</p>}
      <button type="button" className="button secondary" onClick={onReset}>Submit another request</button>
    </div>
  )
}

const referencePrefixLength = 3

function makeReferenceLayout(...suffixGroups: number[]) {
  let length = 0
  const slots = [referencePrefixLength, ...suffixGroups].map(size => Array.from({ length: size }, () => length++))
  return { length, slots }
}

const shortReference = makeReferenceLayout(5)
const legacyReference = makeReferenceLayout(7, 7)

function referenceLayout(characters: string) {
  return characters.startsWith('RPD') ? legacyReference : shortReference
}

function referenceCharacters(value: string) {
  const characters = value.replace(/[^A-Z0-9]/gi, '').toUpperCase()
  return characters.slice(0, referenceLayout(characters).length)
}

function RequestTimeline({ status, history = [] }: { status: Status; history?: EventItem[] }) {
  const rejected = status === 'Rejected'
  const stages = rejected ? rejectedStages : releaseStages
  const current = stages.findIndex(stage => stage === status)
  const stageDates = new Map(history.map(event => [event.status, event.created_at]))

  return (
    <ol className="request-timeline" aria-label="SF10 request progress" data-rejected={rejected || undefined}>
      {stages.map((stage, index) => {
        const date = stageDates.get(stage)
        return (
          <li key={stage} aria-current={index === current ? 'step' : undefined}
            data-complete={index < current || undefined} data-received-on-hold={(status === 'On Hold' && index === 0) || undefined}>
            <span className="request-timeline-marker" aria-hidden="true" />
            {stage === 'Rejected' ? <StatusPill status={stage} /> : <span>{stage}</span>}
            {date && <time dateTime={date}>{localDate(date)}</time>}
          </li>
        )
      })}
    </ol>
  )
}

function RequestHistoryTimeline({ history, status, source, onAction }: {
  history: EventItem[]; status: Status; source: string; onAction: (action: HistoryAction) => void
}) {
  return <ol className="ticket-history" aria-label="SF10 request history">
    {history.slice().reverse().map((entry, index) => {
      const current = index === 0 && entry.status === status
      const MarkerIcon = entry.status === 'Rejected' ? X : Check
      return <li key={entry.id ?? `${entry.created_at}-${index}`} aria-current={current ? 'step' : undefined}>
        <span className="ticket-history-marker" aria-hidden="true">
          {current && <MarkerIcon size={12} />}
        </span>
        <div className="ticket-history-entry">
          <div className="ticket-history-heading">
            <strong>{entry.status}</strong>
            {entry.id != null && <span className="ticket-history-actions">
              <button type="button" className="button text" aria-haspopup="dialog" aria-label={`Edit ${entry.status} description`}
                onClick={() => onAction({ mode: 'edit', entry })}>Edit</button>
              {entry.status !== 'Pending' && entry.status !== 'Released' && (
                <button type="button" className="button text ticket-history-delete" aria-haspopup="dialog"
                  aria-label={`Delete ${entry.status} entry`} onClick={() => onAction({ mode: 'delete', entry })}>Delete</button>
              )}
            </span>}
            <time dateTime={entry.created_at}>{localDate(entry.created_at)}</time>
          </div>
          <p>{entry.staff_name ? `Updated by ${entry.staff_name}`
            : entry.status === 'Pending' && source === 'Online' ? 'Submitted online' : 'Staff member not recorded'}</p>
          {entry.description && <p className="ticket-history-description">{entry.description}</p>}
        </div>
      </li>
    })}
  </ol>
}

function ReleasedSf10Download({ ticket }: { ticket: string }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const accessCode = String(new FormData(form).get('access_code') ?? '').trim()
    if (!accessCode) {
      setError('Enter the download code provided by the registrar.')
      return
    }
    setBusy(true)
    setError('')
    try {
      await download('/public/requests/pdf', `SF10-${ticket}.pdf`, {
        method: 'POST', body: JSON.stringify({ ticket, access_code: accessCode }),
      })
      form.reset()
    } catch (issue) {
      setError((issue as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return <form className="request-delivery" onSubmit={submit}>
    <p>Use the download code provided by the registrar to access your record.</p>
    <div className="release-download-controls">
      <input name="access_code" aria-label="Download code" type="password" autoComplete="off" maxLength={64} required disabled={busy} />
      <button type="submit" className="button secondary" disabled={busy} aria-busy={busy}>
        <Download size={16} aria-hidden="true" /> {busy ? 'Downloading…' : 'Download SF10 PDF'}
      </button>
    </div>
    {error && <p className="notice error" role="alert">{error}</p>}
  </form>
}

export function RequestStatusDialog({ onClose }: { onClose: () => void }) {
  const [ticket, setTicket] = useState('')
  const [details, setDetails] = useState<RequestStatusResult>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [returningToLookup, setReturningToLookup] = useState(false)
  const [selection, setSelection] = useState({ start: 0, end: 0 })
  const referenceId = useId()
  const referenceInput = useRef<HTMLInputElement>(null)
  const statusHeading = useRef<HTMLSpanElement>(null)
  const activeLookup = useRef<AbortController | null>(null)
  const layout = referenceLayout(ticket)
  const complete = ticket.length === layout.length

  useEffect(() => {
    const target = details ? statusHeading.current : referenceInput.current
    target?.focus()
  }, [details])
  useEffect(() => () => activeLookup.current?.abort(), [])

  function updateReference(next: string, caret: number) {
    const input = referenceInput.current
    if (input && input.value !== next) input.value = next
    input?.setSelectionRange(caret, caret)
    setSelection({ start: caret, end: caret })
    if (ticket === next) return
    setTicket(next)
    setError('')
  }

  function checkAnotherRequest() {
    updateReference('', 0)
    setDetails(undefined)
    setReturningToLookup(true)
  }

  async function lookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (activeLookup.current || !complete) return
    const controller = new AbortController()
    activeLookup.current = controller
    setBusy(true)
    setError('')
    const reference = `${ticket.slice(0, referencePrefixLength)}-${ticket.slice(referencePrefixLength)}`
    try {
      const result = await api<RequestStatusResult>('/public/requests/status', {
        method: 'POST', body: JSON.stringify({ ticket: reference }), signal: controller.signal,
      })
      if (!controller.signal.aborted) setDetails(result)
    } catch (issue) {
      if (!controller.signal.aborted) setError((issue as Error).message)
    } finally {
      activeLookup.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return (
    <Modal title="Check request status" description={!details ? 'Type or paste the reference number from your SF10 request.' : undefined}
      className="request-status-dialog" onClose={onClose}
      footer={details ? <button type="button" className="request-status-reset" onClick={checkAnotherRequest}>
        Check another request status
      </button> : undefined}>
      {!details && <form className="request-status-form" data-returning={returningToLookup || undefined} onSubmit={lookup}>
        <div className="reference-field">
          <label className="request-status-heading" htmlFor={referenceId}>Reference number</label>
          <div className="reference-controls">
            <div className="reference-entry">
              <input id={referenceId} ref={referenceInput} name="ticket" value={ticket} autoComplete="off"
                autoCapitalize="characters" spellCheck={false} disabled={busy} required onChange={(event) => {
                  const input = event.currentTarget
                  const caret = referenceCharacters(input.value.slice(0, input.selectionStart ?? input.value.length)).length
                  updateReference(referenceCharacters(input.value), caret)
                }} onSelect={(event) => {
                  const { selectionStart, selectionEnd } = event.currentTarget
                  if (selectionStart !== null && selectionEnd !== null) setSelection({ start: selectionStart, end: selectionEnd })
                }} onPaste={(event) => {
                  const pasted = referenceCharacters(event.clipboardData.getData('text'))
                  if (pasted.length !== referenceLayout(pasted).length) return
                  event.preventDefault()
                  updateReference(pasted, pasted.length)
                }} />
              <div className="reference-slots" aria-hidden="true" onClick={(event) => {
                const cell = (event.target as HTMLElement).closest<HTMLElement>('[data-reference-slot]')
                const input = referenceInput.current
                if (!cell || !input || busy) return
                const start = Math.min(Number(cell.dataset.referenceSlot), ticket.length)
                const end = Math.min(start + 1, ticket.length)
                input.focus()
                input.setSelectionRange(start, end)
                setSelection({ start, end })
              }}>
                {layout.slots.map((group, index) => <div className="reference-slot-group" key={group[0]}>
                  {index === 1 && <span className="reference-separator">-</span>}
                  {group.map(slot => <span className="reference-slot" key={slot} data-reference-slot={slot}
                    data-selected={(slot >= selection.start && slot < selection.end) || undefined}
                    data-active={(selection.start === selection.end && slot === Math.min(selection.start, layout.length - 1)) || undefined}>
                    {ticket[slot]}
                  </span>)}
                </div>)}
              </div>
            </div>
            <button type="submit" className="request-status-submit" disabled={busy || !complete}
              aria-busy={busy} aria-label="Check status" title="Check status">
              <ArrowRight size={20} aria-hidden="true" />
            </button>
          </div>
        </div>
        {error && <p className="notice error" role="alert">{error}</p>}
      </form>}
      {busy ? <LoadingStatus>Checking…</LoadingStatus> : details && <div className="request-status-summary" role="status">
        <span ref={statusHeading} className="request-status-heading" tabIndex={-1}>Current status</span>
        {details.status === 'On Hold'
          ? <StatusPill status={details.status} />
          : <span className="sr-only">: {details.status}</span>}
      </div>}
      {details && <>
        <RequestTimeline status={details.status} />
        <section className="request-status-details">
          <h3 className="request-status-heading">Request details</h3>
          <dl className="ticket-details">
            <div>
              <dt>Learner Reference Number (LRN)</dt>
              <dd><span className="sr-only">Ending in </span><span aria-hidden="true">••••••••</span>{details.lrn_last_four}</dd>
            </div>
            <div><dt>Document requested</dt><dd>SF10 (Junior High School)</dd></div>
            <div><dt>Submitted</dt><dd><time dateTime={details.created_at}>{localDate(details.created_at)}</time></dd></div>
            <div><dt>Requester</dt><dd>{details.masked_requester_name ?? 'Not recorded'}</dd></div>
            {details.released_at && <div><dt>Released</dt><dd><time dateTime={details.released_at}>{localDate(details.released_at)}</time></dd></div>}
          </dl>
        </section>
        {details.pdf_available && <ReleasedSf10Download ticket={details.ticket} />}
        <p className="request-status-updated">
          Last updated: <time dateTime={details.last_updated_at}>{localDate(details.last_updated_at)}</time>
        </p>
      </>}
    </Modal>
  )
}

export function IntakeForm({ staff = false, onCreated, onSubmittingChange, formId }: {
  staff?: boolean
  onCreated?: (item: RequestItem) => void
  onSubmittingChange?: (busy: boolean) => void
  formId?: string
}) {
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [lrn, setLrn] = useState('')
  const [lrnMatch, setLrnMatch] = useState<{ lrn: string; matched: boolean }>()
  const [lrnError, setLrnError] = useState('')
  const [emailUpdates, setEmailUpdates] = useState<boolean | null>(null)
  const emailHelpId = useId()
  const lrnErrorId = useId()
  const lrnInput = useRef<HTMLInputElement>(null)
  const intakeHeading = useRef<HTMLHeadingElement>(null)
  const startingAnother = useRef(false)
  const matched = lrnMatch?.lrn === lrn ? lrnMatch.matched : undefined
  const lrnFeedback = lrnError || (matched === false ? 'No learner record matches this LRN. Check the number and try again.' : '')
  const lrnIndicator = lrnFeedback ? 'unmatched' : matched ? 'matched' : undefined

  useEffect(() => {
    if (staff) return
    const controller = new AbortController()
    void api<{ email_updates: boolean }>('/public/requests/options', { signal: controller.signal })
      .then(options => { if (!controller.signal.aborted) setEmailUpdates(options.email_updates) })
      .catch(() => { if (!controller.signal.aborted) setEmailUpdates(false) })
    return () => controller.abort()
  }, [staff])

  useEffect(() => {
    if (receipt || !/^[0-9]{12}$/.test(lrn)) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void api<{ matched: boolean }>('/public/requests/lrn-check', {
        method: 'POST', body: JSON.stringify({ lrn }), signal: controller.signal,
      }).then(({ matched }) => {
        if (!controller.signal.aborted) setLrnMatch({ lrn, matched })
      }).catch(() => {
        // A failed check is not a rejection; submission still validates the LRN.
      })
    }, 300)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [lrn, receipt])

  useEffect(() => {
    if (!receipt && startingAnother.current) {
      startingAnother.current = false
      intakeHeading.current?.focus()
    }
  }, [receipt])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const data = Object.fromEntries(new FormData(event.currentTarget).entries())
    setBusy(true)
    onSubmittingChange?.(true)
    setError('')
    setLrnError('')
    try {
      const options = { method: 'POST', body: JSON.stringify({ ...data, level_requested: 'JHS' }) }
      if (staff) {
        const request = await api<RequestItem>('/requests', options)
        onCreated?.(request)
      } else {
        setReceipt(await api<Receipt>('/public/requests', options))
      }
    } catch (issue) {
      if (issue instanceof ApiError && issue.detail && typeof issue.detail === 'object'
        && 'code' in issue.detail && issue.detail.code === 'sf10_lrn_not_found') {
        setLrnError(issue.message)
        lrnInput.current?.focus()
      } else {
        setError((issue as Error).message)
      }
    } finally {
      setBusy(false)
      onSubmittingChange?.(false)
    }
  }

  if (receipt) return <IntakeReceipt ticket={receipt.ticket} onReset={() => {
    startingAnother.current = true
    setLrn('')
    setLrnMatch(undefined)
    setReceipt(null)
  }} />

  return <>
    {!staff && <>
      <h2 ref={intakeHeading} tabIndex={-1}>Request an SF10</h2>
      <p className="muted">Submit a request for a Junior High School permanent academic record.</p>
    </>}
    <form id={formId} className="intake-form" onSubmit={submit}>
      <div className="full-field">
        <label>Learner Reference Number (LRN)
          <span className="learner-match-input">
            <input ref={lrnInput} name="lrn" value={lrn} inputMode="numeric" pattern="[0-9]{12}" maxLength={12} placeholder="12 digits"
              readOnly={busy} required aria-invalid={Boolean(lrnFeedback)} aria-describedby={lrnFeedback ? lrnErrorId : undefined}
              onChange={event => {
                setLrn(event.target.value)
                setLrnMatch(undefined)
                setLrnError('')
              }} />
            <LearnerMatchIndicator matched={lrnIndicator ? lrnIndicator === 'matched' : undefined} />
          </span>
        </label>
        <span className="sr-only" role="status">{lrnIndicator === 'matched' ? 'Learner record found.' : ''}</span>
        {lrnFeedback && <p id={lrnErrorId} className="notice error" role="alert">{lrnFeedback}</p>}
      </div>
      <label>Last school year attended<input name="last_school_year" pattern="[0-9]{4}-[0-9]{4}" placeholder="2025-2026" maxLength={9} required /></label>
      <label>Level requested<input value="Junior High School (JHS)" disabled /></label>
      <label>Receiving school<input name="receiving_school" maxLength={160} required /></label>
      <label>Requester’s name<input name="requester_name" maxLength={160} autoComplete={staff ? 'off' : 'name'} required /></label>
      {staff && <Dropdown className="full-field" label="Request source" name="source" defaultValue="Walk-in" disabled={busy}
        options={[{ value: 'Walk-in', label: 'Walk-in' }, { value: 'Letter', label: 'Letter' }]} />}
      <label className="full-field">Purpose<textarea className="intake-purpose" name="purpose" rows={3} maxLength={500} required /></label>
      {!staff && <label className="full-field">
        Email address (optional)
        <input name="email" type="email" autoComplete="email" maxLength={254} aria-describedby={emailHelpId} disabled={!emailUpdates} />
        <small id={emailHelpId} className="form-hint">{emailUpdates === false
          ? 'Email updates are currently unavailable. You can still check your status using the reference number.'
          : 'Get an email when the status of your request changes.'}</small>
      </label>}
      {error && <p className="notice error full-field" role="alert">{error}</p>}
      {!formId && <button className="button primary full-field" disabled={busy} aria-busy={busy}>{busy ? 'Submitting…' : staff ? 'Log request' : 'Submit request'} <ArrowRight size={16} /></button>}
    </form>
  </>
}

function RequestIntakeDialog({ onClose, onCreated }: {
  onClose: () => void
  onCreated?: (item: RequestItem) => void
}) {
  const [busy, setBusy] = useState(false)
  const formId = useId()
  return (
    <Modal title="Log an SF10 request"
      description="Record a walk-in or letter request in the release queue."
      onClose={onClose} busy={busy} wide
      footer={dismiss => <>
        <button type="button" className="button secondary" disabled={busy} onClick={dismiss}>Cancel</button>
        <button type="submit" form={formId} className="button primary" disabled={busy} aria-busy={busy}>
          {busy ? 'Submitting…' : 'Log request'} <ArrowRight size={16} aria-hidden="true" />
        </button>
      </>}>
      <IntakeForm staff onCreated={onCreated} onSubmittingChange={setBusy} formId={formId} />
    </Modal>
  )
}

function updateRequestStatus(id: number, status: Status, details?: {
  description?: string; recipient?: string; recipient_contact?: string
}) {
  return api<RequestItem>(`/requests/${id}`, {
    method: 'PATCH', body: JSON.stringify({ status, ...details }),
  })
}

function HistoryActionDialog({ action, allowedStatuses, onSave, onClose }: {
  action: HistoryAction; allowedStatuses: Status[]
  onSave: (status: Status, description: string) => Promise<boolean>; onClose: () => void
}) {
  const [status, setStatus] = useState(action.mode === 'move' ? action.initialStatus : action.entry.status)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const formId = useId()
  const deleting = action.mode === 'delete'
  const options = action.mode === 'move' ? allowedStatuses : [status]

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const description = String(new FormData(event.currentTarget).get('description') ?? '')
    setBusy(true)
    setError('')
    try {
      if (await onSave(status, description)) onClose()
    } catch (issue) {
      setError((issue as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return <Modal title={deleting ? 'Delete timeline entry?' : action.mode === 'edit' ? 'Edit timeline entry' : 'Change request status'}
    onClose={onClose} busy={busy} footer={dismiss => <>
      <button type="button" className="button secondary" onClick={dismiss} disabled={busy}>Cancel</button>
      <button type="submit" className="button primary" form={formId} disabled={busy}>
        {busy ? (deleting ? 'Deleting…' : 'Saving…') : deleting ? 'Delete' : 'Save'}
      </button>
    </>}>
    <form id={formId} className="ticket-history-form" onSubmit={submit}>
      {deleting ? <p>Remove the <strong>{status}</strong> entry from the timeline? If it’s the current status, the request returns to the previous status.</p> : <>
        <Dropdown label="Status" value={status} disabled={busy || action.mode === 'edit'}
          options={options.map(value => ({ value, label: value }))} onChange={value => setStatus(value as Status)} />
        <label>Description (optional)
          <textarea name="description" rows={6} maxLength={1000} disabled={busy}
            defaultValue={action.mode === 'edit' ? action.entry.description ?? '' : ''}
            placeholder="Add context about this status change…" />
        </label>
      </>}
      {error && <p className="notice error" role="alert">{error}</p>}
    </form>
  </Modal>
}

function DownloadCodeField({ code }: { code: string }) {
  const inputId = useId()
  const hintId = `${inputId}-hint`
  const { copyState, copyValue } = useCopyValue(code)

  return <div className="release-code-field">
    {/* <label htmlFor={inputId}>Download code</label> */}
    <div className="release-code-control">
      <input id={inputId} className="release-code" aria-describedby={hintId} readOnly value={code}
        onFocus={event => event.currentTarget.select()} />
      <button type="button" className="release-code-copy" aria-label="Copy download code"
        title={copyState === 'copied' ? 'Copied' : 'Copy download code'} onClick={() => void copyValue()}>
        {copyState === 'copied' ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      </button>
    </div>
    <span className="sr-only" role="status">{copyState === 'copied' ? 'Download code copied.' : ''}</span>
    {copyState === 'failed' && <p role="status">Couldn’t copy automatically. Select and copy the code from the field.</p>}
  </div>
}

function ReleaseRequestDialog({ item, description, onClose, onReleased, onDeliveryPublished }: {
  item: RequestItem; description?: string
  onClose: () => void
  onReleased: (item: RequestItem) => void
  onDeliveryPublished?: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [deliveryResult, setDeliveryResult] = useState<{ delivery: ReleaseDelivery | null } | { error: string }>()
  const [deliveryAttempt, setDeliveryAttempt] = useState(0)
  const formId = useId()
  const recipientHintId = `${formId}-recipient-hint`
  const recipientInput = useRef<HTMLInputElement>(null)
  const releaseSummary = useRef<HTMLParagraphElement>(null)
  const released = item.status === 'Released'

  useEffect(() => {
    if (released) releaseSummary.current?.focus()
    else recipientInput.current?.focus()
  }, [released])

  useEffect(() => {
    if (!released) return
    const controller = new AbortController()
    api<ReleaseDelivery | null>(`/requests/${item.id}/delivery`, { signal: controller.signal }).then(delivery => {
      if (!controller.signal.aborted) setDeliveryResult({ delivery })
    }).catch((issue: Error) => {
      if (!controller.signal.aborted) setDeliveryResult({ error: issue.message })
    })
    return () => controller.abort()
  }, [deliveryAttempt, item.id, released])

  async function save(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try { await action() } catch (issue) {
      setError((issue as Error).message)
    } finally {
      setBusy(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const recipient = String(data.get('recipient') ?? '').trim()
    const recipientContact = String(data.get('recipient_contact') ?? '').trim()
    if (!recipient) {
      setError('Enter the recipient before recording a release.')
      return
    }

    if (!recipientContact) {
      setError('Enter the recipient’s phone number or email address.')
      return
    }

    void save(async () => onReleased(await updateRequestStatus(item.id, 'Released', {
      recipient, recipient_contact: recipientContact, description,
    })))
  }

  function publish() {
    void save(async () => {
      const delivery = await api<ReleaseDelivery>(`/requests/${item.id}/delivery`, { method: 'POST' })
      setDeliveryResult({ delivery })
      onDeliveryPublished?.()
    })
  }

  return <Modal title={released ? 'Download Code' : 'Release SF10'} description={released ? 'Share this download code only with the verified recipient.' : 'Enter the document recipient\'s phone number or email address'} className={released ? 'release-details-dialog' : undefined}
    onClose={onClose} busy={busy} footer={dismiss => released
      ? <button type="button" className="button secondary" onClick={dismiss} disabled={busy}>Done</button>
      : <>
      <button type="button" className="button secondary" disabled={busy} onClick={dismiss}>Cancel</button>
      <button type="submit" form={formId} className="button primary" disabled={busy} aria-busy={busy}>
        {busy ? 'Releasing…' : 'Release SF10'}
      </button>
    </>}>
    {released ? <>
      <section className="request-delivery">
        {/* <h3>Online download</h3> */}
        {!deliveryResult ? <LoadingStatus>Loading download details…</LoadingStatus>
          : 'error' in deliveryResult ? <p className="notice error" role="alert">{deliveryResult.error}{' '}
            <button type="button" className="button text" onClick={() => {
              setDeliveryResult(undefined)
              setDeliveryAttempt(value => value + 1)
            }}>Retry</button>
          </p>
          : deliveryResult.delivery ? <>
            <DownloadCodeField code={deliveryResult.delivery.access_code} />
          </> : <>
            <p>This request was released before online downloads were available.</p>
            <button type="button" className="ticket-link" disabled={busy} aria-busy={busy} onClick={publish}>
              <span>{busy ? 'Publishing…' : 'Publish SF10 PDF'}</span> <ArrowRight size={15} aria-hidden="true" />
            </button>
          </>}
        {error && <p className="notice error" role="alert">{error}</p>}
      </section>
      <p className="notice success release-summary" ref={releaseSummary} tabIndex={-1}>
        {item.released_at
          ? <>Released <time dateTime={item.released_at}>{localDate(item.released_at)}</time> by {item.releasing_staff} to {item.recipient}.</>
          : 'This request has been released.'}
      </p>
    </> : <form id={formId} className="release-confirmation-form" onSubmit={submit}>
      <label>Recipient<input name="recipient" ref={recipientInput} autoComplete="section-recipient name" maxLength={160} required disabled={busy} /></label>
      <label>Recipient contact <input name="recipient_contact" placeholder="Phone number or email address"
        aria-describedby={recipientHintId} autoComplete="off" maxLength={254} required disabled={busy} /></label>
      <small id={recipientHintId} className="form-hint">Enter the document recipient's phone number or email address.</small>
      {error && <p className="notice error" role="alert">{error}</p>}
    </form>}
  </Modal>
}

function Ticket({ item, onClose, onUpdate, onDeliveryPublished, layout = 'summary', updateStatusHref }: {
  item: RequestItem
  onClose: () => void
  onUpdate: (item: RequestItem) => void
  onDeliveryPublished?: () => void
  layout?: 'summary' | 'sidebar' | 'audit'
  updateStatusHref?: string
}) {
  const [error, setError] = useState('')
  const [historyAttempt, setHistoryAttempt] = useState(0)
  const [historyAction, setHistoryAction] = useState<HistoryAction>()
  const [releaseDialog, setReleaseDialog] = useState<{ description?: string }>()
  const [busy, setBusy] = useState(false)
  const [sf10Review, setSf10Review] = useState<{ enrollmentId?: number; requiredSchoolYear?: string }>()
  const [preview, setPreview] = useState<{ blob: Blob }>()
  const previewTrigger = useRef<HTMLButtonElement>(null)
  const statusActionTrigger = useRef<HTMLButtonElement>(null)
  const closeTrigger = useRef<HTMLButtonElement>(null)
  const next = nextStatus[item.status]
  const allowedStatuses = item.allowed_statuses ?? (next ? [next] : [])
  const released = item.status === 'Released'
  const { data: history, error: historyError, refresh: refreshHistory } = useRemote<EventItem[]>(
    `/requests/${item.id}/history`, historyAttempt,
  )

  useEffect(() => {
    if (layout === 'sidebar') closeTrigger.current?.focus({ preventScroll: true })
  }, [layout])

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

  async function prepareRelease(description?: string) {
    try {
      await api<void>(`/requests/${item.id}/release-readiness`)
      setReleaseDialog({ description })
      return true
    } catch (issue) {
      const review = sf10ReviewTarget(issue)
      if (!review) throw issue
      setSf10Review({ ...review, requiredSchoolYear: item.last_school_year })
      return false
    }
  }

  async function saveHistoryAction(action: HistoryAction, status: Status, description: string) {
    if (action.mode === 'move') {
      if (status === 'Released') return prepareRelease(description)
      onUpdate(await updateRequestStatus(item.id, status, { description }))
    } else {
      const path = `/requests/${item.id}/history/${action.entry.id}`
      if (action.mode === 'edit') {
        await api<EventItem>(path, { method: 'PATCH', body: JSON.stringify({ description }) })
      } else {
        onUpdate(await api<RequestItem>(path, { method: 'DELETE' }))
      }
    }
    setHistoryAttempt(value => value + 1)
    return true
  }

  function handleStatusAction() {
    if (busy) return
    if (released) {
      setError('')
      setReleaseDialog({})
    } else if (next) {
      setHistoryAction({ mode: 'move', initialStatus: next })
    }
  }

  const student = <div className="ticket-person">
    <h3>{item.full_name}</h3>
    <StatusPill status={item.status} />
  </div>
  const details = <dl className="ticket-details">
    <div><dt><strong>LRN</strong></dt><dd>{item.lrn}</dd></div>
    <div><dt><strong>Level / last school year</strong></dt><dd>{item.level_requested} · {item.last_school_year}</dd></div>
    <div><dt><strong>Receiving school</strong></dt><dd>{item.receiving_school}</dd></div>
    {item.requester_name && <div><dt><strong>Requester’s name</strong></dt><dd>{item.requester_name}</dd></div>}
    <div className={item.requester_name ? 'full-field' : undefined}><dt><strong>Request details</strong></dt><dd>{item.source} · {localDate(item.created_at)}</dd></div>
    <div className="full-field"><dt><strong>Purpose</strong></dt><dd>{item.purpose}</dd></div>
  </dl>
  const previewButton = <button ref={previewTrigger} className="button secondary" type="button"
    aria-haspopup="dialog" disabled={busy} onClick={previewTicket}>
    <Eye size={16} aria-hidden="true" /> Preview SF10 PDF
  </button>
  const statusAction = next && updateStatusHref
    ? <a className="ticket-link" href={updateStatusHref}>
      <span>Update status</span> <ArrowRight size={15} aria-hidden="true" />
    </a>
    : (next || released) && <button ref={statusActionTrigger} type="button" className="ticket-link" disabled={busy}
      aria-haspopup="dialog" onClick={handleStatusAction}>
      <span>{released ? 'View download details' : next === 'Released' ? 'Release request' : `Move to ${next}`}</span>
      <ArrowRight size={15} aria-hidden="true" />
    </button>
  const historyNotice = historyError && <p className="notice error" role="alert">
    {historyError}{' '}<button className="button text" type="button" onClick={refreshHistory}>Retry</button>
  </p>
  const feedback = <>
    {error && <p className="notice error" role="alert">{error}</p>}
    {historyAction && <HistoryActionDialog action={historyAction}
      allowedStatuses={requestStatuses.filter(status => allowedStatuses.includes(status))}
      onSave={(status, description) => saveHistoryAction(historyAction, status, description)}
      onClose={() => setHistoryAction(undefined)} />}
    {sf10Review && <Suspense fallback={<LoadingStatus>Opening grade review…</LoadingStatus>}>
      <Sf10ReviewDialog enrollmentId={sf10Review.enrollmentId} learnerName={item.full_name}
        requiredSchoolYear={sf10Review.requiredSchoolYear} openPdfPreview={openPdfPreview} onClose={() => {
          setSf10Review(undefined)
          if (sf10Review.requiredSchoolYear && !historyAction) statusActionTrigger.current?.focus({ preventScroll: true })
        }} />
    </Suspense>}
    {preview && <FilePreviewModal title="SF10 preview" name={`SF10-${item.ticket}.pdf`}
      mime="application/pdf" file={preview} onClose={() => {
        setPreview(undefined)
        previewTrigger.current?.focus({ preventScroll: true })
      }} />}
    {releaseDialog && <ReleaseRequestDialog item={item} description={releaseDialog.description} onClose={() => {
      setReleaseDialog(undefined)
      statusActionTrigger.current?.focus({ preventScroll: true })
    }} onReleased={updated => {
      onUpdate(updated)
      setHistoryAttempt(value => value + 1)
    }} onDeliveryPublished={onDeliveryPublished} />}
  </>

  const title = `SF10 request ${item.ticket}`
  const heading = <TicketTimelineHeading ticket={item.ticket} />
  if (layout === 'summary') return <Modal title={title} className="ticket-dialog" wide onClose={onClose}
    headerContent={heading} footer={previewButton}>
    <section className="ticket-student">
      <div className="ticket-student-heading">{student}{statusAction}</div>
      <RequestTimeline status={item.status} history={history} />
      {details}
    </section>
    {historyNotice}
    {feedback}
  </Modal>

  const timelineContent = <>
    <section aria-label="Request details">
      {student}
      {details}
      {statusAction && <div className="ticket-sidebar-action">
        {allowedStatuses.includes('Rejected') && <button type="button" className="ticket-link ticket-reject-link"
          aria-haspopup="dialog" disabled={busy} onClick={() => setHistoryAction({ mode: 'move', initialStatus: 'Rejected' })}>
          <span>Reject request</span>
        </button>}
        {statusAction}
      </div>}
    </section>
    <section className="ticket-history-section" aria-label="Request timeline">
      {historyNotice}
      {history?.length ? <RequestHistoryTimeline history={history} status={item.status} source={item.source} onAction={setHistoryAction} />
        : !historyError && (history ? <p className="muted" role="status">No status updates recorded.</p>
          : <LoadingStatus>Loading request history…</LoadingStatus>)}
    </section>
    {feedback}
  </>

  if (layout === 'audit') return <Modal title={`Request Timeline for ${item.ticket}`} className="ticket-dialog" wide onClose={onClose}
    headerContent={heading} footer={previewButton}>
    {timelineContent}
  </Modal>

  return (
    <aside className="panel ticket-sidebar" aria-label={title} onKeyDown={event => {
      if (event.key !== 'Escape' || event.defaultPrevented || (event.target instanceof Element && event.target.closest('dialog[open]'))) return
      event.stopPropagation()
      onClose()
    }}>
      <header className="modal-header">
        <div className="modal-heading">{heading}</div>
        <button ref={closeTrigger} type="button" className="modal-close" aria-label="Close request details" onClick={onClose}>
          <X size={19} aria-hidden="true" />
        </button>
      </header>
      <div className="modal-body">{timelineContent}</div>
      <footer className="modal-footer">{previewButton}</footer>
    </aside>
  )
}

export function Requests({ dashboard = false, initialQuery = '' }: { dashboard?: boolean; initialQuery?: string }) {
  const navigation = new URLSearchParams(initialQuery)
  const initialPage = Number(navigation.get('page'))
  const initialRequest = Number(navigation.get('request'))
  const [lookupId, setLookupId] = useState(!dashboard && Number.isSafeInteger(initialRequest) && initialRequest > 0 ? initialRequest : null)
  const [result, setResult] = useState<{ path: string; rows: RequestItem[] }>()
  const [filter, setFilter] = useState<Status | ''>('')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(Number.isSafeInteger(initialPage) && initialPage > 0 ? initialPage - 1 : 0)
  const [selected, setSelected] = useState<RequestItem | null>(null)
  const [adding, setAdding] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [releasedRevision, setReleasedRevision] = useState(0)
  const selectedRow = useRef<HTMLButtonElement>(null)
  const releasedTrigger = useRef<HTMLButtonElement>(null)
  const sidebarReturnFocus = useRef<HTMLElement | null>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const selectedId = selected?.id
  const pauseQueue = dashboard && selected !== null
  const sidebarOpen = !dashboard && selected !== null
  const pageSize = 20
  const query = search.trim()
  const params = new URLSearchParams({ offset: String(page * pageSize), limit: String(pageSize + 1), q: query, order: 'oldest' })
  if (!dashboard) params.set('include_released', 'false')
  if (filter) params.set('status', filter)
  const path = `/requests?${params}`
  const cached = cachedStaffRead<RequestItem[]>(path)
  const rows = result?.path === path ? result.rows : cached?.data ?? []
  const lookup = useRemote<RequestItem>(lookupId === null ? undefined : `/requests/${lookupId}`)

  useEffect(() => {
    if (lookup.data) {
      setSelected(lookup.data)
      setLookupId(null)
    }
  }, [lookup.data])

  useEffect(() => {
    if (pauseQueue) return
    const controller = new AbortController()
    setLoading(!cachedStaffRead(path)?.fresh)
    setError('')
    const timer = window.setTimeout(async () => {
      try {
        const items = await api<RequestItem[]>(path, { signal: controller.signal })
        if (controller.signal.aborted) return
        setResult({ path, rows: items })
      } catch (issue) {
        if (!controller.signal.aborted) setError((issue as Error).message)
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }, query && !cachedStaffRead(path)?.fresh ? 250 : 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [pauseQueue, path, query, revision])

  useEffect(() => {
    if (!dashboard && selectedId !== undefined) selectedRow.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [dashboard, selectedId])
  useEffect(() => {
    if (sidebarOpen || !sidebarReturnFocus.current) return
    const target = sidebarReturnFocus.current
    sidebarReturnFocus.current = null
    const focusTarget = target.isConnected ? target : searchInput.current
    focusTarget?.focus({ preventScroll: true })
  }, [sidebarOpen])

  function updateSelected(item: RequestItem) {
    setSelected(current => current?.id === item.id ? item : current)
    if (!dashboard && item.status === 'Released') {
      setResult(current => current && { ...current, rows: current.rows.filter(row => row.id !== item.id) })
      setReleasedRevision(value => value + 1)
    } else {
      setResult(current => current && { ...current, rows: current.rows.map(row => row.id === item.id ? item : row) })
    }
    setRevision(value => value + 1)
  }

  function clearSelection() {
    releasedTrigger.current = null
    setLookupId(null)
    setSelected(null)
  }

  function closeSidebar() {
    sidebarReturnFocus.current = selectedRow.current ?? releasedTrigger.current ?? searchInput.current
    clearSelection()
  }

  const filtered = Boolean(query || filter)
  const queueFeedback = (loading && !rows.length && !cached) ? <LoadingStatus>Loading requests…</LoadingStatus> : error ? (
    <div className="notice error" role="alert">{error} <button className="button text" onClick={() => { refreshStaffRead(path); setRevision(value => value + 1) }}>Retry</button></div>
  ) : !rows.length ? (
    <div className="empty-state" role="status">
      <ClipboardList size={26} aria-hidden="true" />
      <h3>{filtered || page > 0 ? 'No matching requests' : 'No requests yet'}</h3>
      <p>{filtered ? 'Try another search or status.' : page > 0 ? 'Return to the previous page to see more requests.' : 'New requests will appear here as soon as they are submitted.'}</p>
    </div>
  ) : null
  const queue = (
    <section className={dashboard ? 'panel dashboard-activity' : 'panel request-queue'} aria-label={dashboard ? 'Recent document requests' : 'Release queue'}>
      {dashboard ? <div className="panel-heading dashboard-requests-heading">
        <h2>Recent document requests</h2>
        <a className="button text" href="#/releases">View queue <ArrowUpRight size={15} aria-hidden="true" /></a>
      </div> : <div className="panel-heading">
        <div><h2>Release queue</h2><p>Review and fulfill online, walk-in, and letter requests.</p></div>
        <button className="button primary" type="button" aria-haspopup="dialog" onClick={() => setAdding(true)}>
          <Plus size={17} /> Log request
        </button>
      </div>}
      {!dashboard && <div className="queue-controls">
        <label className="search-field"><Search size={16} aria-hidden="true" />
          <input ref={searchInput} type="search" value={search} onChange={(event) => { clearSelection(); setSearch(event.target.value); setPage(0) }}
            maxLength={160} placeholder="Name, LRN, or reference number" aria-label="Find a release request" />
        </label>
        <Dropdown aria-label="Filter by status" value={filter} onChange={value => { clearSelection(); setPage(0); setFilter(value as Status | '') }}
          options={[{ value: '', label: 'All queue statuses' }, ...requestStatuses.filter(status => status !== 'Released').map(status => ({ value: status, label: status }))]} />
      </div>}
      {dashboard && queueFeedback ? queueFeedback : <div className="queue-list">
        {!dashboard && <div className="queue-column-headings" aria-hidden="true">
          <span>Queue #</span>
          <span className="queue-learner-heading">Learner</span>
          <span className="queue-metadata-heading">Request type</span>
          <span className="queue-metadata-heading">Submitted</span>
          <span className="queue-metadata-heading">Last updated</span>
          <span className="queue-status-heading">Status</span>
        </div>}
        {queueFeedback ?? rows.slice(0, pageSize).map(item => (
          <button type="button" className={`queue-row${dashboard ? ' dashboard-request-row' : ''}`} key={item.id}
            ref={!dashboard && selectedId === item.id ? selectedRow : undefined}
            data-selected={selectedId === item.id || undefined}
            aria-haspopup={dashboard ? 'dialog' : undefined} aria-expanded={dashboard ? undefined : selectedId === item.id}
            onClick={() => { releasedTrigger.current = null; setLookupId(null); setSelected(item) }}>
            {!dashboard && <span className="queue-number"><span className="sr-only">Queue number </span>#{item.id}</span>}
            <span className="tile-icon lavender"><FileText size={17} aria-hidden="true" /></span>
            {dashboard ? <>
              <strong className="queue-title">{item.full_name}</strong>
              <span className="queue-reference">
                <span className="sr-only">Reference number: </span>{item.ticket}
              </span>
            </> : <>
              <span className="queue-title">
                <strong>{item.full_name}</strong>
                <small>{item.ticket}</small>
              </span>
              {!sidebarOpen && <RequestRowMetadata item={item} />}
            </>}
            <StatusPill status={item.status} />
          </button>
        ))}
      </div>}
      {(page > 0 || rows.length > pageSize) && <div className="pagination">
        <button className="button secondary" disabled={page === 0 || (loading && !cached?.fresh)} onClick={() => { clearSelection(); setPage(value => value - 1) }}>Previous</button>
        <span>Page {page + 1}</span>
        <button className="button secondary" disabled={rows.length <= pageSize || (loading && !cached?.fresh)} onClick={() => { clearSelection(); setPage(value => value + 1) }}>Next</button>
      </div>}
      {adding && <RequestIntakeDialog onClose={() => setAdding(false)}
        onCreated={item => {
          setAdding(false)
          releasedTrigger.current = null
          setLookupId(null)
          setSelected(item)
          setRevision(value => value + 1)
        }} />}
      {dashboard && selected && <Ticket key={selected.id} item={selected} onClose={clearSelection} onUpdate={updateSelected}
        updateStatusHref={`#/releases?request=${selected.id}&page=${page + 1}`} />}
    </section>
  )

  if (dashboard) return queue
  return <div className="release-workspace" data-ticket-open={sidebarOpen}>
    <div className="release-workspace-main">
      {queue}
      <ReleaseAudit revision={releasedRevision} requestDetailsOpen={selected?.status === 'Released'} onOpenTicket={(id, trigger) => {
        releasedTrigger.current = trigger
        setLookupId(id)
      }} />
      {lookupId !== null && (lookup.error ? <div className="notice error release-lookup-notice" role="alert">
        {lookup.error} <button type="button" className="button text" onClick={lookup.refresh}>Retry</button>
        <button type="button" className="button text" onClick={() => setLookupId(null)}>Dismiss</button>
      </div> : <span className="sr-only" role="status">Opening request details…</span>)}
    </div>
    {selected && <Ticket key={selected.id} item={selected} layout="sidebar" onClose={closeSidebar} onUpdate={updateSelected}
      onDeliveryPublished={() => setReleasedRevision(value => value + 1)} />}
  </div>
}
