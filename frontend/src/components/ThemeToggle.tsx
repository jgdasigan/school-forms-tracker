import { useEffect, useState } from 'react'
import { getTheme, saveTheme, systemTheme, type Theme } from '../lib/theme.ts'

const themeIcons = {
  light: 'M12 2v2m0 16v2M2 12h2m16 0h2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42m0-14.14-1.42 1.42m-11.3 11.3-1.42 1.42M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  dark: 'M20.9 13.35A9 9 0 0 1 10.65 3.1 9 9 0 1 0 20.9 13.35Z',
}

export function ThemeToggle() {
  const [theme, setTheme] = useState(getTheme)

  useEffect(() => {
    const syncSystemTheme = () => setTheme(getTheme())
    systemTheme.addEventListener('change', syncSystemTheme)
    return () => systemTheme.removeEventListener('change', syncSystemTheme)
  }, [])

  function chooseTheme(mode: Theme) {
    saveTheme(mode)
    setTheme(mode)
  }

  return (
    <div className="theme-toggle" role="group" aria-label="Color theme">
      {(['light', 'dark'] as const).map((mode) => (
        <button
          key={mode}
          type="button"
          aria-label={mode === 'light' ? 'Light mode' : 'Dark mode'}
          aria-pressed={theme === mode}
          onClick={() => chooseTheme(mode)}
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d={themeIcons[mode]} />
          </svg>
        </button>
      ))}
    </div>
  )
}
