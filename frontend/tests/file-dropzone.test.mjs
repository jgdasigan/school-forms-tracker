import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  configFile: false,
  envFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  esbuild: { jsx: 'automatic' },
})
after(() => vite.close())

const { FileDropzone, UploadFileCard } = await vite.ssrLoadModule('/src/components/FileDropzone.tsx')
const file = new File([new Uint8Array(2048)], 'grades.xlsx')
const render = (component, props) => renderToStaticMarkup(createElement(component, props))

test('the drop zone identifies the accepted format and shows the selected file with a clear control', () => {
  const markup = render(FileDropzone, {
    label: 'Upload files', accept: '.xlsx', formats: 'Excel (.xlsx) · Up to 5 MB', file,
    required: true, onFile() {},
  })
  assert.match(markup, /type="file"[^>]+accept="\.xlsx"[^>]+required/)
  assert.match(markup, /Drag and drop or <strong>choose a file<\/strong>/)
  assert.match(markup, /Excel \(\.xlsx\) · Up to 5 MB/)
  assert.match(markup, /grades\.xlsx/)
  assert.match(markup, /2 KB/)
  assert.match(markup, /Ready to upload/)
  assert.match(markup, /aria-label="Clear selected file"/)
})

test('upload rows distinguish transfer, server processing, completion, and failure', () => {
  const uploading = { file, processing: 'Importing grades…', progress: { phase: 'uploading', percent: 40 } }
  const transferRow = render(UploadFileCard, { file, upload: uploading })
  assert.match(transferRow, /Uploading…/)
  assert.match(transferRow, /<progress[^>]+value="40"/)

  const processing = { ...uploading, progress: { phase: 'processing' } }
  const processingRow = render(UploadFileCard, { file, upload: processing })
  assert.match(processingRow, /Importing grades…/)
  assert.doesNotMatch(processingRow, /<progress[^>]+value=/)

  const successRow = render(UploadFileCard, { file, upload: { ...processing, outcome: 'complete' } })
  assert.match(successRow, /Complete/)
  assert.match(successRow, /<progress[^>]+value="100"/)
  assert.doesNotMatch(successRow, /Retry upload/)

  const failedRow = render(UploadFileCard, { file, upload: { ...uploading, outcome: 'failed' }, retry: 'submit' })
  assert.match(failedRow, /Failed/)
  assert.match(failedRow, /<progress[^>]+value="40"/)
  assert.match(failedRow, /type="submit"[^>]+aria-label="Retry upload"/)
})
