import type { ReactNode } from 'react'

export function LoadingStatus({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={className ? `loading-status ${className}` : 'loading-status'} role="status">{children}</div>
}
