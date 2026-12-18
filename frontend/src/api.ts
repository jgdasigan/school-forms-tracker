import { sendMultipart, type UploadProgressHandler } from './fileUpload'
import { clearReads, forgetRead, invalidateWrittenData, peekRead, readGroup, readThrough } from './lib/staffReadCache'

export type User = { id: number | string; name: string; email: string; role: 'registrar' | 'adviser' }
export type LoginResult = { token: string; user: User }
export const staffRoleLabels: Record<User['role'], string> = { registrar: 'Administrator', adviser: 'Adviser' }
export const usesCognito = Boolean(
  import.meta.env.VITE_COGNITO_USER_POOL_ID || import.meta.env.VITE_COGNITO_CLIENT_ID || import.meta.env.VITE_COGNITO_ISSUER,
)

const prefix = `${(import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')}/api`
const storageKey = 'rapid-staff-session'
let token = readSession()
let readSessionToken: string | null = null
let sessionGeneration = 0

export function clearStaffReadCache() {
  sessionGeneration++
  readSessionToken = null
  clearReads()
}

export function cachedStaffRead<T>(path: string) {
  if (readSessionToken) return peekRead<T>(path)
}

export const refreshStaffRead = forgetRead

function readSession() {
  try { return sessionStorage.getItem(storageKey) } catch { return null }
}

export function hasSession() {
  return Boolean(token)
}

export function setSession(value: string | null) {
  if (value !== token) clearStaffReadCache()
  token = value
  try {
    if (value) sessionStorage.setItem(storageKey, value)
    else sessionStorage.removeItem(storageKey)
  } catch {
    // Staff can continue with an in-memory session if browser storage is disabled.
  }
}

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly detail: unknown) {
    super(formatDetail(detail) || `The request failed (${status}).`)
  }
}

function formatDetail(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(formatDetail).filter(Boolean).join('\n')
  if (value && typeof value === 'object') {
    if ('loc' in value && Array.isArray(value.loc) && 'msg' in value) {
      return `${value.loc.slice(1).join('.') || 'Input'}: ${formatDetail(value.msg)}`
    }
    if ('row' in value) return `Row ${value.row}: ${formatDetail('message' in value ? value.message : 'errors' in value ? value.errors : JSON.stringify(value))}`
    if ('message' in value || 'errors' in value) {
      return [formatDetail('message' in value ? value.message : null), formatDetail('errors' in value ? value.errors : null)].filter(Boolean).join('\n')
    }
    return JSON.stringify(value)
  }
  return ''
}

type ApiOptions = RequestInit & { onUploadProgress?: UploadProgressHandler }
type UploadForm = { url: string; fields: Record<string, string>; upload_id: string; expires_in?: number }
type UploadPurpose = 'lesson' | 'template' | 'spreadsheet'
const stagedFiles = new WeakMap<File, { purpose: UploadPurpose; id: string; expiresAt: number }>()

function transferUrl(value: unknown): string {
  if (typeof value !== 'string' || new URL(value).protocol !== 'https:') {
    throw new Error('SMART returned an invalid file transfer URL.')
  }
  return value
}

async function uploadFiles(path: string, body: FormData, signal?: AbortSignal | null, onProgress?: UploadProgressHandler) {
  const purpose: UploadPurpose = path.startsWith('/planner/lessons/') ? 'lesson'
    : path.startsWith('/forms/templates/') ? 'template' : 'spreadsheet'
  const rewritten = new FormData()
  for (const [field, value] of body) {
    if (typeof value === 'string') {
      rewritten.append(field, value)
      continue
    }
    const staged = stagedFiles.get(value)
    if (staged?.purpose === purpose && staged.expiresAt > Date.now()) {
      rewritten.append(field, staged.id)
      continue
    }
    const startedAt = Date.now()
    const form = await api<UploadForm>('/transfers', {
      method: 'POST', signal,
      body: JSON.stringify({ purpose, filename: value.name, content_type: value.type, size: value.size }),
    })
    const upload = new FormData()
    for (const [name, entry] of Object.entries(form.fields)) upload.append(name, entry)
    upload.append('file', value)
    const url = transferUrl(form.url)
    const response = onProgress
      ? await sendMultipart(url, 'POST', upload, new Headers(), signal, onProgress)
      : await fetch(url, { method: 'POST', body: upload, signal, credentials: 'omit', redirect: 'error' })
    if (!response.ok) throw new Error('The file upload failed. Choose the file and try again.')
    if (form.expires_in) stagedFiles.set(value, {
      purpose, id: form.upload_id, expiresAt: startedAt + form.expires_in * 1000,
    })
    rewritten.append(field, form.upload_id)
  }
  return rewritten
}

function throttleDelay(header: string | null): number {
  const fallback = 350 + Math.random() * 250
  if (!header) return fallback
  const delay = /^\d+$/.test(header) ? Number(header) * 1000 : Date.parse(header) - Date.now()
  return Number.isNaN(delay) ? fallback : Math.max(0, delay)
}

function waitForRetry(delay: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted()
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', abort)
      resolve()
    }, delay)
    function abort() {
      clearTimeout(timer)
      reject(signal?.reason)
    }
    signal?.addEventListener('abort', abort, { once: true })
  })
}

async function authorize(path: string, options?: ApiOptions) {
  const generation = sessionGeneration
  const headers = new Headers(options?.headers)
  const publicRoute = path.startsWith('/public/') || path === '/health'
  const cognitoSession = usesCognito && !publicRoute && !headers.has('Authorization')
  let sessionToken = !usesCognito && !headers.has('Authorization') ? token : null
  if (cognitoSession) {
    const { loadCognitoAccessToken } = await import('./lib/cognito')
    sessionToken = await loadCognitoAccessToken()
    options?.signal?.throwIfAborted()
    if (generation !== sessionGeneration) throw new DOMException('Session changed.', 'AbortError')
    if (!sessionToken) {
      clearStaffReadCache()
      window.dispatchEvent(new Event('rapid:session-expired'))
      throw new ApiError(401, 'Your session expired. Please sign in again.')
    }
  }
  if (sessionToken) headers.set('Authorization', `Bearer ${sessionToken}`)
  return { headers, publicRoute, cognitoSession, sessionToken, generation }
}

async function request(path: string, options?: ApiOptions, access?: Awaited<ReturnType<typeof authorize>>) {
  const { onUploadProgress, ...init } = options ?? {}
  const { headers, publicRoute, cognitoSession, sessionToken, generation } = access ?? await authorize(path, options)
  let body = init.body
  const multipart = body instanceof FormData ? body : undefined
  const files = multipart ? [...multipart.values()].filter((value): value is File => typeof value !== 'string') : []
  if (usesCognito && multipart && files.length) {
    onUploadProgress?.({ phase: 'preparing' })
    body = await uploadFiles(path, multipart, init.signal, onUploadProgress)
    headers.delete('Content-Type')
    onUploadProgress?.({ phase: 'processing' })
  }
  if (typeof body === 'string' && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  let response: Response
  if (!usesCognito && multipart && files.length && onUploadProgress) {
    headers.delete('Content-Type')
    response = await sendMultipart(`${prefix}${path}`, init.method ?? 'POST', multipart, headers, init.signal,
      onUploadProgress, () => onUploadProgress({ phase: 'processing' }))
  } else {
    try {
      const requestInit = { ...init, body, headers, cache: 'no-store' as const }
      const url = `${prefix}${path}`
      response = await fetch(url, requestInit)
      if (response.status === 429 && !publicRoute && headers.has('Authorization') && (init.method ?? 'GET').toUpperCase() === 'GET') {
        const delay = throttleDelay(response.headers.get('Retry-After'))
        if (delay <= 3000) {
          await waitForRetry(delay, init.signal)
          init.signal?.throwIfAborted()
          response = await fetch(url, requestInit)
        }
      }
    } catch (error) {
      if (init.signal?.aborted || (error instanceof DOMException && error.name === 'AbortError')) throw error
      throw new Error('SMART could not connect. Check your connection and try again.')
    }
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    if (payload?.detail?.code === 'upload_unavailable') files.forEach(file => stagedFiles.delete(file))
    if (response.status === 401 && generation === sessionGeneration &&
      (cognitoSession || (sessionToken && sessionToken === token && path !== '/auth/login'))) {
      forgetRead(path)
      if (cognitoSession) clearStaffReadCache()
      else setSession(null)
      window.dispatchEvent(new Event('rapid:session-expired'))
    }
    if ([403, 404].includes(response.status) && generation === sessionGeneration) forgetRead(path)
    if (path === '/staff/invitations' && [409, 502].includes(response.status) && generation === sessionGeneration) {
      // Cognito can create the account before section assignment or email delivery fails.
      invalidateWrittenData(path)
    }
    const fallback = response.status === 429 ? 'SMART is receiving too many requests. Wait a moment and try again.'
      : response.status >= 500 ? 'SMART couldn’t confirm the request completed. Please try again.' : undefined
    throw new ApiError(response.status, payload?.detail ?? fallback)
  }
  if (/^(POST|PUT|PATCH|DELETE)$/i.test(init.method ?? '') && generation === sessionGeneration) invalidateWrittenData(path)
  return response
}

export async function api<T>(path: string, options?: ApiOptions): Promise<T> {
  async function load(init?: ApiOptions, access?: Awaited<ReturnType<typeof authorize>>): Promise<T> {
    const response = await request(path, init, access)
    return response.status === 204 ? undefined as T : response.json() as Promise<T>
  }
  const method = options?.method?.toUpperCase() ?? 'GET'
  if (method === 'GET' && readGroup(path) && Object.keys(options ?? {}).every(key => key === 'method' || key === 'signal')) {
    options?.signal?.throwIfAborted()
    const access = await authorize(path, options)
    if (access.generation !== sessionGeneration) throw new DOMException('Session changed.', 'AbortError')
    if (access.sessionToken) {
      if (readSessionToken !== access.sessionToken) {
        clearReads(false)
        readSessionToken = access.sessionToken
      }
      const data = await readThrough(path, signal => load({ ...options, signal }, access), options?.signal)
      if (access.generation !== sessionGeneration) throw new DOMException('Session changed.', 'AbortError')
      return data
    }
    return load(options, access)
  }
  return load(options)
}

export async function apiBlob(path: string, options?: RequestInit): Promise<Blob> {
  const response = await request(path, options)
  if (!usesCognito || !response.headers.get('Content-Type')?.startsWith('application/json')) return response.blob()
  const { url } = await response.json() as { url: string }
  const file = await fetch(transferUrl(url), {
    signal: options?.signal, credentials: 'omit', cache: 'no-store', redirect: 'error',
  })
  if (!file.ok) throw new Error('The download could not be opened. Try again to get a new link.')
  return file.blob()
}

export async function download(path: string, filename: string, options?: RequestInit): Promise<void> {
  downloadBlob(await apiBlob(path, options), filename)
}

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
