import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { after, test } from 'node:test'
import { InMemoryWebStorage } from 'oidc-client-ts'
import { createServer } from 'vite'

const appUrl = 'https://smart.example/'
const issuer = 'https://identity.example/pool'
const hosted = 'https://login.example'
const apiUrl = 'https://api.example'
const clientId = 'public-test-client'

const vite = await createServer({
  configFile: false,
  envFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  define: {
    'import.meta.env.VITE_COGNITO_ISSUER': JSON.stringify(issuer),
    'import.meta.env.VITE_COGNITO_CLIENT_ID': JSON.stringify(clientId),
    'import.meta.env.VITE_API_URL': JSON.stringify(apiUrl),
  },
})
after(() => vite.close())

function installBrowser(t, url = appUrl) {
  const browser = new EventTarget()
  let address = new URL(url)
  browser.location = {
    get href() { return address.href },
    get origin() { return address.origin },
    assign(value) {
      address = new URL(value)
      browser.dispatchEvent(new Event('pageshow'))
    },
  }
  browser.history = { replaceState: (_, __, value) => { address = new URL(value) } }
  browser.sessionStorage = new InMemoryWebStorage()
  browser.self = browser
  t.mock.method(globalThis, 'fetch')
  const globals = ['window', 'sessionStorage'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  Object.defineProperties(globalThis, {
    window: { configurable: true, value: browser },
    sessionStorage: { configurable: true, value: browser.sessionStorage },
  })
  t.after(() => {
    for (const [key, descriptor] of globals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else delete globalThis[key]
    }
  })
  return browser
}

test('hosted sign-in uses PKCE, redeems the callback once, and signs out through Cognito', async t => {
  const browser = installBrowser(t)
  let authorization
  let tokenRequests = 0
  let revoked = false
  globalThis.fetch.mock.mockImplementation(async (url, options) => {
    if (url === `${issuer}/.well-known/openid-configuration`) {
      return Response.json({
        issuer,
        authorization_endpoint: `${hosted}/oauth2/authorize`,
        token_endpoint: `${hosted}/oauth2/token`,
        revocation_endpoint: `${hosted}/oauth2/revoke`,
      })
    }
    if (url === `${hosted}/oauth2/token`) {
      tokenRequests++
      const form = new URLSearchParams(options.body)
      assert.equal(form.get('grant_type'), 'authorization_code')
      assert.equal(form.get('code'), 'one-time-code')
      assert.equal(form.get('redirect_uri'), appUrl)
      assert.equal(form.has('client_secret'), false)
      assert.equal(createHash('sha256').update(form.get('code_verifier')).digest('base64url'), authorization.searchParams.get('code_challenge'))
      const claims = { sub: 'synthetic-user', nonce: authorization.searchParams.get('nonce'), iss: issuer, aud: clientId }
      const encode = payload => Buffer.from(JSON.stringify(payload)).toString('base64url')
      return Response.json({
        access_token: 'test-access-token',
        token_type: 'Bearer',
        refresh_token: 'test-refresh-token',
        id_token: `${encode({ alg: 'RS256' })}.${encode(claims)}.test-signature`,
        scope: 'openid',
        expires_in: 5,
      })
    }
    if (url === `${hosted}/oauth2/revoke`) {
      assert.equal(new URLSearchParams(options.body).get('token'), 'test-refresh-token')
      revoked = true
      return new Response(null, { status: 200 })
    }
    assert.fail(`Unexpected request: ${url}`)
  })

  const cognito = await vite.ssrLoadModule('/src/lib/cognito.ts')
  await cognito.beginCognitoSignIn()
  authorization = new URL(browser.location.href)
  assert.equal(authorization.origin + authorization.pathname, `${hosted}/oauth2/authorize`)
  assert.equal(authorization.searchParams.get('redirect_uri'), appUrl)
  assert.equal(authorization.searchParams.get('response_type'), 'code')
  assert.equal(authorization.searchParams.get('scope'), 'openid')
  assert.equal(authorization.searchParams.get('code_challenge_method'), 'S256')

  const callback = new URL(appUrl)
  callback.searchParams.set('code', 'one-time-code')
  callback.searchParams.set('state', authorization.searchParams.get('state'))
  callback.searchParams.set('keep', 'yes')
  browser.location.assign(callback.href)

  const sessions = await Promise.all([cognito.loadCognitoSession(), cognito.loadCognitoSession()])
  assert.deepEqual(sessions.map(session => session.access_token), ['test-access-token', 'test-access-token'])
  assert.equal(tokenRequests, 1)
  assert.equal(browser.location.href, `${appUrl}?keep=yes`)

  await cognito.endCognitoSession()
  const logout = new URL(browser.location.href)
  assert.equal(logout.origin + logout.pathname, `${hosted}/logout`)
  assert.equal(logout.searchParams.get('client_id'), clientId)
  assert.equal(logout.searchParams.get('logout_uri'), appUrl)
  assert.equal(revoked, true)
  assert.equal(await cognito.loadCognitoSession(), null)
})

test('a callback without matching state is rejected and removed from the URL', async t => {
  const browser = installBrowser(t, `${appUrl}?code=unexpected&state=unknown`)
  globalThis.fetch.mock.mockImplementation(async url => assert.fail(`Unexpected request: ${url}`))
  const cognito = await vite.ssrLoadModule('/src/lib/cognito.ts?invalid-callback')

  await assert.rejects(cognito.loadCognitoSession(), /No matching state/)
  assert.equal(browser.location.href, appUrl)
})

test('a protected health request uses the explicit Cognito token without touching local sign-in', async t => {
  installBrowser(t)
  globalThis.fetch.mock.mockImplementation(async (url, options) => {
    if (url === `${apiUrl}/api/health/authenticated`) {
      assert.equal(options.headers.get('Authorization'), 'Bearer cognito-access-token')
      return Response.json({}, { status: 401 })
    }
    assert.equal(url, `${apiUrl}/api/auth/me`)
    assert.equal(options.headers.get('Authorization'), 'Bearer local-session-token')
    return Response.json({ id: 1 })
  })
  const { api, setSession, hasSession } = await vite.ssrLoadModule('/src/api.ts')
  setSession('local-session-token')

  await assert.rejects(api('/health/authenticated', {
    headers: { Authorization: 'Bearer cognito-access-token' },
  }), { status: 401 })
  assert.equal(hasSession(), true)
  assert.deepEqual(await api('/auth/me'), { id: 1 })
})
