import { useEffect, useId, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'
import { UNSAFE_PortalProvider } from 'react-aria/PortalProvider'

type ModalContent = ReactNode | ((dismiss: () => void) => ReactNode)

export function Modal({ title, description, descriptionPlacement = 'header', headerContent, children, footer, onClose, busy = false, wide = false, className }: {
  title: string
  description?: ReactNode
  descriptionPlacement?: 'header' | 'body'
  headerContent?: ReactNode
  children: ModalContent
  footer?: ModalContent
  onClose: () => void
  busy?: boolean
  wide?: boolean
  className?: string
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const descriptionId = useId()
  const descriptionInBody = descriptionPlacement === 'body'
  const descriptionContent = description && <p className="modal-description" id={descriptionId}>{description}</p>

  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  function dismiss() {
    const dialog = ref.current
    if (!dialog || busy || dialog.dataset.closing) return
    dialog.dataset.closing = 'true'
    dialog.inert = true
    // Keep the dialog in the top layer until its exit motion finishes.
    const animations = dialog.getAnimations()
    function finish() {
      if (!dialog?.isConnected) return
      dialog.close()
      onClose()
    }

    if (!animations.length) {
      finish()
      return
    }
    void Promise.allSettled(animations.map((animation) => animation.finished)).then(finish)
  }

  return (
    <dialog
      ref={ref}
      className={['modal', wide && 'modal--wide', className].filter(Boolean).join(' ')}
      aria-label={headerContent ? title : undefined}
      aria-labelledby={headerContent ? undefined : titleId}
      aria-describedby={descriptionContent && (descriptionInBody || !headerContent) ? descriptionId : undefined}
      onCancel={(event) => {
        event.preventDefault()
        event.stopPropagation()
        dismiss()
      }}
    >
      <header className="modal-header">
        <div className="modal-heading">
          {headerContent ?? <>
            <h2 id={titleId}>{title}</h2>
            {!descriptionInBody && descriptionContent}
          </>}
        </div>
        <button type="button" className="modal-close" aria-label="Close dialog" disabled={busy} onClick={dismiss}><X size={19} aria-hidden="true" /></button>
      </header>
      <UNSAFE_PortalProvider getContainer={() => ref.current}>
        <div className="modal-body">
          {descriptionInBody && descriptionContent}
          {typeof children === 'function' ? children(dismiss) : children}
        </div>
        {footer && <footer className="modal-footer">{typeof footer === 'function' ? footer(dismiss) : footer}</footer>}
      </UNSAFE_PortalProvider>
    </dialog>
  )
}
