import { useEffect, useState } from 'react'
import { api } from './api'
import type { AccountingRecord, Master } from './types'
import { fmtDate, yen } from './util'

export default function Ledger({ master }: { master: Master | null }) {
  const [rows, setRows] = useState<AccountingRecord[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    api.accountingInvoices().then(setRows).catch(() => setFailed(true))
  }, [])

  const name = (code: string) => master?.partners.find((p) => p.partner_code === code)?.name ?? code
  const total = rows?.reduce((s, r) => s + r.total_amount, 0) ?? 0

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Accounting ledger</h1>
          <div className="sub">Live from the accounting system: what has actually been entered.</div>
        </div>
        {rows && rows.length > 0 && (
          <div className="actions" style={{ textAlign: 'right' }}>
            <div>
              <div className="label">Total payable</div>
              <div className="serif" style={{ fontSize: 30, lineHeight: 1.1 }}>{yen(total)}</div>
            </div>
          </div>
        )}
      </div>

      {!rows && !failed && <p className="muted">Loading…</p>}
      {failed && <div className="empty"><h2>Unavailable</h2><p>The accounting system could not be reached.</p></div>}
      {rows && rows.length === 0 && <div className="empty"><h2>No entries yet</h2><p>Registered invoices appear here.</p></div>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Entry</th><th>Supplier</th><th>Invoice no.</th><th>Issued</th><th>Due</th>
                <th className="num">Subtotal</th><th className="num">Tax</th><th className="num">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.accounting_id}>
                  <td className="mono">{r.accounting_id}</td>
                  <td>{name(r.partner_code)}</td>
                  <td className="mono">{r.invoice_number}</td>
                  <td>{fmtDate(r.issue_date)}</td>
                  <td>{fmtDate(r.due_date)}</td>
                  <td className="num">{yen(r.subtotal)}</td>
                  <td className="num">{yen(r.tax_amount)}</td>
                  <td className="num"><b>{yen(r.total_amount)}</b></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}
