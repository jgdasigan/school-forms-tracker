import { useEffect, useRef, useState } from 'react'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { LoadingStatus } from './components/LoadingStatus'

GlobalWorkerOptions.workerSrc = workerUrl

type ThumbnailSize = { width: number; height: number }
const compactThumbnail: ThumbnailSize = { width: 160, height: 128 }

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

function PageCanvas({ pdf, page, thumbnail, zoom = 100, onMeasure }: {
  pdf: PDFDocumentProxy; page: number; thumbnail?: ThumbnailSize; zoom?: number; onMeasure?: (ratio: number) => void
}) {
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const element = canvas.current
    if (!element) return
    let active = true
    let rendering: ReturnType<Awaited<ReturnType<PDFDocumentProxy['getPage']>>['render']> | undefined
    void pdf.getPage(page).then(pdfPage => {
      if (!active) return
      const { width, height } = pdfPage.getViewport({ scale: 1 })
      onMeasure?.(width / height)
      const scale = thumbnail ? Math.min(thumbnail.width / width, thumbnail.height / height, 2)
        : Math.min(1000 * (zoom / 100) / width, 1450 * (zoom / 100) / height, 3)
      const viewport = pdfPage.getViewport({ scale })
      element.width = Math.ceil(viewport.width)
      element.height = Math.ceil(viewport.height)
      rendering = pdfPage.render({ canvas: element, viewport })
      return rendering.promise.then(() => {
        pdfPage.cleanup()
        if (active) setStatus('ready')
      })
    }).catch(() => { if (active) setStatus('error') })
    return () => {
      active = false
      rendering?.cancel()
    }
  }, [pdf, page, thumbnail, zoom, onMeasure])

  return <>
    <canvas ref={canvas} hidden={status !== 'ready'} role={thumbnail ? undefined : 'img'}
      aria-hidden={thumbnail ? true : undefined} aria-label={thumbnail ? undefined : `PDF preview, page ${page}`} />
    {!thumbnail && status === 'error' && <p className="file-preview-page-error" role="alert">Couldn’t render page {page}. You can still download the PDF.</p>}
  </>
}

function ScrollablePage({ pdf, page, ratio, zoom, visible }: {
  pdf: PDFDocumentProxy; page: number; ratio: number; zoom: number; visible: boolean
}) {
  const [measuredRatio, setMeasuredRatio] = useState(ratio)
  return (
    <figure className="file-preview-pdf-page" data-pdf-page={page}>
      <figcaption>Page {page} of {pdf.numPages}</figcaption>
      <div className="file-preview-pdf-image" style={{ aspectRatio: measuredRatio }}>
        {visible && <PageCanvas key={zoom} pdf={pdf} page={page} zoom={zoom} onMeasure={setMeasuredRatio} />}
      </div>
    </figure>
  )
}

function PdfPages({ pdf, ratio, zoom }: { pdf: PDFDocumentProxy; ratio: number; zoom: number }) {
  const viewport = useRef<HTMLDivElement>(null)
  const [visiblePages, setVisiblePages] = useState(() => new Set([1]))
  useEffect(() => {
    const root = viewport.current
    if (!root) return
    const observer = new IntersectionObserver(entries => {
      setVisiblePages(previous => {
        const next = new Set(previous)
        for (const entry of entries) {
          const page = Number(entry.target.getAttribute('data-pdf-page'))
          if (entry.isIntersecting) next.add(page)
          else next.delete(page)
        }
        return next
      })
    }, { root, rootMargin: '350px 0px' })
    root.querySelectorAll('[data-pdf-page]').forEach(element => observer.observe(element))
    return () => observer.disconnect()
  }, [pdf])
  return (
    <div className="attachment-page-viewport" ref={viewport} role="region" aria-label="PDF pages" tabIndex={0}>
      <div className="attachment-page-surface file-preview-pdf-stack" style={{ width: `${zoom}%` }}>
        {Array.from({ length: pdf.numPages }, (_, index) => {
          const page = index + 1
          return <ScrollablePage key={page} pdf={pdf} page={page} ratio={ratio} zoom={zoom} visible={visiblePages.has(page)} />
        })}
      </div>
    </div>
  )
}

export default function LessonPdfPreview({ file, thumbnail, zoom = 100 }: {
  file: Blob; thumbnail?: true | ThumbnailSize; zoom?: number
}) {
  const [loaded, setLoaded] = useState<{ file: Blob; pdf: PDFDocumentProxy; ratio: number }>()
  const [failedFile, setFailedFile] = useState<Blob>()

  useEffect(() => {
    let active = true
    let loading: ReturnType<typeof getDocument> | undefined
    void file.arrayBuffer().then(async data => {
      if (!active) return
      loading = loadPdf(data)
      const pdf = await loading.promise
      if (!active) return
      const firstPage = await pdf.getPage(1)
      const { width, height } = firstPage.getViewport({ scale: 1 })
      if (active) setLoaded({ file, pdf, ratio: width / height })
    }).catch(() => { if (active) setFailedFile(file) })
    return () => {
      active = false
      void loading?.destroy().catch(() => {})
    }
  }, [file])

  const doc = loaded?.file === file ? loaded : undefined
  if (thumbnail) return doc ? <PageCanvas pdf={doc.pdf} page={1} thumbnail={thumbnail === true ? compactThumbnail : thumbnail} /> : null
  if (failedFile === file) return <p role="alert">This PDF couldn’t be previewed. You can still download it.</p>
  if (!doc) return <LoadingStatus>Loading PDF pages…</LoadingStatus>
  return <PdfPages pdf={doc.pdf} ratio={doc.ratio} zoom={zoom} />
}
