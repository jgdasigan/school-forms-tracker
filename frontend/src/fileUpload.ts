export type UploadProgress =
  | { phase: 'preparing' | 'processing' }
  | { phase: 'uploading'; percent?: number }

export type UploadProgressHandler = (progress: UploadProgress) => void

export function sendMultipart(
  url: string,
  method: string,
  body: FormData,
  headers: Headers,
  signal: AbortSignal | null | undefined,
  onProgress: UploadProgressHandler,
  onSent?: () => void,
): Promise<Response> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason)
      return
    }
    const request = new XMLHttpRequest()
    const abort = () => request.abort()
    request.upload.onprogress = event => onProgress({
      phase: 'uploading',
      percent: event.lengthComputable && event.total > 0 ? Math.floor(event.loaded * 100 / event.total) : undefined,
    })
    request.upload.onload = () => onSent?.()
    request.onload = () => {
      const contentType = request.getResponseHeader('Content-Type')
      resolve(new Response([204, 205, 304].includes(request.status) ? null : request.response, {
        status: request.status,
        headers: contentType ? { 'Content-Type': contentType } : undefined,
      }))
    }
    request.onerror = () => reject(new Error('SMART could not send the file. Check your connection and try again.'))
    request.onabort = () => reject(signal?.reason ?? new DOMException('The upload was cancelled.', 'AbortError'))
    request.onloadend = () => signal?.removeEventListener('abort', abort)
    request.open(method, url)
    request.responseType = 'blob'
    headers.forEach((value, name) => request.setRequestHeader(name, value))
    onProgress({ phase: 'uploading' })
    signal?.addEventListener('abort', abort, { once: true })
    request.send(body)
  })
}
