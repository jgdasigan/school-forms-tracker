import { useEffect, useState } from 'react'
import { ApiError, api, cachedStaffRead, refreshStaffRead } from './api'

export type RemoteResource<T> = {
  data?: T
  error?: string
  busy: boolean
  refresh: () => void
}

export function useRemote<T>(path: string | undefined, revision = 0, fetchResource = api<T>): RemoteResource<T> {
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<Omit<RemoteResource<T>, 'refresh'> & { path?: string }>({ busy: false })
  const cached = path && fetchResource === api ? cachedStaffRead<T>(path) : undefined
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    const snapshot = fetchResource === api ? cachedStaffRead<T>(path) : undefined
    setState(previous => ({
      path, data: snapshot?.data ?? (previous.path === path ? previous.data : undefined), busy: !snapshot?.fresh,
    }))
    fetchResource(path, { signal: controller.signal }).then(
      data => { if (!controller.signal.aborted) setState({ path, data, busy: false }) },
      error => {
        if (!controller.signal.aborted) {
          const message = error instanceof Error ? error.message : 'Something went wrong. Please try again.'
          const unavailable = error instanceof ApiError && [401, 403, 404].includes(error.status)
          setState(previous => ({ ...previous, data: unavailable ? undefined : previous.data, error: message, busy: false }))
        }
      },
    )
    return () => controller.abort()
  }, [path, revision, attempt, fetchResource])

  return {
    ...(path && path === state.path ? state : { data: cached?.data, busy: Boolean(path && !cached?.fresh) }),
    refresh: () => {
      if (path && fetchResource === api) refreshStaffRead(path)
      setAttempt(value => value + 1)
    },
  }
}
