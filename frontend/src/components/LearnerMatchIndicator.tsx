import { Check, X } from 'lucide-react'

export function LearnerMatchIndicator({ matched }: { matched?: boolean }) {
  if (matched === undefined) return null
  const Icon = matched ? Check : X
  return <span className="learner-match-indicator" data-match={matched ? 'matched' : 'unmatched'} aria-hidden="true">
    <Icon size={16} />
  </span>
}
