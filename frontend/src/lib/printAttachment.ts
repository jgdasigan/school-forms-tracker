export async function printAttachment(title: string, pages: Iterable<Blob> | AsyncIterable<Blob>, signal: AbortSignal) {
  signal.throwIfAborted()
  const frame = document.createElement('iframe')
  frame.title = 'Attachment print document'
  frame.tabIndex = -1
  frame.setAttribute('aria-hidden', 'true')
  frame.className = 'attachment-print-frame'
  document.body.append(frame)

  const urls: string[] = []
  const target = frame.contentWindow
  function cleanup() {
    signal.removeEventListener('abort', cleanup)
    target?.removeEventListener('afterprint', cleanup)
    frame.remove()
    urls.forEach(url => URL.revokeObjectURL(url))
    urls.length = 0
  }
  signal.addEventListener('abort', cleanup, { once: true })

  try {
    const printDocument = frame.contentDocument
    if (!target || !printDocument) throw new Error('Couldn’t open the print document.')
    printDocument.title = title
    const style = printDocument.createElement('style')
    style.textContent = `
      @page { margin: 10mm; }
      html { color-scheme: light; }
      body { margin: 0; background: white; }
      img { display: block; max-width: 100%; max-height: 100vh; margin-inline: auto; object-fit: contain; }
      img + img { break-before: page; }
    `
    printDocument.head.append(style)

    for await (const page of pages) {
      signal.throwIfAborted()
      const url = URL.createObjectURL(page)
      urls.push(url)
      const image = printDocument.createElement('img')
      image.alt = ''
      image.src = url
      printDocument.body.append(image)
      await image.decode()
    }

    signal.throwIfAborted()
    target.addEventListener('afterprint', cleanup, { once: true })
    target.print()
  } catch (error) {
    cleanup()
    throw error
  }
}
