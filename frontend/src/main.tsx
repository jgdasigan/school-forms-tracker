import { StrictMode, useLayoutEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { useFocusVisible } from 'react-aria/useFocusVisible'
import { I18nProvider } from 'react-aria-components'
import App from './App'
import { restoreTheme } from './lib/theme'
import './index.css'
import './motion.css'

restoreTheme()

function FocusModality() {
  const { isFocusVisible } = useFocusVisible({ isTextInput: true })
  useLayoutEffect(() => {
    document.documentElement.toggleAttribute('data-pointer-focus', !isFocusVisible)
  }, [isFocusVisible])
  return null
}

createRoot(document.getElementById('root')!).render(
  <StrictMode><I18nProvider locale="en-PH"><FocusModality /><App /></I18nProvider></StrictMode>,
)
