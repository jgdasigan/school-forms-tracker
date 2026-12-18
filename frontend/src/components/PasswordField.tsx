import { useId, useState } from 'react'
import { Check, Eye, EyeOff, Minus } from 'lucide-react'

const characterTypes = [
  { label: 'Uppercase letter', pattern: /[A-Z]/ },
  { label: 'Lowercase letter', pattern: /[a-z]/ },
  { label: 'Number', pattern: /[0-9]/ },
  { label: 'Special character (e.g. !@#)', pattern: /[\p{P}\p{S}]/u },
]
const minimumTypes = 2

export function PasswordField({ label, name, autoComplete, maxLength, showRequirements = false }: {
  label: string
  name: string
  autoComplete: 'current-password' | 'new-password'
  maxLength: number
  showRequirements?: boolean
}) {
  const id = useId()
  const hintId = `${id}-hint`
  const [visible, setVisible] = useState(false)
  const [matched, setMatched] = useState<boolean[]>([])
  const meetsGuidance = matched.filter(Boolean).length >= minimumTypes
  const Icon = visible ? EyeOff : Eye

  function updateRequirements(input: HTMLInputElement) {
    if (showRequirements) setMatched(characterTypes.map(({ pattern }) => pattern.test(input.value)))
  }

  return <div className="password-field">
    <label htmlFor={id}>{label}</label>
    <div className="password-control">
      <input id={id} name={name} type={visible ? 'text' : 'password'} autoComplete={autoComplete} maxLength={maxLength}
        aria-describedby={showRequirements ? hintId : undefined} required
        onChange={event => updateRequirements(event.currentTarget)} onFocus={event => updateRequirements(event.currentTarget)} />
      <button type="button" className="password-visibility" aria-controls={id}
        aria-label={`${visible ? 'Hide' : 'Show'} ${label.toLowerCase()}`}
        onClick={() => setVisible(current => !current)}>
        <Icon size={14} aria-hidden="true" />
      </button>
    </div>
    {showRequirements && <div className="password-requirements">
      <p id={hintId}>
        {meetsGuidance && <Check size={12} className="password-requirement-check" aria-hidden="true" />}
        Use at least two of these character types:
      </p>
      <ul role="list">
        {characterTypes.map(({ label: criterion }, index) => <li key={criterion} data-met={matched[index] || undefined}>
          {matched[index] ? <Check size={12} className="password-requirement-check" aria-hidden="true" /> : <Minus size={12} aria-hidden="true" />}
          <span>{criterion}<span className="sr-only">: {matched[index] ? 'met' : 'not met'}</span></span>
        </li>)}
      </ul>
      <p>Your school’s password policy may require more.</p>
      <span className="sr-only" role="status">{meetsGuidance ? 'At least two character types met.' : ''}</span>
    </div>}
  </div>
}
