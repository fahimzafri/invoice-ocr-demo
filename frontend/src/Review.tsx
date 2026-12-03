import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, ApiError } from './api'
import type { DocDetail, DocSummary, Issue, Line, Master, NormalizedInvoice, Severity } from './types'
import { computeTotals, describeAudit, fmtDate, fmtTs, issueTitle, presentation, toast, toIntOrNull, yen } from './util'

const REJECT_REASONS = [
  'Duplicate: this invoice was already received',
  "Supplier's figures are wrong: returned for a corrected invoice",
  'Supplier is not in the partner master yet',
  'Not addressed to our company',
]
const RANK: Record<Severity, number> = { error: 3, warning: 2, info: 1 }
const fieldId = (f: string) => `f-${f.replace(/[^\w]/g, '_')}`
const HAS_INPUT = /^(partner_code|supplier_registration_no|invoice_number|issue_date|due_date|printed_subtotal|printed_tax_by_code|printed_total|printed_header_total|lines\[\d+\]\.(description|quantity|unit|amount|tax_code))$/

function NumInput({ value, onChange, disabled, className, id, label }: {
  value: number | null; onChange: (v: number | null) => void; disabled?: boolean; className?: string; id?: string; label: string
}) {
  // Formatted (1,250) while reading, raw (1250) while typing.
  const [focused, setFocused] = useState(false)
  const [text, setText] = useState(value === null ? '' : String(value))
  useEffect(() => { if (!focused) setText(value === null ? '' : String(value)) }, [value, focused])
  const shown = focused ? text : value === null ? (disabled ? '—' : '') : value.toLocaleString('ja-JP')
  return (
    <input id={id} aria-label={label} className={`num ${className ?? ''}`} value={shown}
      disabled={disabled} inputMode="numeric"
      onFocus={() => { setFocused(true); setText(value === null ? '' : String(value)) }}
      onBlur={() => setFocused(false)}
      onChange={(e) => {
        setText(e.target.value)
        if (e.target.value.trim() === '') onChange(null)
        else {
          const n = toIntOrNull(e.target.value)
          if (n !== null) onChange(n)
        }
      }} />
  )
}

function Diff({ printed, computed }: { printed: number | null | undefined; computed: number | null | undefined }) {
  if (printed === null || printed === undefined || computed === null || computed === undefined) return <span className="diff">missing</span>
  if (printed === computed) return <span className="match">matches</span>
  const d = printed - computed
  return <span className="diff">{d > 0 ? '+' : '−'}{yen(Math.abs(d))} off</span>
}

export default function Review({ id, master }: { id: number; master: Master }) {
  const [doc, setDoc] = useState<DocDetail | null>(null)
  const [queue, setQueue] = useState<DocSummary[]>([])
  const [draft, setDraft] = useState<NormalizedInvoice | null>(null)
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [rejecting, setRejecting] = useState(false)
  const [rejectReason, setRejectReason] = useState('')
  const [ackNotes, setAckNotes] = useState<Record<number, string>>({})
  const [zoom, setZoom] = useState(false)

  const accept = useCallback((d: DocDetail) => {
    setDoc(d)
    setDraft(d.normalized ? structuredClone(d.normalized) : null)
    setDirty(false)
  }, [])

  const load = useCallback(() => {
    api.get(id).then(accept).catch((e) => setLoadError(e instanceof ApiError && e.status === 404 ? 'This invoice does not exist.' : String(e)))
    api.list().then(setQueue).catch(() => {})
  }, [id, accept])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (doc?.status !== 'PROCESSING') return
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [doc?.status, load])

  // Warn before leaving with unsaved corrections.
  useEffect(() => {
    if (!dirty) return
    const h = (e: BeforeUnloadEvent) => { e.preventDefault() }
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [dirty])

  const issues = useMemo(() => doc?.issues ?? [], [doc])
  const severityFor = useCallback((field: string): Severity | null => {
    let best: Severity | null = null
    for (const i of issues) if (i.field === field && (!best || RANK[i.severity] > RANK[best])) best = i.severity
    return best
  }, [issues])
  const mark = (field: string) => {
    if (dirty) return ''
    const s = severityFor(field)
    return s === 'error' ? 'field-bad' : s === 'warning' ? 'field-attn' : ''
  }
  const computed = useMemo(() => (draft ? computeTotals(draft.lines, master.tax_codes) : null), [draft, master.tax_codes])

  const pos = queue.findIndex((d) => d.id === id)
  const prev = pos > 0 ? queue[pos - 1] : null
  const next = pos >= 0 && pos < queue.length - 1 ? queue[pos + 1] : null

  if (loadError) return <div className="empty"><h2>Not found</h2><p>{loadError}</p><a className="btn" href="#/">Back to invoices</a></div>
  if (!doc) return <p className="muted">Loading…</p>

  const editable = doc.status === 'NEEDS_REVIEW' || doc.status === 'READY'
  const p = presentation(doc)
  const errors = issues.filter((i) => i.severity === 'error')
  const warnings = issues.filter((i) => i.severity === 'warning')
  const partner = master.partners.find((x) => x.partner_code === draft?.partner_code)

  const update = (patch: Partial<NormalizedInvoice>) => { setDraft((d) => (d ? { ...d, ...patch } : d)); setDirty(true) }
  const updateLine = (i: number, patch: Partial<Line>) => {
    if (draft) update({ lines: draft.lines.map((l, j) => (j === i ? { ...l, ...patch } : l)) })
  }

  /** After a decision, move straight on to the next invoice that still needs one. */
  const advance = async (message: string) => {
    toast(message)
    const list = await api.list().catch(() => [] as DocSummary[])
    const open = list.filter((d) => d.id !== id && (d.status === 'NEEDS_REVIEW' || d.status === 'READY'))
    const after = open.find((d) => d.id > id) ?? open[0]
    window.location.hash = after ? `#/doc/${after.id}` : '#/'
  }

  const act = async (fn: () => Promise<DocDetail>, after?: (d: DocDetail) => void) => {
    setBusy(true)
    try {
      const d = await fn()
      accept(d)
      after?.(d)
    } catch (e) {
      toast(e instanceof ApiError ? e.message : 'Something went wrong. Please try again.')
      load()
    } finally {
      setBusy(false)
    }
  }

  const save = () => draft && act(() => api.save(id, draft), (d) =>
    toast(d.issues.some((i) => i.severity === 'error') ? 'Saved. Some checks still fail.' : 'Saved. All checks pass.'))
  const discard = () => { if (doc.normalized) setDraft(structuredClone(doc.normalized)); setDirty(false) }
  const resolve = (index: number) => act(async () => {
    if (dirty && draft) await api.save(id, draft)
    return api.acknowledge(id, index, ackNotes[index] ?? '')
  }, () => toast('Note marked as resolved.'))
  const register = () => act(() => api.approve(id), (d) => {
    if (d.status === 'REGISTERED') advance(`Registered as ${d.accounting_id}.`)
  })
  const reject = () => act(() => api.reject(id, rejectReason.trim()), () => advance('Invoice set aside as rejected.'))
  const goTo = (field: string | null) => {
    if (!field) return
    const el = document.getElementById(fieldId(field))
    if (el) { el.scrollIntoView({ behavior: 'smooth', block: 'center' }); (el as HTMLElement).focus({ preventScroll: true }) }
  }

  const annotationIssue = (i: Issue) => typeof i.details?.annotation_index === 'number' ? (i.details.annotation_index as number) : null
  const resolvedNotes = draft?.annotations.map((a, i) => ({ a, i })).filter(({ a }) => a.acknowledged) ?? []
  const blockReason = dirty ? 'Save your corrections first.'
    : errors.length ? `Resolve ${errors.length} issue${errors.length > 1 ? 's' : ''} to register.`
      : warnings.length ? 'Checks pass. Glance at the note above, then register.'
        : 'All checks pass.'

  return (
    <>
      <div className="crumbs">
        <a href="#/">← All invoices</a>
        {pos >= 0 && (
          <span className="pager">
            <button className="link" disabled={!prev} onClick={() => prev && (window.location.hash = `#/doc/${prev.id}`)}>Previous</button>
            <span>{pos + 1} of {queue.length}</span>
            <button className="link" disabled={!next} onClick={() => next && (window.location.hash = `#/doc/${next.id}`)}>Next</button>
          </span>
        )}
      </div>

      <div className="doc-title">
        <div>
          <h1>{draft?.supplier_name ?? (doc.status === 'PROCESSING' ? 'Reading…' : 'Unknown supplier')}</h1>
          <div className="meta">
            <span className={`status ${p.tone}`}>{p.label}</span>
            {draft?.invoice_number && <span className="mono">{draft.invoice_number}</span>}
            {draft?.issue_date && <span>Issued {fmtDate(draft.issue_date)}</span>}
            {draft?.due_date && <span>Due {fmtDate(draft.due_date)}</span>}
            <span>{doc.file_name}</span>
          </div>
        </div>
        {draft && (
          <div className="figure">
            <div className="label">Amount billed</div>
            <div className="amount">{yen(draft.printed_total)}</div>
          </div>
        )}
      </div>

      <div className="review-grid">
        <aside className="viewer" aria-label="Original document">
          <div className="viewer-bar">
            <span className="label">Original · {doc.page_count} page{doc.page_count > 1 ? 's' : ''}</span>
            <button className="link" onClick={() => setZoom((z) => !z)}>{zoom ? 'Fit to width' : 'Zoom in'}</button>
          </div>
          <div className={zoom ? 'viewer-scroll zoom' : 'viewer-scroll'}>
            {Array.from({ length: doc.page_count }, (_, n) => (
              <img key={n} src={api.pageUrl(doc.id, n)} alt={`Page ${n + 1} of the original invoice`} />
            ))}
          </div>
        </aside>

        <div className="panel">
          <section className="section">
            <h2>{editable && errors.length + warnings.length > 0 ? 'What needs your attention' : 'Status'}</h2>

            {doc.status === 'PROCESSING' && <div className="callout"><h3>Reading the document</h3><p>This usually takes 10–20 seconds.</p></div>}
            {doc.status === 'EXTRACTION_FAILED' && (
              <div className="callout bad">
                <h3>The document couldn't be read</h3>
                <p>{doc.error}</p>
                <div className="resolve"><button className="btn small" disabled={busy} onClick={() => act(async () => { await api.retry(id); return api.get(id) })}>Try again</button></div>
              </div>
            )}
            {doc.status === 'REGISTERED' && <div className="callout ok"><h3>Registered as {doc.accounting_id}</h3><p>This invoice is in the accounting system. Changes must be made there.</p></div>}
            {doc.status === 'REJECTED' && <div className="callout done"><h3>Rejected</h3><p>{doc.reject_reason}</p></div>}
            {doc.error && doc.status !== 'EXTRACTION_FAILED' && (
              <div className="callout bad"><h3>The accounting system refused this invoice</h3><p>{doc.error}</p></div>
            )}

            {editable && [...errors, ...warnings].map((issue, k) => {
              const ai = annotationIssue(issue)
              const note = ai !== null ? draft?.annotations[ai] : undefined
              return (
                <div key={k} className={`callout ${issue.severity === 'error' ? 'bad' : 'attn'}`}>
                  <h3>{issueTitle(issue.code)}</h3>
                  {note && <p className="handwriting">“{note.text}”</p>}
                  <p>{issue.message}</p>
                  {ai !== null ? (
                    <div className="resolve">
                      <input aria-label="Decision note" value={ackNotes[ai] ?? ''}
                        placeholder={issue.severity === 'error' ? 'Your decision, e.g. confirmed with supplier' : 'Note (optional)'}
                        onChange={(e) => setAckNotes({ ...ackNotes, [ai]: e.target.value })} />
                      <button className="btn small" disabled={busy} onClick={() => resolve(ai)}>Mark resolved</button>
                    </div>
                  ) : typeof issue.details?.other_document_id === 'number' ? (
                    <div className="resolve"><a className="link" href={`#/doc/${issue.details.other_document_id}`}>Open the earlier copy</a></div>
                  ) : issue.field && HAS_INPUT.test(issue.field) ? (
                    <div className="resolve"><button className="link" onClick={() => goTo(issue.field)}>Go to field</button></div>
                  ) : null}
                </div>
              )
            })}

            {editable && errors.length === 0 && warnings.length === 0 && !dirty && (
              <div className="callout ok">
                <h3>Everything checks out</h3>
                <p>Line items add up to the totals, tax matches, the supplier is in the master, and it isn't a duplicate.</p>
              </div>
            )}
            {resolvedNotes.map(({ a, i }) => (
              <div key={`r${i}`} className="callout done"><h3>Handwritten note resolved</h3><p className="handwriting">“{a.text}”</p></div>
            ))}
          </section>

          {draft && (
            <>
              <section className="section">
                <h2>Invoice details</h2>
                <div className="fields">
                  <label className={mark('partner_code')}>
                    <span className="label">Supplier in master</span>
                    <select id={fieldId('partner_code')} disabled={!editable} value={draft.partner_code ?? ''} onChange={(e) => update({ partner_code: e.target.value || null })}>
                      <option value="">Not in master</option>
                      {master.partners.map((x) => <option key={x.partner_code} value={x.partner_code}>{x.name}</option>)}
                    </select>
                    {partner && <span className="hint">{partner.partner_code} · reg. {partner.registration_no}</span>}
                  </label>
                  <label className={mark('supplier_registration_no')}>
                    <span className="label">Registration no. on invoice</span>
                    <input id={fieldId('supplier_registration_no')} className="mono" disabled={!editable} value={draft.supplier_registration_no ?? ''}
                      onChange={(e) => update({ supplier_registration_no: e.target.value || null })} />
                  </label>
                  <label className={mark('invoice_number')}>
                    <span className="label">Invoice no.</span>
                    <input id={fieldId('invoice_number')} className="mono" disabled={!editable} value={draft.invoice_number ?? ''}
                      onChange={(e) => update({ invoice_number: e.target.value || null })} />
                  </label>
                  <label className={mark('issue_date')}>
                    <span className="label">Issue date</span>
                    <input id={fieldId('issue_date')} type="text" disabled={!editable} placeholder="YYYY-MM-DD"
                      value={editable ? draft.issue_date ?? '' : fmtDate(draft.issue_date)} onChange={(e) => update({ issue_date: e.target.value || null })} />
                  </label>
                  <label className={mark('due_date')}>
                    <span className="label">Due date</span>
                    <input id={fieldId('due_date')} type="text" disabled={!editable} placeholder="YYYY-MM-DD"
                      value={editable ? draft.due_date ?? '' : fmtDate(draft.due_date)} onChange={(e) => update({ due_date: e.target.value || null })} />
                  </label>
                  <label>
                    <span className="label">Supplier name as printed</span>
                    <input disabled={!editable} value={draft.supplier_name ?? ''} onChange={(e) => update({ supplier_name: e.target.value })} />
                  </label>
                </div>
              </section>

              <section className="section">
                <h2>Line items <span className="label">{draft.lines.length}</span></h2>
                <div className="table-wrap">
                  <table className="lines">
                    <thead>
                      <tr><th>Description</th><th className="num">Qty</th><th>Unit</th><th className="num">Unit price</th><th className="num">Amount</th><th>Tax</th>{editable && <th aria-hidden />}</tr>
                    </thead>
                    <tbody>
                      {draft.lines.map((l, i) => (
                        <tr key={i}>
                          <td className="desc"><input aria-label={`Line ${i + 1} description`} id={fieldId(`lines[${i}].description`)} disabled={!editable} className={mark(`lines[${i}].description`)} value={l.description} onChange={(e) => updateLine(i, { description: e.target.value })} /></td>
                          <td><NumInput label={`Line ${i + 1} quantity`} id={fieldId(`lines[${i}].quantity`)} disabled={!editable} className={mark(`lines[${i}].quantity`)} value={l.quantity} onChange={(v) => updateLine(i, { quantity: v })} /></td>
                          <td><input aria-label={`Line ${i + 1} unit`} id={fieldId(`lines[${i}].unit`)} disabled={!editable} className={`unit ${mark(`lines[${i}].unit`)}`} value={l.unit} onChange={(e) => updateLine(i, { unit: e.target.value })} /></td>
                          <td><NumInput label={`Line ${i + 1} unit price`} disabled={!editable} value={l.unit_price} onChange={(v) => updateLine(i, { unit_price: v })} /></td>
                          <td><NumInput label={`Line ${i + 1} amount`} id={fieldId(`lines[${i}].amount`)} disabled={!editable} className={mark(`lines[${i}].amount`)} value={l.amount} onChange={(v) => updateLine(i, { amount: v })} /></td>
                          <td>
                            <select aria-label={`Line ${i + 1} tax`} id={fieldId(`lines[${i}].tax_code`)} disabled={!editable} className={mark(`lines[${i}].tax_code`)} value={l.tax_code ?? ''} onChange={(e) => updateLine(i, { tax_code: e.target.value || null })}>
                              <option value="">—</option>
                              {Object.entries(master.tax_codes).map(([c, r]) => <option key={c} value={c}>{Math.round(r * 100)}%</option>)}
                            </select>
                          </td>
                          {editable && <td><button className="link remove" aria-label={`Remove line ${i + 1}`} onClick={() => update({ lines: draft.lines.filter((_, j) => j !== i) })}>Remove</button></td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {editable && (
                  <p><button className="link" onClick={() => update({ lines: [...draft.lines, { description: '', quantity: null, unit: '式', unit_price: null, amount: null, tax_code: Object.keys(master.tax_codes)[0] ?? null }] })}>Add a line</button></p>
                )}
              </section>

              {computed && (
                <section className="section">
                  <h2>Totals</h2>
                  <table className="totals">
                    <thead><tr><th /><th className="num">On the invoice</th><th className="num">From the lines</th><th /></tr></thead>
                    <tbody>
                      <tr>
                        <td>Subtotal</td>
                        <td><NumInput label="Printed subtotal" id={fieldId('printed_subtotal')} disabled={!editable} className={mark('printed_subtotal')} value={draft.printed_subtotal} onChange={(v) => update({ printed_subtotal: v })} /></td>
                        <td className="num">{yen(computed.subtotal)}</td>
                        <td><Diff printed={draft.printed_subtotal} computed={computed.subtotal} /></td>
                      </tr>
                      {Array.from(new Set([...Object.keys(computed.taxByCode), ...Object.keys(draft.printed_tax_by_code)])).sort().map((code) => (
                        <tr key={code}>
                          <td>Tax {Math.round((master.tax_codes[code] ?? 0) * 100)}%</td>
                          <td><NumInput label={`Printed tax ${code}`} id={fieldId('printed_tax_by_code')} disabled={!editable} className={mark('printed_tax_by_code')} value={draft.printed_tax_by_code[code] ?? null}
                            onChange={(v) => {
                              const nextTax = { ...draft.printed_tax_by_code }
                              if (v === null) delete nextTax[code]
                              else nextTax[code] = v
                              update({ printed_tax_by_code: nextTax })
                            }} /></td>
                          <td className="num">{yen(computed.taxByCode[code] ?? null)}</td>
                          <td><Diff printed={draft.printed_tax_by_code[code]} computed={computed.taxByCode[code]} /></td>
                        </tr>
                      ))}
                      <tr className="grand">
                        <td>Total</td>
                        <td><NumInput label="Printed total" id={fieldId('printed_total')} disabled={!editable} className={mark('printed_total')} value={draft.printed_total} onChange={(v) => update({ printed_total: v })} /></td>
                        <td className="num">{yen(computed.total)}</td>
                        <td><Diff printed={draft.printed_total} computed={computed.total} /></td>
                      </tr>
                      <tr>
                        <td className="muted">Billed amount (top box)</td>
                        <td><NumInput label="Billed amount" id={fieldId('printed_header_total')} disabled={!editable} className={mark('printed_header_total')} value={draft.printed_header_total} onChange={(v) => update({ printed_header_total: v })} /></td>
                        <td />
                        <td>{draft.printed_header_total === null ? <span className="muted">not printed</span> : <Diff printed={draft.printed_header_total} computed={draft.printed_total} />}</td>
                      </tr>
                    </tbody>
                  </table>
                  <p className="explain">
                    Tax is recalculated the way the accounting system does it: per tax rate, rounded down.
                    If the invoice itself is wrong, reject it and ask the supplier for a corrected one. Don't adjust their figures.
                  </p>
                </section>
              )}
            </>
          )}

          {(doc.notes.length > 0 || doc.audit.length > 0) && (
            <section className="section">
              <h2>History</h2>
              <ul className="history">
                {doc.audit.map((a, k) => {
                  const h = describeAudit(a)
                  return (
                    <li key={k}>
                      <span className="when">{fmtTs(a.ts)}</span>
                      <span>
                        {h.title}
                        {h.lines.map((l, j) => <div key={j} className="change">{l}</div>)}
                        {a.action === 'extracted' && doc.notes.map((n, j) => <div key={`n${j}`} className="change">{issueTitle(n.code)}: {n.message}</div>)}
                      </span>
                    </li>
                  )
                })}
              </ul>
              <details className="tech">
                <summary>Extracted data (technical)</summary>
                <pre>{JSON.stringify(doc.raw, null, 2)}</pre>
              </details>
            </section>
          )}

          {editable && (
            <div className="decision">
              {dirty ? (
                <>
                  <span className="why">You have unsaved corrections.</span>
                  <span className="spacer" />
                  <button className="link" disabled={busy} onClick={discard}>Discard</button>
                  <button className="btn primary" disabled={busy} onClick={save}>Save and re-check</button>
                </>
              ) : rejecting ? (
                <div className="reject">
                  <select aria-label="Common reasons" value="" onChange={(e) => setRejectReason(e.target.value)}>
                    <option value="">Choose a reason…</option>
                    {REJECT_REASONS.map((r) => <option key={r} value={r}>{r}</option>)}
                  </select>
                  <input aria-label="Reason" placeholder="Reason (required)" value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} />
                  <button className="link" onClick={() => setRejecting(false)}>Cancel</button>
                  <button className="btn danger" disabled={busy || !rejectReason.trim()} onClick={reject}>Reject invoice</button>
                </div>
              ) : (
                <>
                  <span className="why">{blockReason}</span>
                  <span className="spacer" />
                  <button className="btn danger" disabled={busy} onClick={() => setRejecting(true)}>Reject…</button>
                  <button className="btn primary" disabled={busy || doc.status !== 'READY'} onClick={register}>Register in accounting</button>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </>
  )
}
