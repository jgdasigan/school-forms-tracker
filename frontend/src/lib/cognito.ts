import { UserManager, WebStorageStateStore, type User } from 'oidc-client-ts'

const issuer = import.meta.env.VITE_COGNITO_ISSUER?.trim()
const clientId = import.meta.env.VITE_COGNITO_CLIENT_ID?.trim()
const scope = import.meta.env.VITE_COGNITO_SCOPE?.trim() || 'openid'
const callbackParameters = ['code', 'state', 'error', 'error_description', 'error_uri', 'iss', 'session_state']

let manager: UserManager | undefined
let callback: Promise<User> | undefined

function appUrl() {
  return new URL(import.meta.env.BASE_URL, window.location.origin).href
}

function getManager() {
  if (!issuer || !clientId) throw new Error('SMART is missing its Cognito issuer or app client ID.')
  if (!import.meta.env.VITE_API_URL?.trim()) throw new Error('SMART is missing its API URL.')

  if (!manager) {
    const store = new WebStorageStateStore({ store: window.sessionStorage, prefix: 'smart.cognito.' })
    manager = new UserManager({
      authority: issuer,
      client_id: clientId,
      redirect_uri: appUrl(),
      response_type: 'code',
      scope: scope === 'openid' ? scope : `openid ${scope}`,
      stateStore: store,
      userStore: store,
      automaticSilentRenew: false,
      monitorSession: false,
      loadUserInfo: false,
      requestTimeoutInSeconds: 15,
    })
  }
  return manager
}

export async function beginCognitoSignIn() {
  await getManager().signinRedirect()
}

export async function loadCognitoSession() {
  const client = getManager()
  const url = new URL(window.location.href)
  const isCallback = url.searchParams.has('code') || url.searchParams.has('error')

  if (isCallback && !callback) {
    // Strict Mode can mount twice, but an authorization code can only be redeemed once.
    callback = client.signinRedirectCallback(url.href).finally(() => {
      for (const key of callbackParameters) url.searchParams.delete(key)
      window.history.replaceState(window.history.state, '', url.href)
    })
  }
  const user = await (isCallback ? callback : client.getUser())
  if (user?.expired) {
    await client.removeUser()
    return null
  }
  return user ?? null
}

export function onCognitoSessionExpired(callback: () => void) {
  return getManager().events.addAccessTokenExpired(callback)
}

export async function endCognitoSession() {
  const client = getManager()
  await client.revokeTokens(['refresh_token']).catch(() => {
    // A revocation failure must not stop local sign-out.
  })
  await client.removeUser()
  const authorizationEndpoint = await client.metadataService.getAuthorizationEndpoint()
  const logoutUrl = new URL('/logout', authorizationEndpoint)
  logoutUrl.searchParams.set('client_id', client.settings.client_id)
  logoutUrl.searchParams.set('logout_uri', appUrl())
  window.location.assign(logoutUrl.href)
}
