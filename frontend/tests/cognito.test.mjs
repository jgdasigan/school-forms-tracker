import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const poolId = 'ap-southeast-2_Example'
const endpoint = 'https://cognito-idp.ap-southeast-2.amazonaws.com'
const apiUrl = 'https://api.example'
const clientId = 'examplepublicclient'

const vite = await createServer({
  configFile: false,
  envFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  define: {
    'import.meta.env.VITE_COGNITO_USER_POOL_ID': JSON.stringify(poolId),
    'import.meta.env.VITE_COGNITO_CLIENT_ID': JSON.stringify(clientId),
    'import.meta.env.VITE_API_URL': JSON.stringify(apiUrl),
  },
})
after(() => vite.close())

function installBrowser(t) {
  const data = new Map()
  const storage = {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
    clear: () => data.clear(),
  }
  const globals = ['window', 'sessionStorage'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  Object.defineProperties(globalThis, {
    window: { configurable: true, value: Object.assign(new EventTarget(), { sessionStorage: storage }) },
    sessionStorage: { configurable: true, value: storage },
  })
  t.mock.method(globalThis, 'fetch')
  t.after(() => {
    for (const [key, descriptor] of globals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else delete globalThis[key]
    }
  })
}

test('first-login password change allows the Cognito access token to open the staff workspace', async t => {
  installBrowser(t)
  const requests = []
  const email = 'teacher@example.test'
  const temporaryPassword = 'ExampleTemp1!'
  const newPassword = 'ExampleNew2!'
  const claims = { sub: 'synthetic-user', username: email, iat: Date.now() / 1000, exp: Date.now() / 1000 + 300 }
  const encode = payload => Buffer.from(JSON.stringify(payload)).toString('base64url')
  const jwt = extra => `${encode({ alg: 'RS256' })}.${encode({ ...claims, ...extra })}.test-signature`
  const accessToken = jwt({ token_use: 'access', scope: 'aws.cognito.signin.user.admin' })
  const profile = { id: claims.sub, email, name: 'Test Teacher', role: 'adviser' }
  const uploaded = []
  let followupCalls = 0
  const previousXhr = Object.getOwnPropertyDescriptor(globalThis, 'XMLHttpRequest')
  Object.defineProperty(globalThis, 'XMLHttpRequest', { configurable: true, value: class {
    upload = {}
    headers = new Headers()
    open(method, url) {
      assert.equal(method, 'POST')
      assert.equal(url, 'https://files.example')
    }
    setRequestHeader(name, value) { this.headers.set(name, value) }
    getResponseHeader() { return null }
    send(body) {
      assert.equal(this.headers.has('Authorization'), false)
      assert.equal(body.get('key'), 'uploads/signed')
      uploaded.push(body.get('file'))
      requests.push('upload-to-s3')
      this.upload.onprogress({ lengthComputable: true, loaded: 4, total: 8 })
      this.status = 204
      this.onload()
      this.onloadend()
    }
  } })
  t.after(() => {
    if (previousXhr) Object.defineProperty(globalThis, 'XMLHttpRequest', previousXhr)
    else delete globalThis.XMLHttpRequest
  })

  globalThis.fetch.mock.mockImplementation(async (input, options) => {
    const request = new Request(input, options)
    if (request.url === `${apiUrl}/api/auth/me`) {
      assert.equal(request.headers.get('Authorization'), `Bearer ${accessToken}`)
      requests.push('staff-profile')
      return Response.json(profile)
    }
    if (request.url === `${apiUrl}/api/transfers`) {
      assert.equal(request.headers.get('Authorization'), `Bearer ${accessToken}`)
      assert.deepEqual(await request.json(), {
        purpose: 'spreadsheet', filename: 'grades.xlsx', content_type: 'application/octet-stream', size: 8,
      })
      requests.push('new-upload')
      return Response.json({
        url: 'https://files.example', fields: { key: 'uploads/signed' }, upload_id: 'signed', expires_in: 300,
      })
    }
    if (request.url === `${apiUrl}/api/sections/1/grades/import?term=1`) {
      assert.equal(request.headers.get('Authorization'), `Bearer ${accessToken}`)
      assert.equal((await request.formData()).get('file'), 'signed')
      requests.push('import-grades')
      return Response.json({ updated: 1 })
    }
    if (request.url === `${apiUrl}/api/sections/1/grades/import-workbook`) {
      assert.equal(request.headers.get('Authorization'), `Bearer ${accessToken}`)
      assert.equal((await request.formData()).get('file'), 'signed')
      requests.push('process-workbook')
      if (++followupCalls === 2) {
        return Response.json({ detail: { code: 'upload_unavailable', message: 'Upload expired.' } }, { status: 409 })
      }
      return Response.json({ updated: 1 })
    }
    assert.equal(new URL(request.url).origin, endpoint)
    const operation = request.headers.get('x-amz-target')
    const payload = await request.json()
    requests.push(payload.ChallengeName ?? operation)
    assert.equal(payload.ClientId, clientId)
    if (operation.endsWith('.InitiateAuth')) {
      assert.equal(payload.AuthFlow, 'USER_SRP_AUTH')
      assert.equal(payload.AuthParameters.USERNAME, email)
      assert.match(payload.AuthParameters.SRP_A, /^[0-9a-f]+$/i)
      assert.equal(JSON.stringify(payload).includes(temporaryPassword), false)
      return Response.json({
        ChallengeName: 'PASSWORD_VERIFIER',
        Session: 'srp-session',
        ChallengeParameters: {
          USERNAME: email, USER_ID_FOR_SRP: email, SRP_B: '02', SALT: '01', SECRET_BLOCK: 'AQIDBA==',
        },
      })
    }
    if (payload.ChallengeName === 'PASSWORD_VERIFIER') {
      assert.equal(payload.Session, 'srp-session')
      assert.ok(payload.ChallengeResponses.PASSWORD_CLAIM_SIGNATURE)
      assert.equal(JSON.stringify(payload).includes(temporaryPassword), false)
      return Response.json({
        ChallengeName: 'NEW_PASSWORD_REQUIRED',
        Session: 'password-change-session',
        ChallengeParameters: { requiredAttributes: '["userAttributes.given_name","userAttributes.family_name"]' },
      })
    }
    assert.equal(payload.ChallengeName, 'NEW_PASSWORD_REQUIRED')
    assert.equal(payload.Session, 'password-change-session')
    assert.equal(payload.ChallengeResponses.NEW_PASSWORD, newPassword)
    assert.equal(payload.ChallengeResponses['userAttributes.given_name'], 'Test')
    assert.equal(payload.ChallengeResponses['userAttributes.family_name'], 'Teacher')
    return Response.json({
      AuthenticationResult: {
        AccessToken: accessToken,
        IdToken: jwt({ token_use: 'id' }),
        RefreshToken: 'test-refresh-token',
      },
    })
  })

  const cognito = await vite.ssrLoadModule('/src/lib/cognito.ts')
  const { api, setSession } = await vite.ssrLoadModule('/src/api.ts')
  setSession('local-session-token')
  t.after(() => setSession(null))
  await assert.rejects(cognito.cognitoApi('/auth/me'), cognito.CognitoSessionMissing)
  assert.deepEqual(await cognito.beginCognitoSignIn(email, temporaryPassword), {
    phase: 'new-password', attributes: ['given_name', 'family_name'],
  })
  assert.equal(await cognito.loadCognitoAccessToken(), null)
  assert.deepEqual(await cognito.completeCognitoPasswordChange(newPassword, { given_name: 'Test', family_name: 'Teacher' }), {
    phase: 'authenticated',
  })
  assert.equal(await cognito.loadCognitoAccessToken(), accessToken)
  assert.deepEqual(await cognito.cognitoApi('/auth/me'), profile)
  assert.deepEqual(await api('/auth/me'), profile)
  const form = new FormData()
  form.append('file', new Blob(['workbook'], { type: 'application/octet-stream' }), 'grades.xlsx')
  const progress = []
  const options = { method: 'POST', body: form, onUploadProgress: step => progress.push(step) }
  assert.deepEqual(await api('/sections/1/grades/import?term=1', options), { updated: 1 })
  assert.deepEqual(progress.splice(0), [
    { phase: 'preparing' }, { phase: 'uploading' }, { phase: 'uploading', percent: 50 }, { phase: 'processing' },
  ])
  const followup = () => api('/sections/1/grades/import-workbook', options)
  await followup()
  assert.deepEqual(progress.splice(0), [{ phase: 'preparing' }, { phase: 'processing' }])
  await assert.rejects(followup(), { status: 409, message: 'Upload expired.' })
  await followup()
  assert.deepEqual(await Promise.all(uploaded.map(file => file.text())), ['workbook', 'workbook'])
  await cognito.endCognitoSession()
  await assert.rejects(cognito.cognitoApi('/auth/me'), cognito.CognitoSessionMissing)
  assert.deepEqual(requests, [
    'AWSCognitoIdentityProviderService.InitiateAuth', 'PASSWORD_VERIFIER', 'NEW_PASSWORD_REQUIRED',
    'staff-profile', 'staff-profile', 'new-upload', 'upload-to-s3', 'import-grades',
    'process-workbook', 'process-workbook', 'new-upload', 'upload-to-s3', 'process-workbook',
  ])
})

test('a protected health request uses the explicit Cognito token without touching local sign-in', async t => {
  installBrowser(t)
  globalThis.fetch.mock.mockImplementation(async (url, options) => {
    if (url === `${apiUrl}/api/health/authenticated`) {
      assert.equal(options.headers.get('Authorization'), 'Bearer cognito-access-token')
      return Response.json({}, { status: 401 })
    }
    assert.fail(`Unexpected fetch to ${url}`)
  })
  const { api, setSession, hasSession } = await vite.ssrLoadModule('/src/api.ts')
  setSession('local-session-token')

  await assert.rejects(api('/health/authenticated', {
    headers: { Authorization: 'Bearer cognito-access-token' },
  }), { status: 401 })
  assert.equal(hasSession(), true)
  await assert.rejects(api('/auth/me'), { status: 401 })
})

test('public SF10 download does not send an authorization header to API Gateway or S3', async t => {
  installBrowser(t)
  globalThis.fetch.mock.mockImplementation(async (input, options) => {
    const request = new Request(input, options)
    assert.equal(request.headers.get('Authorization'), null)
    if (request.url === `${apiUrl}/api/public/requests/pdf`) {
      return Response.json({ url: 'https://files.example/download' })
    }
    assert.equal(request.url, 'https://files.example/download')
    return new Response('%PDF-synthetic', { headers: { 'Content-Type': 'application/pdf' } })
  })
  const { apiBlob } = await vite.ssrLoadModule('/src/api.ts')
  const pdf = await apiBlob('/public/requests/pdf', { method: 'POST', body: '{"ticket":"XYZ-12345","access_code":"example"}' })
  assert.equal(await pdf.text(), '%PDF-synthetic')
})

test('a throttled authenticated read retries once and preserves its credentials', async t => {
  installBrowser(t)
  let requests = 0
  globalThis.fetch.mock.mockImplementation(async (url, options) => {
    assert.equal(url, `${apiUrl}/api/sections/1/students`)
    assert.equal(options.headers.get('Authorization'), 'Bearer cognito-access-token')
    return ++requests === 1
      ? Response.json({}, { status: 429, headers: { 'Retry-After': '0' } })
      : Response.json([{ id: 1 }])
  })
  const { api } = await vite.ssrLoadModule('/src/api.ts')
  assert.deepEqual(await api('/sections/1/students', {
    headers: { Authorization: 'Bearer cognito-access-token' },
  }), [{ id: 1 }])
  assert.equal(requests, 2)
})

test('read retries stop at one and skip public requests, writes, and long retry windows', async t => {
  installBrowser(t)
  let retryAfter = '0'
  globalThis.fetch.mock.mockImplementation(async () => Response.json({}, {
    status: 429, headers: { 'Retry-After': retryAfter },
  }))
  const { api } = await vite.ssrLoadModule('/src/api.ts')
  const headers = { Authorization: 'Bearer cognito-access-token' }
  await assert.rejects(api('/sections/1/students', { headers }), { status: 429 })
  assert.equal(globalThis.fetch.mock.callCount(), 2)
  await assert.rejects(api('/sections/1/masterlist', { headers, method: 'POST' }), { status: 429 })
  assert.equal(globalThis.fetch.mock.callCount(), 3)
  await assert.rejects(api('/health', { headers }), { status: 429 })
  assert.equal(globalThis.fetch.mock.callCount(), 4)
  retryAfter = '60'
  await assert.rejects(api('/sections/1/students', { headers }), { status: 429 })
  assert.equal(globalThis.fetch.mock.callCount(), 5)
})

test('navigation aborts a pending throttle retry', async t => {
  installBrowser(t)
  const controller = new AbortController()
  globalThis.fetch.mock.mockImplementation(async () => {
    setTimeout(() => controller.abort(), 0)
    return Response.json({}, { status: 429, headers: { 'Retry-After': '1' } })
  })
  const { api } = await vite.ssrLoadModule('/src/api.ts')
  await assert.rejects(api('/sections/1/students', {
    headers: { Authorization: 'Bearer cognito-access-token' }, signal: controller.signal,
  }), { name: 'AbortError' })
  assert.equal(globalThis.fetch.mock.callCount(), 1)
})
