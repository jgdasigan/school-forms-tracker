import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { Download, Ellipsis, FileText, Minus, Plus, Printer } from 'lucide-react'
import { Button, Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { apiBlob, downloadBlob } from './api'
import { Modal } from './components/Modal'
import { printAttachment } from './lib/printAttachment'

const LessonPdfPreview = lazy(() => import('./LessonPdfPreview'))
const zoomLimits = { min: 50, max: 200, step: 25 }

function formatSize(bytes: number) {
  const [size, unit] = bytes >= 1024 ** 2 ? [bytes / 1024 ** 2, 'MB']
    : bytes >= 1024 ? [bytes / 1024, 'KB'] : [bytes, 'B']
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: unit === 'MB' ? 1 : 0 }).format(size)} ${unit}`
}

export function CalendarAttachment({ path, name, mime, size, disabled, onModify }: {
  path: string; name: string; mime: string; size?: number | null
  disabled: boolean; onModify: (remove: boolean) => void
}) {
  const image = mime.startsWith('image/')
  const visual = image || mime === 'application/pdf'
  const [file, setFile] = useState<{ blob: Blob; url?: string }>()
  const [preview, setPreview] = useState(false)
  const [load, setLoad] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [downloadError, setDownloadError] = useState('')
  const [downloading, setDownloading] = useState(false)
  const [zoom, setZoom] = useState(100)
  const [printing, setPrinting] = useState(false)
  const [printError, setPrintError] = useState('')
  const tile = useRef<HTMLDivElement>(null)
  const printJob = useRef<AbortController>(null)

  useEffect(() => () => printJob.current?.abort(), [])

  useEffect(() => {
    if (!visual || !tile.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return
      setLoad(current => current || 1)
      observer.disconnect()
    })
    observer.observe(tile.current)
    return () => observer.disconnect()
  }, [visual])

  useEffect(() => {
    if (!load || !visual) return
    const request = new AbortController()
    let url: string | undefined
    void apiBlob(path, { signal: request.signal }).then(blob => {
      if (request.signal.aborted) return
      if (image) url = URL.createObjectURL(blob)
      setFile({ blob, url })
    }).catch(error => {
      if (!request.signal.aborted) setLoadError(error instanceof Error ? error.message : 'Preview unavailable.')
    })
    return () => {
      request.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [path, load, visual, image])

  async function saveFile() {
    setDownloadError('')
    setDownloading(true)
    try {
      downloadBlob(file?.blob ?? await apiBlob(path), name)
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : 'The download failed.')
    } finally {
      setDownloading(false)
    }
  }

  const fileSize = size ?? file?.blob.size
  const fileType = { 'application/pdf': 'PDF', 'image/png': 'PNG', 'image/jpeg': 'JPEG' }[mime] ?? 'DOCX'
  const downloadLabel = downloading ? 'Downloading…' : 'Download'

  function openPreview() {
    setDownloadError('')
    setPrintError('')
    setZoom(100)
    if (visual && (!load || loadError)) {
      setLoadError('')
      setLoad(current => current + 1)
    }
    setPreview(true)
  }

  function closePreview() {
    printJob.current?.abort()
    setPrinting(false)
    setPreview(false)
  }

  async function printFile() {
    if (!file || printing) return
    printJob.current?.abort()
    const request = new AbortController()
    printJob.current = request
    setPrinting(true)
    setPrintError('')
    try {
      const pages = image ? [file.blob] : (await import('./LessonPdfPreview')).pdfPrintPages(file.blob, request.signal)
      await printAttachment(name, pages, request.signal)
    } catch (error) {
      if (!request.signal.aborted) setPrintError(error instanceof Error ? error.message : 'Couldn’t prepare this file for printing.')
    } finally {
      if (!request.signal.aborted) setPrinting(false)
    }
  }

  return (
    <div className="calendar-attachment">
      <div className="attachment-tile" ref={tile}>
        <button type="button" className="attachment-preview-trigger" aria-haspopup="dialog" aria-label={`Preview ${name}`} onClick={openPreview}>
          <span className="attachment-thumbnail" aria-hidden="true">
            <FileText size={22} />
            {file?.url && <img src={file.url} alt="" />}
            {!preview && file && !image && <Suspense fallback={null}><LessonPdfPreview file={file.blob} thumbnail /></Suspense>}
          </span>
          <span className="attachment-file-info">
            <strong title={name}>{name}</strong>
            <small>{fileType}{fileSize != null && ` · ${formatSize(fileSize)}`}</small>
          </span>
        </button>
        <div className="attachment-actions">
          <button type="button" className="attachment-button" disabled={downloading} onClick={() => void saveFile()}>
            <Download size={15} aria-hidden="true" /> {downloadLabel}
          </button>
          <MenuTrigger>
            <Button className="attachment-button attachment-more" isDisabled={disabled} aria-label={`Actions for ${name}`}>
              <Ellipsis size={16} aria-hidden="true" />
            </Button>
            <Popover className="picker-popover" placement="bottom end">
              <Menu className="picker-list" onAction={action => onModify(action === 'remove')}>
                <MenuItem id="replace" className="picker-option">Replace attachment</MenuItem>
                <MenuItem id="remove" className="picker-option">Remove attachment</MenuItem>
              </Menu>
            </Popover>
          </MenuTrigger>
        </div>
      </div>
      {!preview && downloadError && <p className="planner-error" role="alert">{downloadError}</p>}
      {preview && <Modal title="File preview" description={name} onClose={closePreview} className={visual ? 'attachment-preview-modal' : undefined}
        footer={<>
          <button type="button" className="button secondary" disabled={downloading} onClick={() => void saveFile()}>
            <Download size={16} aria-hidden="true" /> {downloadLabel}
          </button>
          {visual && <button type="button" className="button primary" disabled={!file || printing}
            aria-busy={printing} onClick={() => void printFile()}>
            <Printer size={16} aria-hidden="true" /> {printing ? 'Preparing print…' : 'Print'}
          </button>}
        </>}>
        <div className="attachment-preview">
          {visual && file && <div className="attachment-zoom" role="group" aria-label="Preview zoom">
            <button type="button" className="icon-button" aria-label="Zoom out" disabled={zoom === zoomLimits.min}
              onClick={() => setZoom(value => Math.max(zoomLimits.min, value - zoomLimits.step))}><Minus size={16} aria-hidden="true" /></button>
            <button type="button" className="button text" title="Reset zoom" aria-label={`Reset zoom, currently ${zoom}%`}
              onClick={() => setZoom(100)}>{zoom}%</button>
            <button type="button" className="icon-button" aria-label="Zoom in" disabled={zoom === zoomLimits.max}
              onClick={() => setZoom(value => Math.min(zoomLimits.max, value + zoomLimits.step))}><Plus size={16} aria-hidden="true" /></button>
          </div>}
          {!visual ? <p>Preview isn’t available for this file type. Download the file to open it.</p>
            : loadError ? <p className="planner-error" role="alert">{loadError}</p>
            : !file ? <p role="status">Loading preview…</p>
            : file.url ? <div className="attachment-page-viewport" role="region" aria-label="Image preview" tabIndex={0}>
              <div className="attachment-page-surface" style={{ width: `${zoom}%` }}>
                <img className="lesson-image" src={file.url} alt={`Preview of ${name}`} />
              </div>
            </div>
            : <Suspense fallback={<p role="status">Loading PDF viewer…</p>}><LessonPdfPreview file={file.blob} zoom={zoom} /></Suspense>}
          {downloadError && <p className="planner-error" role="alert">{downloadError}</p>}
          {printError && <p className="planner-error" role="alert">{printError}</p>}
        </div>
      </Modal>}
    </div>
  )
}
