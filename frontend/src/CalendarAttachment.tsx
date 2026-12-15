import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { Download, Ellipsis, FileText } from 'lucide-react'
import { Button, Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { apiBlob, downloadBlob } from './api'
import { FilePreviewModal } from './components/FilePreviewModal'

const LessonPdfPreview = lazy(() => import('./LessonPdfPreview'))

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
  const tile = useRef<HTMLDivElement>(null)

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
    if (visual && (!load || loadError)) {
      setLoadError('')
      setLoad(current => current + 1)
    }
    setPreview(true)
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
      {preview && <FilePreviewModal name={name} mime={mime} file={file} loadError={loadError}
        downloadError={downloadError} downloading={downloading} onDownload={() => void saveFile()} onClose={() => setPreview(false)} />}
    </div>
  )
}
