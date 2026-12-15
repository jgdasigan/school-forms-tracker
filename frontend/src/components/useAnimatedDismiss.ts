import { useCallback, useLayoutEffect, useRef, useState } from 'react'

export function useAnimatedDismiss<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const finishRef = useRef<(() => void) | null>(null)
  const [closing, setClosing] = useState(false)

  const dismiss = useCallback((onDismiss: () => void) => {
    if (!ref.current || finishRef.current) return
    finishRef.current = onDismiss
    setClosing(true)
  }, [])

  useLayoutEffect(() => {
    if (!closing) return
    let active = true
    // Wait for the exit animation, not any color or size transitions still running.
    const animations = ref.current?.getAnimations?.().filter(animation => 'animationName' in animation)
    const finish = () => {
      if (!active) return
      const onDismiss = finishRef.current
      finishRef.current = null
      setClosing(false)
      onDismiss?.()
    }

    if (animations?.length) {
      void Promise.allSettled(animations.map(animation => animation.finished)).then(finish)
    } else {
      finish()
    }

    return () => { active = false }
  }, [closing])

  return { dismiss, closing, ref }
}
