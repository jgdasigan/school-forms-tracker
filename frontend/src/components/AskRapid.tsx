import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import type { User } from '../api'
import { answerRapidQuestion, learnerPrompt, rapidPrompts, type RapidAnswer } from '../askRapid'
import { useAnimatedDismiss } from './useAnimatedDismiss'
import './AskRapid.css'

type Message = { sender: 'user'; text: string } | { sender: 'assistant'; answer: RapidAnswer }

const welcome = 'Hi! I’m Rapid. I can help you find learners, check class sections, and work with grades and school forms. What would you like to know?'
const icons = {
  bot: 'M12 8V4H8m-4 9H2m20 0h-2M7 8h10a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-6a3 3 0 0 1 3-3ZM9 13v2m6-2v2',
  clear: 'M3 6h18m-2 0v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m4 0V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m-5 4v7m4-7v7',
  expand: 'M14 4h6v6M20 4l-7 7M10 20H4v-6m0 6 7-7',
  restore: 'M20 4l-7 7m0-6v6h6M4 20l7-7m0 6v-6H5',
  minimize: 'M5 12h14',
  send: 'm22 2-7 20-4-9-9-4 20-7ZM22 2 11 13',
}

function ChatIcon({ name, size = 16 }: { name: keyof typeof icons; size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={icons[name]} />
    </svg>
  )
}

function Answer({ answer, onOpenSource }: { answer: RapidAnswer; onOpenSource: () => void }) {
  return (
    <>
      {answer.title && <strong>{answer.title}</strong>}
      {answer.text && <p className="rapid-chat-answer-text">{answer.text}</p>}
      {!!answer.items?.length && <ul>{answer.items.map((item, index) => <li key={index}>{item}</li>)}</ul>}
      {!!answer.links?.length && (
        <div className="rapid-chat-source-links">
          {answer.links.map(({ label, to }) => <a key={to} href={to} onClick={onOpenSource}>{label}</a>)}
        </div>
      )}
    </>
  )
}

export function AskRapid({ role }: { role: User['role'] }) {
  const panelId = useId()
  const [open, setOpen] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [input, setInput] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [sending, setSending] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const launcherRef = useRef<HTMLButtonElement>(null)
  const restoreLauncherFocus = useRef(false)
  const logRef = useRef<HTMLDivElement>(null)
  const requestRef = useRef<AbortController | null>(null)
  const { dismiss, closing, ref: panelRef } = useAnimatedDismiss<HTMLElement>()

  useEffect(() => {
    if (open) inputRef.current?.focus()
    else if (restoreLauncherFocus.current) {
      restoreLauncherFocus.current = false
      launcherRef.current?.focus()
    }
  }, [open])

  useEffect(() => {
    const log = logRef.current
    if (open && log) log.scrollTop = log.scrollHeight
  }, [messages, open, sending])

  useEffect(() => () => requestRef.current?.abort(), [])

  function minimize() {
    dismiss(() => {
      restoreLauncherFocus.current = true
      setOpen(false)
    })
  }

  function clearChat() {
    setMessages([])
    setInput('')
    inputRef.current?.focus()
  }

  async function sendQuestion(text: string) {
    const question = text.trim()
    if (!question || requestRef.current) return
    const controller = new AbortController()
    requestRef.current = controller
    setInput('')
    setSending(true)
    setMessages(current => [...current, { sender: 'user', text: question }])
    try {
      const answer = await answerRapidQuestion(question, role, controller.signal)
      if (!controller.signal.aborted) setMessages(current => [...current, { sender: 'assistant', answer }])
    } catch {
      if (!controller.signal.aborted) setMessages(current => [...current, {
        sender: 'assistant', answer: { text: 'I couldn’t check those records right now. Please try again.' },
      }])
    } finally {
      requestRef.current = null
      if (!controller.signal.aborted) setSending(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void sendQuestion(input)
  }

  function choosePrompt(prompt: string) {
    if (prompt === learnerPrompt) {
      setInput(`${learnerPrompt} `)
      inputRef.current?.focus()
    } else {
      void sendQuestion(prompt)
    }
  }

  if (!open) return (
    <button ref={launcherRef} type="button" className="rapid-chat-launcher" onClick={() => setOpen(true)} aria-haspopup="dialog">
      <ChatIcon name="bot" size={18} />
      Ask Rapid
    </button>
  )

  return (
    <aside
      ref={panelRef}
      className={`rapid-chat-panel${expanded ? ' rapid-chat-panel-expanded' : ''}`}
      data-closing={closing || undefined}
      inert={closing}
      role="dialog"
      aria-labelledby={panelId}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation()
          minimize()
        }
      }}
    >
      <header className="rapid-chat-header">
        <div className="rapid-chat-heading">
          <span className="rapid-chat-avatar"><ChatIcon name="bot" size={18} /></span>
          <strong id={panelId}>RAPID School Forms Assistant</strong>
        </div>
        <div className="rapid-chat-header-actions">
          <button type="button" onClick={clearChat} disabled={sending || messages.length === 0} aria-label="Clear Rapid chat" title="Clear chat">
            <ChatIcon name="clear" />
          </button>
          <button type="button" onClick={() => setExpanded(!expanded)} aria-label={expanded ? 'Restore Rapid size' : 'Expand Rapid'} title={expanded ? 'Restore size' : 'Expand'}>
            <ChatIcon name={expanded ? 'restore' : 'expand'} />
          </button>
          <button type="button" onClick={minimize} aria-label="Minimize Rapid" title="Minimize">
            <ChatIcon name="minimize" size={18} />
          </button>
        </div>
      </header>
      <div className="rapid-chat-messages" ref={logRef} role="log" aria-label="Rapid conversation">
        <div className="rapid-chat-message rapid-chat-message-assistant"><p>{welcome}</p></div>
        {messages.map((message, index) => (
          <div className={`rapid-chat-message rapid-chat-message-${message.sender}`} key={index}>
            {message.sender === 'assistant' ? <Answer answer={message.answer} onOpenSource={minimize} /> : message.text}
          </div>
        ))}
        {sending && (
          <div className="rapid-chat-message rapid-chat-message-assistant rapid-chat-typing" role="status" aria-label="Rapid is checking the records">
            <span /><span /><span />
          </div>
        )}
      </div>
      {messages.length === 0 && (
        <div className="rapid-chat-suggestions" aria-label="Suggested questions">
          {rapidPrompts(role).map(prompt => <button type="button" key={prompt} onClick={() => choosePrompt(prompt)}>{prompt}</button>)}
        </div>
      )}
      <form className="rapid-chat-input" onSubmit={submit}>
        <input ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} maxLength={400} placeholder="Ask about school records…" aria-label="Ask Rapid a question" />
        <button type="submit" disabled={!input.trim() || sending} aria-label="Send message" title="Send message">
          <ChatIcon name="send" />
        </button>
      </form>
      <footer className="rapid-chat-footer">Record lookups stay in RAPID. Verify important information against the source records.</footer>
    </aside>
  )
}
