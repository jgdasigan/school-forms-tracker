import { Amplify } from 'aws-amplify'
import { confirmSignIn, fetchAuthSession, signIn, signOut, type SignInOutput } from 'aws-amplify/auth'
import { cognitoUserPoolsTokenProvider } from 'aws-amplify/auth/cognito'
import { sessionStorage } from 'aws-amplify/utils'
import { ApiError, api, clearStaffReadCache } from '../api'

export const attributeLabels = {
  email: 'Email address',
  given_name: 'First name',
  family_name: 'Last name',
}
export type RequiredAttribute = keyof typeof attributeLabels
export type CognitoStep = { phase: 'authenticated' } | { phase: 'new-password'; attributes: RequiredAttribute[] }

let configured = false

function configureCognito() {
  if (configured) return
  const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID?.trim()
    || import.meta.env.VITE_COGNITO_ISSUER?.trim().replace(/\/+$/, '').split('/').at(-1)
  const userPoolClientId = import.meta.env.VITE_COGNITO_CLIENT_ID?.trim()
  if (!userPoolId || !userPoolClientId || !import.meta.env.VITE_API_URL?.trim()) {
    throw new Error('SMART is missing its Cognito or API configuration.')
  }
  Amplify.configure({ Auth: { Cognito: { userPoolId, userPoolClientId } } })
  cognitoUserPoolsTokenProvider.setKeyValueStorage(sessionStorage)
  configured = true
}

function isSupportedAttribute(attribute: string): attribute is RequiredAttribute {
  return Object.hasOwn(attributeLabels, attribute)
}

function getStep(result: SignInOutput): CognitoStep {
  if (result.isSignedIn) return { phase: 'authenticated' }
  if (result.nextStep.signInStep === 'CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED') {
    const attributes = result.nextStep.missingAttributes ?? []
    if (attributes.every(isSupportedAttribute)) return { phase: 'new-password', attributes }
    throw new Error('Ask the school administrator to fill in the required profile details in Cognito.')
  }
  throw new Error('This account requires an additional Cognito step. Contact the school administrator.')
}

export async function beginCognitoSignIn(email: string, password: string) {
  clearStaffReadCache()
  configureCognito()
  return getStep(await signIn({ username: email.trim(), password, options: { authFlowType: 'USER_SRP_AUTH' } }))
}

export async function completeCognitoPasswordChange(password: string, userAttributes: Partial<Record<RequiredAttribute, string>>) {
  configureCognito()
  return getStep(await confirmSignIn({ challengeResponse: password, options: { userAttributes } }))
}

export async function loadCognitoAccessToken() {
  configureCognito()
  return (await fetchAuthSession()).tokens?.accessToken.toString() ?? null
}

export class CognitoSessionMissing extends ApiError {
  constructor() {
    super(401, 'Your session expired. Please sign in again.')
  }
}

export async function cognitoApi<T>(path: string, options?: RequestInit): Promise<T> {
  const token = await loadCognitoAccessToken()
  if (!token) {
    clearStaffReadCache()
    throw new CognitoSessionMissing()
  }
  const headers = new Headers(options?.headers)
  headers.set('Authorization', `Bearer ${token}`)
  return api<T>(path, { ...options, headers })
}

export async function endCognitoSession() {
  configureCognito()
  await signOut()
  clearStaffReadCache()
}
