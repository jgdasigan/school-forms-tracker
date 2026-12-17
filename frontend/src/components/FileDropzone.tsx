import { useId, useRef, useState } from 'react'
import { CircleCheck, CloudUpload, FileText, RotateCcw, X } from 'lucide-react'
import type { UploadProgress } from '../fileUpload'
import './file-upload.css'

export type FileUploadState = {
  file: File
  progress: UploadProgress
  processing: string
  outcome?: 'complete' | 'failed'
}

const fileSizeFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 })

function formatFileSize(bytes: number) {
  const [size, unit] = bytes >= 1024 ** 2 ? [bytes / 1024 ** 2, 'MB']
    : bytes >= 1024 ? [bytes / 1024, 'KB'] : [bytes, 'B']
  return `${fileSizeFormat.format(size)} ${unit}`
}

export function UploadFileCard({ file, upload, onClear, retry, disabled }: {
  file: File
  upload?: FileUploadState
  onClear?: () => void
  retry?: (() => void) | 'submit'
  disabled?: boolean
}) {
  const phase = upload?.progress.phase
  const status = upload?.outcome ?? phase ?? 'selected'
  const label = status === 'complete' ? 'Complete'
    : status === 'failed' ? 'Failed'
    : status === 'processing' ? upload?.processing
    : status === 'preparing' ? 'Preparing upload…'
    : status === 'uploading' ? 'Uploading…' : 'Ready to upload'
  const sent = upload?.progress.phase === 'uploading' ? upload.progress.percent : undefined
  const percent = status === 'complete' ? 100 : status === 'failed' ? sent ?? (phase === 'processing' ? 100 : 0) : sent

  return (
    <div className="file-card" data-status={status}>
      <span className="file-card-icon"><FileText size={19} aria-hidden="true" /></span>
      <div className="file-card-details">
        <div className="file-card-summary">
          <strong className="file-card-name" title={file.name}>{file.name}</strong>
          <span className="file-card-size">{formatFileSize(file.size)}</span>
          {status === 'uploading' && percent !== undefined && <span className="file-card-percent" aria-hidden="true">{percent}%</span>}
        </div>
        <span className="file-card-status" role="status">
          {label}
          {status === 'complete' && <CircleCheck size={14} aria-hidden="true" />}
        </span>
        {upload && <progress aria-label={`Upload progress for ${file.name}`} max={100} value={percent}
          aria-hidden={upload.outcome ? true : undefined} />}
      </div>
      {status === 'failed' && retry && (
        <button className="icon-button file-card-action" type={retry === 'submit' ? 'submit' : 'button'} disabled={disabled}
          aria-label="Retry upload" title="Retry upload" onClick={typeof retry === 'function' ? retry : undefined}>
          <RotateCcw size={16} aria-hidden="true" />
        </button>
      )}
      {onClear && (
        <button className="icon-button file-card-action" type="button" disabled={disabled}
          aria-label="Clear selected file" title="Clear selected file" onClick={onClear}>
          <X size={16} aria-hidden="true" />
        </button>
      )}
    </div>
  )
}

export function FileDropzone({
  label, accept, formats, help, file, upload, retry, disabled, required, autoFocus, compact, selectImmediately, onFile,
}: {
  label: string
  accept: string
  formats: string
  help?: string
  file?: File
  upload?: FileUploadState
  retry?: (() => void) | 'submit'
  disabled?: boolean
  required?: boolean
  autoFocus?: boolean
  compact?: boolean
  selectImmediately?: boolean
  onFile: (file: File | undefined) => void
}) {
  const id = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const fileTypes = accept.split(',')
  const extensions = fileTypes.filter(type => type.startsWith('.'))
  const displayedFile = upload?.file ?? file

  function choose(files: FileList, fromDrop: boolean) {
    const input = inputRef.current
    if (!input || input.matches(':disabled') || files.length === 0) return
    const picked = files[0]
    const matchesType = fileTypes.some(type => type.startsWith('.') ? picked.name.toLowerCase().endsWith(type) : picked.type === type)
    if (files.length !== 1 || !matchesType) {
      setError(files.length !== 1 ? 'Drop one file at a time.' : `Choose a file ending in ${extensions.join(', ')}.`)
      if (!fromDrop) {
        input.value = ''
        onFile(undefined)
      }
      return
    }
    setError('')
    if (selectImmediately) input.value = ''
    else if (fromDrop) input.files = files
    onFile(picked)
  }

  function clearSelection() {
    const input = inputRef.current
    if (!input) return
    input.value = ''
    setError('')
    onFile(undefined)
    input.focus({ preventScroll: true })
  }

  return (
    <div className="file-field" data-compact={compact || undefined}>
      <label className="file-dropzone" data-dragging={dragging && !disabled}
        onDragOver={event => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          const enabled = !inputRef.current?.matches(':disabled')
          event.dataTransfer.dropEffect = enabled ? 'copy' : 'none'
          setDragging(enabled)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={event => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          setDragging(false)
          choose(event.dataTransfer.files, true)
        }}>
        <input ref={inputRef} type="file" accept={accept} disabled={disabled} required={required}
          autoFocus={autoFocus} aria-labelledby={`${id}-label`} aria-describedby={`${id}-prompt ${id}-formats${help ? ` ${id}-help` : ''}`}
          onChange={event => { if (event.currentTarget.files) choose(event.currentTarget.files, false) }} />
        <span className="file-dropzone-icon"><CloudUpload size={23} aria-hidden="true" /></span>
        <span className="file-dropzone-title" id={`${id}-label`}>{label}</span>
        <span className="file-dropzone-prompt" id={`${id}-prompt`}>Drag and drop or <strong>choose a file</strong></span>
        <span className="file-dropzone-formats" id={`${id}-formats`}>{formats}</span>
      </label>
      {help && <small className="file-field-help" id={`${id}-help`}>{help}</small>}
      {error && <small className="file-field-error" role="alert">{error}</small>}
      {displayedFile && <UploadFileCard file={displayedFile} upload={upload} retry={retry} disabled={disabled}
        onClear={file && (!upload || upload.outcome === 'failed') ? clearSelection : undefined} />}
    </div>
  )
}
