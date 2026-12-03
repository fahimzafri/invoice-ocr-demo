import { useEffect, useState } from 'react'
import { api } from './api'
import type { Health, Master } from './types'
import Queue from './Queue'
import Review from './Review'
import Ledger from './Ledger'

type Route = { page: 'queue' } | { page: 'doc'; id: number } | { page: 'ledger' }

function parseHash(): Route {
  const h = window.location.hash
  const m = h.match(/^#\/doc\/(\d+)/)
  if (m) return { page: 'doc', id: Number(m[1]) }
  if (h.startsWith('#/ledger')) return { page: 'ledger' }
  return { page: 'queue' }
}

function Toast() {
  const [message, setMessage] = useState<string | null>(null)
  useEffect(() => {
    let timer: number | undefined
    const on = (e: Event) => {
      setMessage((e as CustomEvent<string>).detail)
      window.clearTimeout(timer)
      timer = window.setTimeout(() => setMessage(null), 4200)
    }
    window.addEventListener('app:toast', on)
    return () => { window.removeEventListener('app:toast', on); window.clearTimeout(timer) }
  }, [])
  return message ? <div className="toast" role="status">{message}</div> : null
}

export default function App() {
  const [route, setRoute] = useState<Route>(parseHash)
  const [master, setMaster] = useState<Master | null>(null)
  const [health, setHealth] = useState<Health | null | 'down'>(null)

  useEffect(() => {
    const onHash = () => { setRoute(parseHash()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth('down'))
    api.master().then(setMaster).catch(() => setMaster(null))
  }, [])

  const problem =
    health === 'down' ? 'The intake service is not responding.'
      : health && !health.accounting_api ? 'The accounting system is not reachable. Invoices can be reviewed, but not registered.'
        : health && !health.reader_configured ? 'Document reading is not configured. New uploads cannot be read.'
          : null

  return (
    <div className="shell">
      <header className="masthead">
        <a href="#/" className="wordmark">Invoices <em>intake</em></a>
        <nav aria-label="Main">
          <a href="#/" className={route.page !== 'ledger' ? 'active' : ''}>Review</a>
          <a href="#/ledger" className={route.page === 'ledger' ? 'active' : ''}>Accounting ledger</a>
        </nav>
        <span className="company">株式会社サンプル商事 · Accounts payable</span>
      </header>
      {problem && <div className="notice" role="alert">{problem}</div>}
      <main>
        {route.page === 'queue' && <Queue />}
        {route.page === 'doc' && (master ? <Review key={route.id} id={route.id} master={master} /> : <p className="muted">Loading…</p>)}
        {route.page === 'ledger' && <Ledger master={master} />}
      </main>
      <Toast />
    </div>
  )
}
