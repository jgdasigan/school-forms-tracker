import { useState, type FormEvent } from 'react'
import type { api, User } from '../api'

export type SchoolYear = { id: number; name: string; active?: boolean; is_active?: boolean }

export function AwsSchoolYears({ user, years, request, onChange }: {
  user: User
  years: SchoolYear[]
  request: typeof api
  onChange: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const canManage = user.role === 'registrar'

  async function mutate(path: string, body?: string) {
    setBusy(true)
    setError('')
    try {
      await request(path, { method: 'POST', body })
      onChange()
      return true
    } catch (issue) {
      setError((issue as Error).message)
      return false
    } finally {
      setBusy(false)
    }
  }

  async function createYear(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const name = new FormData(form).get('name')
    if (await mutate('/years', JSON.stringify({ name }))) form.reset()
  }

  return (
    <section className="panel" aria-busy={busy}>
      <div className="panel-heading">
        <div><h2>School years</h2><p>{canManage ? 'Create a school year or choose which one is active.' : 'View the school years configured by your administrator.'}</p></div>
      </div>
      {canManage && (
        <form className="intake-form" onSubmit={createYear}>
          <label>School year
            <input name="name" placeholder="2026-2027" required maxLength={9} pattern="[0-9]{4}-[0-9]{4}" disabled={busy} />
          </label>
          <button type="submit" className="button primary" disabled={busy}>Create school year</button>
        </form>
      )}
      {error && <p className="notice error" role="alert">{error}</p>}
      {years.length ? (
        <ul className="dashboard-list">
          {years.map(year => (
            <li key={year.id}>
              <span className="dashboard-list-copy">
                <strong>{year.name}</strong>
                {(year.active ?? year.is_active) && <small>Active</small>}
              </span>
              {canManage && !(year.active ?? year.is_active) && (
                <button type="button" className="button text" disabled={busy}
                  aria-label={`Activate ${year.name}`} onClick={() => void mutate(`/years/${year.id}/activate`)}>Activate</button>
              )}
            </li>
          ))}
        </ul>
      ) : <p className="muted">No school years have been configured.</p>}
    </section>
  )
}
