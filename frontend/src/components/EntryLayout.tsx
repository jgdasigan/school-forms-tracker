import { FileStack, ShieldCheck } from 'lucide-react'
import type { ReactNode } from 'react'
import { ThemeToggle } from './ThemeToggle'

export function EntryLayout({ children, intake = false }: { children: ReactNode; intake?: boolean }) {
  return (
    <div className={intake ? 'entry-shell' : 'entry-shell entry-shell--login'}>
      <main className="entry-main">
        <section className="entry-hero">
          <div className="hero-grid" aria-hidden="true" />
          <div className="hero-illustration" aria-hidden="true">
            <div className="hero-sheet rear"><div /><div /><div /></div>
            <div className="hero-sheet front"><FileStack size={31} /><span /><span /><span /></div>
            <div className="hero-sticker"><ShieldCheck size={26} /></div>
          </div>
          <div className="entry-copy">
            <h1>SMART<span aria-hidden="true">.</span></h1>
            <p>School Forms Management and Automated Records Tracking</p>
            <div className="entry-theme"><ThemeToggle /></div>
          </div>
        </section>
        {children}
      </main>
    </div>
  )
}
