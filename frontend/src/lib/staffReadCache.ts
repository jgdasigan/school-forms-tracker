type Group = 'academic' | 'planner' | 'releases'
type Snapshot = { data: unknown; storedAt: number }
type PendingRead = { controller: AbortController; promise: Promise<unknown>; readers: number }

const freshFor = 30_000
const retainFor = 120_000
const maxEntries = 80
const snapshots = new Map<string, Snapshot>()
const pending = new Map<string, PendingRead>()
const activeControllers = new Set<AbortController>()

export function readGroup(path: string): Group | undefined {
  const [route] = path.split('?', 1)
  if (/^\/(?:years|sections|sections\/\d+\/students|enrollments\/\d+|staff(?:\/directory)?|forms\/templates)$/.test(route)) {
    return 'academic'
  }
  if (/^\/planner\/(?:calendar|overview|schedules|tasks|lessons\/(?:schedule|event|task)\/\d+)$/.test(route)) return 'planner'
  if (/^\/(?:requests|release-audit|requests\/\d+\/history)$/.test(route)) return 'releases'
}

export function peekRead<T>(path: string) {
  const entry = snapshots.get(path)
  const age = entry ? Date.now() - entry.storedAt : retainFor
  if (entry && age < retainFor) return { data: entry.data as T, fresh: age < freshFor }
}

export function forgetRead(path: string) {
  snapshots.delete(path)
  // Let existing callers finish, but a read started before an edit cannot repopulate the cache.
  pending.delete(path)
}

export function invalidateWrittenData(path: string) {
  const [route] = path.split('?', 1)
  const group: Group | undefined = route.startsWith('/planner/') ? 'planner'
    : route === '/requests' || route.startsWith('/requests/') || route === '/public/requests' ? 'releases'
    : /^\/(?:years|sections|enrollments|staff|history|forms\/templates)(?:\/|$)/.test(route) && !route.endsWith('/lookup') ? 'academic'
    : undefined
  if (!group) return
  for (const key of new Set([...snapshots.keys(), ...pending.keys()])) {
    if (readGroup(key) === group) forgetRead(key)
  }
}

export function clearReads(abortPending = true) {
  snapshots.clear()
  pending.clear()
  if (abortPending) {
    activeControllers.forEach(controller => controller.abort())
    activeControllers.clear()
  }
}

export async function readThrough<T>(path: string, load: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal | null): Promise<T> {
  signal?.throwIfAborted()
  const cached = peekRead<T>(path)
  if (cached?.fresh) return cached.data

  let active = pending.get(path)
  if (!active) {
    const controller = new AbortController()
    const read: PendingRead = {
      controller, readers: 0,
      promise: load(controller.signal).then(data => {
        if (pending.get(path) === read) {
          snapshots.delete(path)
          snapshots.set(path, { data, storedAt: Date.now() })
          const oldest = snapshots.keys().next().value
          if (oldest !== undefined && snapshots.size > maxEntries) snapshots.delete(oldest)
        }
        return data
      }).finally(() => {
        activeControllers.delete(controller)
        if (pending.get(path) === read) pending.delete(path)
      }),
    }
    activeControllers.add(controller)
    pending.set(path, read)
    active = read
  }

  const read = active
  read.readers++
  return new Promise<T>((resolve, reject) => {
    function done() {
      signal?.removeEventListener('abort', abort)
      read.controller.signal.removeEventListener('abort', abort)
      read.readers--
    }
    function abort() {
      done()
      if (!read.readers) {
        if (pending.get(path) === read) pending.delete(path)
        activeControllers.delete(read.controller)
        read.controller.abort()
      }
      reject(signal?.aborted ? signal.reason : read.controller.signal.reason)
    }
    signal?.addEventListener('abort', abort, { once: true })
    read.controller.signal.addEventListener('abort', abort, { once: true })
    void read.promise.then(data => {
      if (signal?.aborted || read.controller.signal.aborted) return
      done()
      resolve(data as T)
    }, error => {
      if (signal?.aborted || read.controller.signal.aborted) return
      done()
      reject(error)
    })
  })
}
