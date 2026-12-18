import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const vite = await createServer({
  configFile: false,
  envFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())

const { api, cachedStaffRead, refreshStaffRead, setSession } = await vite.ssrLoadModule('/src/api.ts')

function install(t, fetch) {
  setSession('staff-one')
  t.mock.method(globalThis, 'fetch', fetch)
  t.after(() => setSession(null))
}

test('staff reads share an in-flight request without sharing caller cancellation', async t => {
  let release
  const ready = new Promise(resolve => {
    install(t, (_url, init) => new Promise(resolveFetch => {
      release = () => resolveFetch(Response.json(['Academic year']))
      assert.equal(init.cache, 'no-store')
      assert.equal(init.headers.get('Authorization'), 'Bearer staff-one')
      assert.equal(init.signal.aborted, false)
      resolve()
    }))
  })
  const controller = new AbortController()
  const leaving = api('/years', { signal: controller.signal })
  const staying = api('/years')
  await ready
  controller.abort()
  await assert.rejects(leaving, { name: 'AbortError' })
  release()
  assert.deepEqual(await staying, ['Academic year'])
  assert.deepEqual(await api('/years'), ['Academic year'])
  assert.equal(globalThis.fetch.mock.callCount(), 1)
})

test('warm data is immediately available, goes stale, and can be explicitly refreshed', async t => {
  let now = Date.now()
  t.mock.method(Date, 'now', () => now)
  let requests = 0
  install(t, async () => Response.json(++requests))
  const path = '/sections?year_id=2'

  assert.equal(await api(path), 1)
  assert.deepEqual(cachedStaffRead(path), { data: 1, fresh: true })
  now += 31_000
  assert.deepEqual(cachedStaffRead(path), { data: 1, fresh: false })
  assert.equal(await api(path), 2)
  now += 121_000
  assert.equal(cachedStaffRead(path), undefined)
  assert.equal(await api(path), 3)
  refreshStaffRead(path)
  assert.equal(await api(path), 4)
  assert.equal(await api('/sections?year_id=3'), 5)
  assert.equal(await api(path), 4)
})

test('writes invalidate related lists without letting an older read repopulate them', async t => {
  let completeOldRead
  let started
  const oldReadStarted = new Promise(resolve => { started = resolve })
  let reads = 0
  install(t, async (url, init) => {
    if (init.method === 'PATCH') return Response.json({ status: 'Processing' })
    if (url.endsWith('/planner/tasks')) return Response.json(['Task'])
    if (++reads === 1) return new Promise(resolve => {
      completeOldRead = () => resolve(Response.json(['Pending']))
      started()
    })
    return Response.json(['Processing'])
  })

  await api('/planner/tasks')
  const oldRead = api('/requests?status=Processing')
  await oldReadStarted
  await api('/requests/7', { method: 'PATCH' })
  assert.deepEqual(await api('/requests?status=Processing'), ['Processing'])
  completeOldRead()
  assert.deepEqual(await oldRead, ['Pending'])
  assert.deepEqual(await api('/requests?status=Processing'), ['Processing'])
  assert.deepEqual(await api('/planner/tasks'), ['Task'])
  assert.equal(globalThis.fetch.mock.callCount(), 4)
})

test('signing out clears the cache and sensitive or explicitly authorized reads bypass it', async t => {
  let reads = 0
  install(t, async (_url, init) => Response.json({ request: ++reads, authorization: init.headers.get('Authorization') }))
  assert.equal((await api('/years')).request, 1)
  assert.equal((await api('/years', { headers: { Authorization: 'Bearer explicit' } })).authorization, 'Bearer explicit')
  assert.equal((await api('/years')).request, 1)
  for (const path of ['/public/requests/options', '/requests/7/delivery', '/requests/7/release-readiness']) {
    const first = await api(path)
    const second = await api(path)
    assert.ok(second.request > first.request)
    assert.equal(cachedStaffRead(path), undefined)
  }
  setSession(null)
  assert.equal(cachedStaffRead('/years'), undefined)
  setSession('staff-two')
  assert.equal((await api('/years')).authorization, 'Bearer staff-two')
})

test('switching sessions cancels even reads detached by an invalidation', async t => {
  let finish
  let start
  const started = new Promise(resolve => { start = resolve })
  install(t, async (_url, init) => {
    if (init.headers.get('Authorization') === 'Bearer staff-two') return Response.json(['New session'])
    return new Promise(resolve => {
      finish = () => resolve(Response.json(['Previous session']))
      start()
    })
  })

  const previous = api('/sections')
  await started
  refreshStaffRead('/sections')
  setSession('staff-two')
  await assert.rejects(previous, { name: 'AbortError' })
  finish()
  assert.deepEqual(await api('/sections'), ['New session'])
  assert.deepEqual(cachedStaffRead('/sections'), { data: ['New session'], fresh: true })
})

test('a partially completed staff invitation invalidates the directory', async t => {
  let provisioned = false
  install(t, async (_url, init) => {
    if (init.method === 'POST') {
      provisioned = true
      return Response.json({ detail: 'The account was created, but the invitation could not be sent.' }, { status: 502 })
    }
    return Response.json(provisioned ? ['Pending adviser'] : [])
  })

  assert.deepEqual(await api('/staff/directory'), [])
  await assert.rejects(api('/staff/invitations', { method: 'POST' }), { status: 502 })
  assert.deepEqual(await api('/staff/directory'), ['Pending adviser'])
})
