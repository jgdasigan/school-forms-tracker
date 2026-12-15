export type Theme = 'light' | 'dark'

const themeKey = 'rapid-school-forms-theme'
export const systemTheme = window.matchMedia('(prefers-color-scheme: dark)')

export function restoreTheme() {
  try {
    const saved = localStorage.getItem(themeKey)
    if (saved === 'light' || saved === 'dark') document.documentElement.dataset.theme = saved
  } catch {
    // The browser can block storage, but the system theme still works.
  }
}

export function getTheme(): Theme {
  const selected = document.documentElement.dataset.theme
  return selected === 'light' || selected === 'dark' ? selected : systemTheme.matches ? 'dark' : 'light'
}

export function saveTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme
  try {
    localStorage.setItem(themeKey, theme)
  } catch {
    // Keep the theme active for this page even if the preference cannot be saved.
  }
}
