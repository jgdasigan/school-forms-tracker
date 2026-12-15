import { useEffect, useRef, useState } from 'react'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { ChevronLeft, ChevronRight } from 'lucide-react'

GlobalWorkerOptions.workerSrc = workerUrl

function loadPdf(data: ArrayBuffer) {
  return getDocument({ data, enableXfa: false, isOffscreenCanvasSupported: false, isImageDecoderSupported: false })
}

export async function* pdfPrintPages(file: Blob, signal: AbortSignal) {
  const data = await file.arrayBuffer()
  signal.throwIfAborted()
  const loading = loadPdf(data)
  const cancel = () => { void loading.destroy().catch(() => {}) }
  signal.addEventListener('abort', cancel, { once: true })
  const canvas = document.createElement('canvas')
  try {
    const pdf = await loading.promise
    for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber++) {
      signal.throwIfAborted()
      const page = await pdf.getPage(pageNumber)
      const { width, height } = page.getViewport({ scale: 1 })
      const viewport = page.getViewport({ scale: Math.min(2, 2200 / Math.max(width, height)) })
      canvas.width = Math.ceil(viewport.width)
      canvas.height = Math.ceil(viewport.height)
      await page.render({ canvas, viewport, intent: 'print' }).promise
      page.cleanup()
      const image = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Couldn’t render the PDF for printing.')), 'image/jpeg', .92)
      })
      yield image
    }
  } finally {
    canvas.width = canvas.height = 0
    signal.removeEventListener('abort', cancel)
    if (!signal.aborted) await loading.destroy()
  }
}

export default function LessonPdfPreview({ file, thumbnail = false, zoom = 100 }: { file: Blob; thumbnail?: boolean; zoom?: number }) {
  const [document, setDocument] = useState<PDFDocumentProxy>()
  const [page, setPage] = useState(1)
  const [renderedPage, setRenderedPage] = useState(0)
  const [failed, setFailed] = useState(false)
  const canvas = useRef<HTMLCanvasElement>(null)
  const viewportRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let active = true
    let loading: ReturnType<typeof getDocument> | undefined
    void file.arrayBuffer().then(data => {
      if (!active) return
      loading = loadPdf(data)
      return loading.promise.then(result => { if (active) setDocument(result) })
    }).catch(() => { if (active) setFailed(true) })
    return () => {
      active = false
      void loading?.destroy()
    }
  }, [file])

  useEffect(() => {
    const element = canvas.current
    if (!document || !element) return
    let active = true
    let rendering: ReturnType<Awaited<ReturnType<PDFDocumentProxy['getPage']>>['render']> | undefined
    void document.getPage(page).then(pdfPage => {
      if (!active) return
      const { width, height } = pdfPage.getViewport({ scale: 1 })
      const scale = thumbnail ? Math.min(160 / width, 128 / height, 2)
        : Math.min(1000 * (zoom / 100) / width, 1450 * (zoom / 100) / height, 3)
      const viewport = pdfPage.getViewport({ scale })
      element.width = Math.ceil(viewport.width)
      element.height = Math.ceil(viewport.height)
      rendering = pdfPage.render({ canvas: element, viewport })
      return rendering.promise.then(() => { if (active) setRenderedPage(page) })
    }).catch(() => { if (active) setFailed(true) })
    return () => {
      active = false
      rendering?.cancel()
    }
  }, [document, page, thumbnail, zoom])

  if (thumbnail) return <canvas ref={canvas} hidden={failed || renderedPage !== 1} aria-hidden="true" />

  if (failed) return <p role="alert">This PDF couldn’t be previewed. You can still download it.</p>

  function changePage(delta: number) {
    viewportRef.current?.scrollTo(0, 0)
    setPage(current => current + delta)
  }

  return (
    <div className="lesson-pdf">
      {document && document.numPages > 1 && <div className="planner-controls">
        <button type="button" className="planner-icon" aria-label="Previous PDF page" disabled={page === 1}
          onClick={() => changePage(-1)}><ChevronLeft size={16} /></button>
        <span aria-live="polite">Page {page} of {document.numPages}</span>
        <button type="button" className="planner-icon" aria-label="Next PDF page" disabled={page === document.numPages}
          onClick={() => changePage(1)}><ChevronRight size={16} /></button>
      </div>}
      {renderedPage !== page && <p role="status">Rendering PDF page…</p>}
      <div className="attachment-page-viewport" ref={viewportRef} role="region" aria-label="PDF page" tabIndex={0}>
        <div className="attachment-page-surface" style={{ width: `${zoom}%` }}>
          <canvas ref={canvas} hidden={renderedPage !== page} role="img" aria-label={`Lesson plan PDF, page ${page}`} />
        </div>
      </div>
    </div>
  )
}
