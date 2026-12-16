export type User = { id: number | string; name: string; email: string; role: 'registrar' | 'adviser' }
export type LoginResult = { token: string; user: User }
export const staffRoleLabels: Record<User['role'], string> = { registrar: 'Administrator', adviser: 'Adviser' }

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

async function request(path: string, options?: RequestInit) {
  const headers = new Headers(options?.headers)
  const sessionToken = headers.has('Authorization') ? null : token
  if (sessionToken) headers.set('Authorization', `Bearer ${sessionToken}`)
  if (typeof options?.body === 'string' && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(`${prefix}${path}`, { ...options, headers, cache: 'no-store' })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new Error('SMART could not connect. Check your connection and try again.')
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    if (response.status === 401 && sessionToken && sessionToken === token && path !== '/auth/login') {
      setSession(null)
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
  return (await request(path, options)).blob()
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
