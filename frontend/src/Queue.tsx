import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { DocSummary, Stats } from './types'
import { type Bucket, fmtDate, presentation, readPref, reasonLine, toast, writePref, yen } from './util'

const TABS: { key: Bucket | 'all'; label: string }[] = [
  { key: 'review', label: 'Needs attention' },
  { key: 'ready', label: 'Ready to register' },
  { key: 'registered', label: 'Registered' },
  { key: 'rejected', label: 'Rejected' },
  { key: 'all', label: 'All' },
]

export default function Queue() {
  const [docs, setDocs] = useState<DocSummary[] | null>(null)
  const [stats, setStats] = useState<Stats | null>(null)
  const [tab, setTab] = useState<Bucket | 'all'>(() => (readPref('queue.tab') as Bucket | 'all') ?? 'review')
  const [busy, setBusy] = useState(false)
  const [confirmReset, setConfirmReset] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  const load = useCallback(() => api.list().then(setDocs).catch(() => setDocs([])), [])
  useEffect(() => { load() }, [load])

  const reading = docs?.some((d) => d.status === 'PROCESSING') ?? false
  useEffect(() => {
    if (!reading) { api.stats().then(setStats).catch(() => {}); return }
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [reading, load])

  const selectTab = (t: Bucket | 'all') => { setTab(t); writePref('queue.tab', t) }

  const grouped = useMemo(() => {
    const g: Record<Bucket | 'all', DocSummary[]> = { review: [], ready: [], registered: [], rejected: [], all: [] }
    for (const d of docs ?? []) { g[presentation(d).bucket].push(d); g.all.push(d) }
    return g
  }, [docs])
  const rows = grouped[tab]

  const run = async (fn: () => Promise<string | void>) => {
    setBusy(true)
    try {
      const msg = await fn()
      if (msg) toast(msg)
    } catch (e) {
      toast(e instanceof ApiError ? e.message : 'Something went wrong. Please try again.')
    } finally {
      setBusy(false)
      load()
    }
  }

  const loadSamples = () => run(async () => {
    const r = await api.importSamples()
    const fresh = r.filter((d) => !d.duplicate_file).length
    selectTab('review')
    return fresh ? `Reading ${fresh} invoice${fresh > 1 ? 's' : ''}…` : 'These files were already received.'
  })

  const upload = (files: FileList) => run(async () => {
    const r = await api.upload(files)
    const dup = r.filter((d) => d.duplicate_file).length
    const fresh = r.length - dup
    selectTab('review')
    return [fresh && `Reading ${fresh} invoice${fresh > 1 ? 's' : ''}…`, dup && `${dup} identical file${dup > 1 ? 's were' : ' was'} already received and skipped`]
      .filter(Boolean).join(' · ')
  })

  const registerAll = () => run(async () => {
    const r = await api.approveClean()
    const ok = r.filter((x) => x.status === 'REGISTERED').length
    if (ok === r.length) selectTab('registered')
    return ok === r.length
      ? `${ok} invoice${ok > 1 ? 's' : ''} registered in the accounting system.`
      : `${ok} of ${r.length} registered. The rest need attention.`
  })

  const open = (id: number) => { window.location.hash = `#/doc/${id}` }
  const needs = grouped.review.filter((d) => d.status !== 'PROCESSING').length

  if (docs === null) return <p className="muted">Loading…</p>

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Invoices</h1>
          <div className="sub">
            {docs.length === 0 ? 'Nothing received yet.'
              : reading ? `Reading ${docs.filter((d) => d.status === 'PROCESSING').length} of ${docs.length} invoices…`
                : needs > 0 ? `${needs} of ${docs.length} need your attention.`
                  : `All ${docs.length} invoices handled.`}
          </div>
        </div>
        <div className="actions">
          <button className="link" disabled={busy} onClick={loadSamples}>Load sample invoices</button>
          <button className="btn primary" disabled={busy} onClick={() => fileInput.current?.click()}>Upload invoices</button>
          <input ref={fileInput} type="file" multiple accept=".pdf,.jpg,.jpeg,.png" hidden
            onChange={(e) => { if (e.target.files?.length) upload(e.target.files); e.target.value = '' }} />
        </div>
      </div>

      {docs.length === 0 ? (
        <div className="empty">
          <h2>No invoices yet</h2>
          <p>Upload supplier invoices (PDFs or scans), or start with last two months' samples.</p>
          <button className="btn" disabled={busy} onClick={loadSamples}>Load sample invoices</button>
        </div>
      ) : (
        <>
          <div className="tabs" role="tablist">
            {TABS.map((t) => (
              <button key={t.key} role="tab" aria-selected={tab === t.key} className={tab === t.key ? 'active' : ''} onClick={() => selectTab(t.key)}>
                {t.label}<span className="count">{grouped[t.key].length}</span>
              </button>
            ))}
          </div>

          <div className="bar">
            {tab === 'ready' && rows.length > 0 && (
              <>
                <p>These passed every check: amounts add up, the supplier is known, and they are not duplicates.</p>
                <span className="spacer" />
                <button className="btn primary" disabled={busy} onClick={registerAll}>
                  Register {rows.length} invoice{rows.length > 1 ? 's' : ''}
                </button>
              </>
            )}
            {tab === 'review' && rows.length > 0 && <p>Open an invoice to see what needs checking. Everything else was verified automatically.</p>}
            {tab === 'rejected' && rows.length > 0 && <p>Not registered. Each one keeps the reason it was set aside.</p>}
            {tab === 'registered' && rows.length > 0 && <p>Entered in the accounting system. See the ledger for the live record.</p>}
          </div>

          {rows.length === 0 ? (
            <div className="empty"><p>{tab === 'review' ? 'Nothing needs your attention.' : 'Nothing here.'}</p></div>
          ) : (
            <div className="table-wrap">
              <table className="list">
                <thead>
                  <tr>
                    <th>Supplier</th>
                    <th>Issued</th>
                    <th className="num">Amount</th>
                    <th>Status</th>
                    <th aria-hidden />
                  </tr>
                </thead>
                <tbody>
                  {rows.map((d) => {
                    const p = presentation(d)
                    const reason = reasonLine(d)
                    return (
                      <tr key={d.id} tabIndex={0} onClick={() => open(d.id)} onKeyDown={(e) => e.key === 'Enter' && open(d.id)}>
                        <td className="c-supplier">
                          <div className="supplier">{d.supplier_name ?? (d.status === 'PROCESSING' ? 'Reading…' : 'Unknown supplier')}</div>
                          <div className="sub">
                            <span className="mono">{d.invoice_number ?? d.file_name}</span>
                          </div>
                        </td>
                        <td className="c-date">{fmtDate(d.issue_date)}</td>
                        <td className="num amount c-amount">{yen(d.total)}</td>
                        <td className="c-status">
                          <span className={`status ${p.tone}`}>{p.label}</span>
                          {reason && <div className="reason">{reason}</div>}
                        </td>
                        <td className="go" aria-hidden>→</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}

          <div className="footnote">
            {stats && stats.llm_calls > 0 && (
              <span>
                Reading cost ≈ ${stats.avg_cost_usd?.toFixed(4)} per invoice · about {Math.round(stats.avg_latency_s ?? 0)} s each
              </span>
            )}
            <span className="spacer" />
            {confirmReset ? (
              <span className="confirm">
                Clear all invoices here and in the accounting system?
                <button className="btn small danger" onClick={() => { setConfirmReset(false); run(async () => { await api.reset(); return 'Demo data cleared.' }) }}>Clear everything</button>
                <button className="link" onClick={() => setConfirmReset(false)}>Keep</button>
              </span>
            ) : (
              <button className="link" disabled={busy} onClick={() => setConfirmReset(true)}>Reset demo data</button>
            )}
          </div>
        </>
      )}
    </>
  )
}
