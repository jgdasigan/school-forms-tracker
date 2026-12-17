export type User = { id: number | string; name: string; email: string; role: 'registrar' | 'adviser' }
export type LoginResult = { token: string; user: User }
export const staffRoleLabels: Record<User['role'], string> = { registrar: 'Administrator', adviser: 'Adviser' }
export const usesCognito = Boolean(
  import.meta.env.VITE_COGNITO_USER_POOL_ID || import.meta.env.VITE_COGNITO_CLIENT_ID || import.meta.env.VITE_COGNITO_ISSUER,
)

const prefix = `${(import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')}/api`
const storageKey = 'rapid-staff-session'
let token = readSession()

function readSession() {
  try { return sessionStorage.getItem(storageKey) } catch { return null }
}

export function hasSession() {
  return Boolean(token)
}

export function setSession(value: string | null) {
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

type UploadForm = { url: string; fields: Record<string, string>; upload_id: string }

function transferUrl(value: unknown): string {
  if (typeof value !== 'string' || new URL(value).protocol !== 'https:') {
    throw new Error('SMART returned an invalid file transfer URL.')
  }
  return value
}

async function uploadFiles(path: string, body: FormData, signal?: AbortSignal | null) {
  const purpose = path.startsWith('/planner/lessons/') ? 'lesson'
    : path.startsWith('/forms/templates/') ? 'template' : 'spreadsheet'
  const rewritten = new FormData()
  for (const [field, value] of body) {
    if (typeof value === 'string') {
      rewritten.append(field, value)
      continue
    }
    const form = await api<UploadForm>('/transfers', {
      method: 'POST', signal,
      body: JSON.stringify({ purpose, filename: value.name, content_type: value.type, size: value.size }),
    })
    const upload = new FormData()
    for (const [name, entry] of Object.entries(form.fields)) upload.append(name, entry)
    upload.append('file', value)
    const response = await fetch(transferUrl(form.url), {
      method: 'POST', body: upload, signal, credentials: 'omit', redirect: 'error',
    })
    if (!response.ok) throw new Error('The file upload failed. Choose the file and try again.')
    rewritten.append(field, form.upload_id)
  }
  return rewritten
}

async function request(path: string, options?: RequestInit) {
  const headers = new Headers(options?.headers)
  const publicRoute = path.startsWith('/public/') || path === '/health'
  const cognitoSession = usesCognito && !publicRoute && !headers.has('Authorization')
  let sessionToken = !usesCognito && !headers.has('Authorization') ? token : null
  if (cognitoSession) {
    const { loadCognitoAccessToken } = await import('./lib/cognito')
    sessionToken = await loadCognitoAccessToken()
    if (!sessionToken) {
      window.dispatchEvent(new Event('rapid:session-expired'))
      throw new ApiError(401, 'Your session expired. Please sign in again.')
    }
  }
  if (sessionToken) headers.set('Authorization', `Bearer ${sessionToken}`)
  let body = options?.body
  if (usesCognito && body instanceof FormData && [...body.values()].some(value => typeof value !== 'string')) {
    body = await uploadFiles(path, body, options?.signal)
    headers.delete('Content-Type')
  }
  if (typeof body === 'string' && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(`${prefix}${path}`, { ...options, body, headers, cache: 'no-store' })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new Error('SMART could not connect. Check your connection and try again.')
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    if (response.status === 401 && (cognitoSession || (sessionToken && sessionToken === token && path !== '/auth/login'))) {
      if (!cognitoSession) setSession(null)
      window.dispatchEvent(new Event('rapid:session-expired'))
    }
    throw new ApiError(response.status, body?.detail)
  }
  return response
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await request(path, options)
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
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
