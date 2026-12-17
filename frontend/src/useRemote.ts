import { useEffect, useState } from 'react'
import { api } from './api'

export type RemoteResource<T> = {
  data?: T
  error?: string
  busy: boolean
  refresh: () => void
}

export function useRemote<T>(path: string | undefined, revision = 0, fetchResource = api<T>): RemoteResource<T> {
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<Omit<RemoteResource<T>, 'refresh'> & { path?: string }>({ busy: false })
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setState(previous => ({ path, data: previous.path === path ? previous.data : undefined, busy: true }))
    fetchResource(path, { signal: controller.signal }).then(
      data => { if (!controller.signal.aborted) setState({ path, data, busy: false }) },
      error => {
        if (!controller.signal.aborted) {
          const message = error instanceof Error ? error.message : 'Something went wrong. Please try again.'
          setState(previous => ({ ...previous, error: message, busy: false }))
        }
      },
    )
    return () => controller.abort()
  }, [path, revision, attempt, fetchResource])

  return {
    ...(path && path === state.path ? state : { busy: Boolean(path) }),
    refresh: () => setAttempt(value => value + 1),
  }
}
