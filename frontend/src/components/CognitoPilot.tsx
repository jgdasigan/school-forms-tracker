import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, ArrowUpRight, LogOut } from 'lucide-react'
import { ApiError, type User } from '../api'
import {
  attributeLabels, beginCognitoSignIn, cognitoApi, CognitoSessionMissing, completeCognitoPasswordChange,
  endCognitoSession, type RequiredAttribute,
} from '../lib/cognito'
import { EntryLayout } from './EntryLayout'
import { LoadingStatus } from './LoadingStatus'
import { PasswordField } from './PasswordField'

type Status =
  | { phase: 'checking' }
  | { phase: 'signed-out' }
  | { phase: 'new-password'; attributes: RequiredAttribute[] }
  | { phase: 'blocked'; message: string }
  | { phase: 'signed-in'; user: User }

async function openWorkspace(signal?: AbortSignal): Promise<Status> {
  try {
    return { phase: 'signed-in', user: await cognitoApi<User>('/auth/me', { signal }) }
  } catch (error) {
    if (error instanceof CognitoSessionMissing) return { phase: 'signed-out' }
    return {
      phase: 'blocked',
      message: error instanceof ApiError && error.status === 403
        ? error.message
        : 'SMART could not open your workspace. Check your connection or ask the administrator to verify the workspace API deployment.',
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

export default function CognitoWorkspace({ children }: {
  children: (user: User, onLogout: () => Promise<void>, request: typeof cognitoApi) => ReactNode
}) {
  const [status, setStatus] = useState<Status>({ phase: 'checking' })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const changingPassword = status.phase === 'new-password'

  useEffect(() => {
    const controller = new AbortController()
    function expire() {
      setMessage('Your session expired. Please sign in again.')
      setStatus({ phase: 'signed-out' })
    }
    window.addEventListener('rapid:session-expired', expire)
    void openWorkspace(controller.signal).then(result => {
      if (!controller.signal.aborted) setStatus(result)
    }).catch(() => {
      if (!controller.signal.aborted) setStatus({ phase: 'signed-out' })
    })
    return () => {
      controller.abort()
      window.removeEventListener('rapid:session-expired', expire)
    }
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
      setStatus(step.phase === 'authenticated' ? await openWorkspace() : step)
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

  async function closeSession() {
    await endCognitoSession()
    returnToSignIn()
    window.location.hash = '#/overview'
  }

  async function signOut() {
    setBusy(true)
    try {
      await closeSession()
    } catch {
      setMessage('Could not sign out. Please try again.')
    } finally {
      setBusy(false)
    }
  }

  if (status.phase === 'checking') {
    return <LoadingStatus className="app-loading">Checking your sign-in…</LoadingStatus>
  }

  if (status.phase === 'signed-in') return children(status.user, closeSession, cognitoApi)

  return (
    <EntryLayout>
      <section className="entry-form panel" aria-busy={busy}>
        {status.phase !== 'blocked' ? (
          <>
            <h2>{changingPassword ? 'Create a new password' : 'Sign in'}</h2>
            <p className="muted">{changingPassword
              ? 'Replace the temporary password before you can sign in.'
              : 'Use your school email and password. If this is your first sign-in, use the temporary password from your invitation.'}</p>
            <form key={status.phase} className={`login-form${changingPassword ? ' login-form--new-password' : ''}`} onSubmit={submit}>
              {status.phase === 'new-password'
                ? status.attributes.map(attribute => (
                  <label key={attribute}>{attributeLabels[attribute]}
                    <input name={attribute} type={attribute === 'email' ? 'email' : 'text'} autoComplete={attribute.replace('_', '-')} required />
                  </label>
                ))
                : <label>Email address<input name="email" type="email" autoComplete="username" required /></label>}
              <PasswordField label={changingPassword ? 'New password' : 'Password'} name="password" maxLength={256}
                autoComplete={changingPassword ? 'new-password' : 'current-password'} showRequirements={changingPassword} />
              {changingPassword && <PasswordField label="Confirm new password" name="confirmPassword" autoComplete="new-password" maxLength={256} />}
              {message && <p className="notice error" role="alert">{message}</p>}
              <button className="button primary" disabled={busy}>
                {busy ? 'Please wait…' : changingPassword ? 'Save password and sign in' : 'Sign in'} <ArrowRight size={17} aria-hidden="true" />
              </button>
              {changingPassword && <button className="button text" type="button" disabled={busy} onClick={returnToSignIn}>Back to sign-in</button>}
            </form>
          </>
        ) : (
          <>
            <h2>Could not open your workspace</h2>
            <p className="notice error" role="alert">{status.message}</p>
            <div className="login-form">
              {message && <p className="notice error" role="alert">{message}</p>}
              <button type="button" className="button primary" disabled={busy} onClick={() => void signOut()}>
                {busy ? 'Signing out…' : 'Sign out'} <LogOut size={17} aria-hidden="true" />
              </button>
            </div>
          </>
        )}
        {status.phase === 'signed-out' && <nav className="entry-footer" aria-label="SF10 requests">
          <a href="#/request">Submit an SF10 request <ArrowUpRight size={14} aria-hidden="true" /></a>
          <a href="#/request-status">Check request status <ArrowUpRight size={14} aria-hidden="true" /></a>
        </nav>}
      </section>
    </EntryLayout>
  )
}
