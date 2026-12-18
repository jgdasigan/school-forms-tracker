import smartMark from '../assets/smart-mark.svg'
import { LoadingStatus } from './LoadingStatus'
import './workspace-startup.css'

export function WorkspaceStartup() {
  return (
    <main>
      <LoadingStatus className="workspace-startup">
        <div className="workspace-startup-brand">
          <h1 className="brand-wordmark">SMART<span aria-hidden="true">.</span></h1>
          <p>Pateros National High School</p>
        </div>
        <div className="workspace-startup-indicator" aria-hidden="true">
          <svg className="workspace-startup-ring" viewBox="0 0 112 112" fill="none" strokeWidth="3">
            <circle className="workspace-startup-track" cx="56" cy="56" r="52" />
            <circle className="workspace-startup-arc" cx="56" cy="56" r="52" pathLength="100" strokeDasharray="23 77" strokeLinecap="round" />
          </svg>
          <img className="workspace-startup-mark" src={smartMark} alt="" width={56} height={56} />
        </div>
        <p className="workspace-startup-message">Opening your workspace...</p>
      </LoadingStatus>
    </main>
  )
}
