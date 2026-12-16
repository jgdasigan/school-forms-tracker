import { useEffect, useState, type FormEvent } from 'react'
import { ArrowRight, LogOut } from 'lucide-react'
import { ApiError, api } from '../api'
import {
  attributeLabels, beginCognitoSignIn, completeCognitoPasswordChange, endCognitoSession,
  loadCognitoAccessToken, type RequiredAttribute,
} from '../lib/cognito'
import { EntryLayout } from './EntryLayout'

type Status =
  | { phase: 'checking' }
  | { phase: 'signed-out' }
  | { phase: 'new-password'; attributes: RequiredAttribute[] }
  | { phase: 'signed-in'; message?: string }

async function verifySession(signal?: AbortSignal): Promise<Status> {
  const accessToken = await loadCognitoAccessToken()
  if (!accessToken) return { phase: 'signed-out' }

  try {
    const health = await api<{ status: string }>('/health/authenticated', {
      headers: { Authorization: `Bearer ${accessToken}` },
      signal,
    })
    if (health.status !== 'ok') throw new Error('Unexpected health response.')
    return { phase: 'signed-in' }
  } catch (error) {
    const rejected = error instanceof ApiError && (error.status === 401 || error.status === 403)
    return {
      phase: 'signed-in',
      message: rejected
        ? 'The API did not accept your Cognito access token. Ask the administrator to check the API’s Cognito settings.'
        : 'SMART could not verify your session with the API. Reload this page to retry.',
    }
  }
}

function signInMessage(error: unknown) {
  if (!(error instanceof Error)) return 'Could not sign in. Please try again.'
  switch (error.name) {
    case 'NotAuthorizedException':
    case 'UserNotFoundException':
      return 'That email or password did not work. Ask the school administrator for a new temporary password if needed.'
    case 'InvalidPasswordException':
    case 'PasswordHistoryPolicyViolationException':
      return 'Choose a different password that meets the school’s password policy.'
    case 'PasswordResetRequiredException':
      return 'Ask the school administrator to reset your Cognito password.'
    case 'LimitExceededException':
    case 'TooManyRequestsException':
      return 'Too many attempts. Wait a few minutes before trying again.'
    default:
      return error.name === 'Error' ? error.message : 'Could not sign in. Please try again.'
  }
}

export default function CognitoPilot() {
  const [status, setStatus] = useState<Status>({ phase: 'checking' })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const changingPassword = status.phase === 'new-password'

  useEffect(() => {
    const controller = new AbortController()
    void verifySession(controller.signal).then(result => {
      if (!controller.signal.aborted) setStatus(result)
    }).catch(() => {
      if (!controller.signal.aborted) setStatus({ phase: 'signed-out' })
    })
    return () => controller.abort()
  }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const password = String(form.get('password') ?? '')
    setMessage('')
    if (status.phase === 'new-password' && password !== form.get('confirmPassword')) {
      setMessage('The new passwords do not match.')
      return
    }
    setBusy(true)
    try {
      const step = status.phase === 'new-password'
        ? await completeCognitoPasswordChange(password, Object.fromEntries(
          status.attributes.map(attribute => [attribute, String(form.get(attribute) ?? '').trim()]),
        ))
        : await beginCognitoSignIn(String(form.get('email') ?? ''), password)
      setStatus(step.phase === 'authenticated' ? await verifySession() : step)
    } catch (error) {
      setMessage(signInMessage(error))
    } finally {
      setBusy(false)
    }
  }

  function returnToSignIn() {
    setMessage('')
    setStatus({ phase: 'signed-out' })
  }

  async function signOut() {
    setBusy(true)
    try {
      await endCognitoSession()
      returnToSignIn()
    } catch {
      setMessage('Could not sign out. Please try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <EntryLayout>
      <section className="entry-form panel" aria-busy={status.phase === 'checking' || busy}>
        {status.phase === 'checking' ? (
          <><h2>Sign in</h2><p className="muted" role="status">Checking your sign-in…</p></>
        ) : status.phase !== 'signed-in' ? (
          <>
            <h2>{changingPassword ? 'Create a new password' : 'Sign in'}</h2>
            <p className="muted">{changingPassword
              ? 'Replace the temporary password before you can sign in.'
              : 'Use your school email and password. If this is your first sign-in, use the temporary password from your invitation.'}</p>
            <form key={status.phase} className="login-form" onSubmit={submit}>
              {status.phase === 'new-password'
                ? status.attributes.map(attribute => (
                  <label key={attribute}>{attributeLabels[attribute]}
                    <input name={attribute} type={attribute === 'email' ? 'email' : 'text'} autoComplete={attribute.replace('_', '-')} required />
                  </label>
                ))
                : <label>Email address<input name="email" type="email" autoComplete="username" required /></label>}
              <label>{changingPassword ? 'New password' : 'Password'}
                <input name="password" type="password" autoComplete={changingPassword ? 'new-password' : 'current-password'} maxLength={256} required />
              </label>
              {changingPassword && <label>Confirm new password
                <input name="confirmPassword" type="password" autoComplete="new-password" maxLength={256} required />
              </label>}
              {message && <p className="notice error" role="alert">{message}</p>}
              <button className="button primary" disabled={busy}>
                {busy ? 'Please wait…' : changingPassword ? 'Save password and sign in' : 'Sign in'} <ArrowRight size={17} aria-hidden="true" />
              </button>
              {changingPassword && <button className="button text" type="button" disabled={busy} onClick={returnToSignIn}>Back to sign-in</button>}
            </form>
          </>
        ) : (
          <>
            <h2>{status.message ? 'Could not verify sign-in' : 'Sign-in verified'}</h2>
            <p className="muted">This pilot checks authentication. Student records and SF10 requests are not available here yet.</p>
            <div className="login-form">
              {status.message && <p className="notice error" role="alert">{status.message}</p>}
              {message && <p className="notice error" role="alert">{message}</p>}
              <button type="button" className="button primary" disabled={busy} onClick={() => void signOut()}>
                {busy ? 'Signing out…' : 'Sign out'} <LogOut size={17} aria-hidden="true" />
              </button>
            </div>
          </>
        )}
      </section>
    </EntryLayout>
  )
}
