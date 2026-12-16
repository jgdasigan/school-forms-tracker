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
    window: { configurable: true, value: { sessionStorage: storage } },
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

  globalThis.fetch.mock.mockImplementation(async (input, options) => {
    const request = new Request(input, options)
    if (request.url === `${apiUrl}/api/auth/me`) {
      assert.equal(request.headers.get('Authorization'), `Bearer ${accessToken}`)
      requests.push('staff-profile')
      return Response.json(profile)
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
  const { setSession } = await vite.ssrLoadModule('/src/api.ts')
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
  await cognito.endCognitoSession()
  await assert.rejects(cognito.cognitoApi('/auth/me'), cognito.CognitoSessionMissing)
  assert.deepEqual(requests, ['AWSCognitoIdentityProviderService.InitiateAuth', 'PASSWORD_VERIFIER', 'NEW_PASSWORD_REQUIRED', 'staff-profile'])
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
