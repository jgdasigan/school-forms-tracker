import { useEffect, useState } from 'react'
import { ArrowRight, LogOut } from 'lucide-react'
import { ApiError, api } from '../api'
import {
  beginCognitoSignIn, endCognitoSession, loadCognitoSession, onCognitoSessionExpired,
} from '../lib/cognito'
import { EntryLayout } from './EntryLayout'

type Status =
  | { phase: 'checking' }
  | { phase: 'signed-out'; message?: string }
  | { phase: 'signed-in'; message?: string }

export default function CognitoPilot() {
  const [status, setStatus] = useState<Status>({ phase: 'checking' })
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let stopWatching: (() => void) | undefined

    async function checkSession() {
      let session
      try {
        session = await loadCognitoSession()
      } catch {
        if (!controller.signal.aborted) {
          setStatus({ phase: 'signed-out', message: 'SMART could not complete Cognito sign-in. Please try again.' })
        }
        return
      }
      if (controller.signal.aborted) return
      if (!session) {
        setStatus({ phase: 'signed-out' })
        return
      }
      stopWatching = onCognitoSessionExpired(() => {
        controller.abort()
        setStatus({ phase: 'signed-out', message: 'Your session expired. Please sign in again.' })
      })

      try {
        const health = await api<{ status: string }>('/health/authenticated', {
          headers: { Authorization: `Bearer ${session.access_token}` },
          signal: controller.signal,
        })
        if (health.status !== 'ok') throw new Error('Unexpected health response.')
        if (!controller.signal.aborted) setStatus({ phase: 'signed-in' })
      } catch (error) {
        if (controller.signal.aborted) return
        const rejected = error instanceof ApiError && (error.status === 401 || error.status === 403)
        const message = rejected
          ? 'The API did not accept your Cognito access token. Sign out and check the app client and allowed scope.'
          : 'SMART could not verify your session with the API. Reload this page to retry.'
        setStatus({ phase: 'signed-in', message })
      }
    }

    void checkSession()
    return () => {
      controller.abort()
      stopWatching?.()
    }
  }, [])

  async function signIn() {
    setBusy(true)
    setStatus({ phase: 'signed-out' })
    try {
      await beginCognitoSignIn()
    } catch {
      setStatus({ phase: 'signed-out', message: 'Could not open Cognito sign-in. Check the Amplify and Cognito settings.' })
      setBusy(false)
    }
  }

  async function signOut() {
    setBusy(true)
    try {
      await endCognitoSession()
    } catch {
      setStatus({ phase: 'signed-out', message: 'Could not reach the Cognito sign-out page.' })
      setBusy(false)
    }
  }

  return (
    <EntryLayout>
      <section className="entry-form panel" aria-busy={status.phase === 'checking' || busy}>
        {status.phase === 'checking' ? (
          <><h2>Sign in</h2><p className="muted" role="status">Checking your sign-in…</p></>
        ) : status.phase === 'signed-out' ? (
          <>
            <h2>Sign in</h2>
            <p className="muted">Use your school account to sign in securely.</p>
            <div className="login-form">
              {status.message && <p className="notice error" role="alert">{status.message}</p>}
              <button type="button" className="button primary" disabled={busy} onClick={() => void signIn()}>
                {busy ? 'Opening sign-in…' : 'Sign in with Cognito'} <ArrowRight size={17} aria-hidden="true" />
              </button>
            </div>
          </>
        ) : (
          <>
            <h2>{status.message ? 'Could not verify sign-in' : 'Sign-in verified'}</h2>
            <p className="muted">This pilot checks authentication. Student records and SF10 requests are not available here yet.</p>
            <div className="login-form">
              {status.message && <p className="notice error" role="alert">{status.message}</p>}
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
