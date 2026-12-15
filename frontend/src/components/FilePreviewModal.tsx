import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { Download, Minus, Plus, Printer } from 'lucide-react'
import { downloadBlob } from '../api'
import { printAttachment } from '../lib/printAttachment'
import { Modal } from './Modal'
import './file-preview.css'

const PdfPreview = lazy(() => import('../LessonPdfPreview'))
const zoomLimits = { min: 50, max: 200, step: 25 }

export function FilePreviewModal({
  title = 'File preview', name, mime, file, loadError, downloadError, downloading = false, onDownload, onClose,
}: {
  title?: string; name: string; mime: string; file?: { blob: Blob; url?: string }
  loadError?: string; downloadError?: string; downloading?: boolean
  onDownload?: () => void; onClose: () => void
}) {
  const image = mime.startsWith('image/')
  const visual = image || mime === 'application/pdf'
  const [zoom, setZoom] = useState(100)
  const [printing, setPrinting] = useState(false)
  const [printError, setPrintError] = useState('')
  const printJob = useRef<AbortController>(null)

  useEffect(() => () => printJob.current?.abort(), [])

  async function printFile() {
    if (!file || printing) return
    printJob.current?.abort()
    const request = new AbortController()
    printJob.current = request
    setPrinting(true)
    setPrintError('')
    try {
      const pages = image ? [file.blob] : (await import('../LessonPdfPreview')).pdfPrintPages(file.blob, request.signal)
      await printAttachment(name, pages, request.signal)
    } catch (error) {
      if (!request.signal.aborted) setPrintError(error instanceof Error ? error.message : 'Couldn’t prepare this file for printing.')
    } finally {
      if (!request.signal.aborted) setPrinting(false)
    }
  }

  return (
    <Modal title={title} description={name} onClose={onClose} className={visual ? 'attachment-preview-modal' : undefined}
      footer={<>
        {visual && file && <div className="attachment-zoom" role="group" aria-label="Preview zoom">
          <button type="button" aria-label="Zoom out" disabled={zoom === zoomLimits.min}
            onClick={() => setZoom(value => Math.max(zoomLimits.min, value - zoomLimits.step))}><Minus size={16} aria-hidden="true" /></button>
          <button type="button" className="attachment-zoom-level" title="Reset zoom" aria-label={`Reset zoom, currently ${zoom}%`}
            onClick={() => setZoom(100)}>{zoom}%</button>
          <button type="button" aria-label="Zoom in" disabled={zoom === zoomLimits.max}
            onClick={() => setZoom(value => Math.min(zoomLimits.max, value + zoomLimits.step))}><Plus size={16} aria-hidden="true" /></button>
        </div>}
        <div className="attachment-preview-actions">
          <button type="button" className="button secondary" disabled={downloading || (!file && !onDownload)}
            onClick={onDownload ?? (() => { if (file) downloadBlob(file.blob, name) })}>
            <Download size={16} aria-hidden="true" /> {downloading ? 'Downloading…' : 'Download'}
          </button>
          {visual && <button type="button" className="button primary" disabled={!file || printing}
            aria-busy={printing} onClick={() => void printFile()}>
            <Printer size={16} aria-hidden="true" /> {printing ? 'Preparing print…' : 'Print'}
          </button>}
        </div>
      </>}>
      <div className="attachment-preview">
        {!visual ? <p>Preview isn’t available for this file type. Download the file to open it.</p>
          : loadError ? <p className="notice error" role="alert">{loadError}</p>
          : !file ? <p role="status">Loading preview…</p>
          : file.url ? <div className="attachment-page-viewport" role="region" aria-label="Image preview" tabIndex={0}>
            <div className="attachment-page-surface" style={{ width: `${zoom}%` }}>
              <img src={file.url} alt={`Preview of ${name}`} />
            </div>
          </div>
          : <Suspense fallback={<p role="status">Loading PDF viewer…</p>}><PdfPreview file={file.blob} zoom={zoom} /></Suspense>}
        {downloadError && <p className="notice error" role="alert">{downloadError}</p>}
        {printError && <p className="notice error" role="alert">{printError}</p>}
      </div>
    </Modal>
  )
}
