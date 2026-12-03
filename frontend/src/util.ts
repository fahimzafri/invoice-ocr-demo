import type { AuditEntry, DocSummary, Line } from './types'

export const yen = (n: number | null | undefined) => (n === null || n === undefined ? '—' : `¥${n.toLocaleString('ja-JP')}`)

const DATE_FMT = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
export const fmtDate = (iso: string | null | undefined) => {
  if (!iso) return '—'
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso
  return DATE_FMT.format(new Date(`${iso}T00:00:00`))
}
const TS_FMT = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
export const fmtTs = (ts: string) => TS_FMT.format(new Date(ts))

/** Plain-language titles for check results. The backend message gives the specifics. */
export const ISSUE_TITLE: Record<string, string> = {
  NOT_IN_PDF_TEXT: 'Value not printed in the PDF',
  TOTAL_MISMATCH: "Total doesn't add up",
  SUBTOTAL_MISMATCH: "Subtotal doesn't match the lines",
  TAX_MISMATCH: "Tax doesn't match",
  LINE_MATH: 'Line amount ≠ quantity × price',
  HEADER_TOTAL_MISMATCH: 'Billed amount differs from total',
  DUPLICATE_INVOICE: 'Already received',
  POSSIBLE_DUPLICATE: 'Possible duplicate',
  PARTNER_NOT_FOUND: 'Supplier not in master',
  PARTNER_CONFLICT: "Supplier name doesn't match",
  REG_NO_MISMATCH: "Registration number doesn't match",
  REG_NO_MISSING: 'No registration number',
  HANDWRITTEN_CHANGE: 'Handwritten correction',
  HANDWRITTEN_NOTE: 'Handwritten note',
  LOW_CONFIDENCE: 'Hard to read',
  ADDRESSEE_MISMATCH: 'Not addressed to us',
  MISSING_FIELD: 'Missing information',
  MISSING_TAX_CODE: 'Tax rate unclear',
  UNKNOWN_TAX_CODE: 'Unknown tax rate',
  INVALID_DATE: 'Date not recognised',
  DUE_BEFORE_ISSUE: 'Due before issue date',
  ISSUE_DATE_IN_FUTURE: 'Issue date in the future',
  PARTIAL_QTY_PRICE: 'Quantity or price missing',
  UNIT_DEFAULTED: 'Unit filled in',
  ERA_DATE_CONVERTED: 'Japanese era date converted',
  PARTNER_MATCHED_BY_NAME: 'Supplier matched by name',
  UNPARSEABLE_AMOUNT: 'Amount not recognised',
  UNKNOWN_TAX_RATE: 'Unrecognised tax rate',
}
export const issueTitle = (code: string) => ISSUE_TITLE[code] ?? code.replace(/_/g, ' ').toLowerCase()

export type Tone = 'attn' | 'ok' | 'bad' | 'done' | 'busy'
export type Bucket = 'review' | 'ready' | 'registered' | 'rejected'

/** One place that decides how a document is presented and which tab it belongs to. */
export function presentation(d: Pick<DocSummary, 'status' | 'warnings'>): { label: string; tone: Tone; bucket: Bucket } {
  switch (d.status) {
    case 'PROCESSING': return { label: 'Reading', tone: 'busy', bucket: 'review' }
    case 'EXTRACTION_FAILED': return { label: "Couldn't read", tone: 'bad', bucket: 'review' }
    case 'NEEDS_REVIEW': return { label: 'Needs attention', tone: 'attn', bucket: 'review' }
    case 'READY':
      return d.warnings > 0
        ? { label: 'Check, then register', tone: 'attn', bucket: 'review' }
        : { label: 'Ready to register', tone: 'ok', bucket: 'ready' }
    case 'REGISTERED': return { label: 'Registered', tone: 'done', bucket: 'registered' }
    case 'REJECTED': return { label: 'Rejected', tone: 'bad', bucket: 'rejected' }
  }
}

export function reasonLine(d: DocSummary): string | null {
  if (d.status === 'REJECTED') return d.reject_reason
  if (d.status === 'REGISTERED') return d.accounting_id ? `Entry ${d.accounting_id}` : null
  if (d.status === 'EXTRACTION_FAILED') return 'The file could not be read. Open to retry.'
  if (d.status === 'PROCESSING') return null
  if (!d.top_issue) return null
  const more = d.errors + d.warnings - 1
  return issueTitle(d.top_issue) + (more > 0 ? ` · ${more} more` : '')
}

/** Same rule as the accounting system: tax per tax code on that code's subtotal, rounded down. */
export function computeTotals(lines: Line[], taxCodes: Record<string, number>) {
  const subtotalByCode: Record<string, number> = {}
  let subtotal = 0
  for (const l of lines) {
    const a = l.amount ?? 0
    subtotal += a
    if (l.tax_code && l.tax_code in taxCodes) subtotalByCode[l.tax_code] = (subtotalByCode[l.tax_code] ?? 0) + a
  }
  const taxByCode: Record<string, number> = {}
  for (const [code, s] of Object.entries(subtotalByCode)) taxByCode[code] = Math.floor(s * taxCodes[code])
  const tax = Object.values(taxByCode).reduce((x, y) => x + y, 0)
  return { subtotal, taxByCode, tax, total: subtotal + tax }
}

export const toIntOrNull = (s: string): number | null => {
  const t = s.replace(/[,¥\s]/g, '').replace(/^[△▲]/, '-')
  if (t === '') return null
  const n = Number(t)
  return Number.isInteger(n) ? n : null
}

const FIELD_NAME: Record<string, string> = {
  partner_code: 'Supplier', supplier_name: 'Supplier name', supplier_registration_no: 'Registration no.',
  invoice_number: 'Invoice no.', issue_date: 'Issue date', due_date: 'Due date', printed_subtotal: 'Subtotal',
  printed_total: 'Total', printed_header_total: 'Billed amount', addressee: 'Addressee',
}

function fieldName(path: string): string {
  const line = path.match(/^lines\[(\d+)\]\.(\w+)$/)
  if (line) return `Line ${Number(line[1]) + 1} ${line[2].replace('_', ' ')}`
  const tax = path.match(/^printed_tax_by_code\.(\w+)$/)
  if (tax) return `Tax ${tax[1]}`
  return FIELD_NAME[path] ?? path.replace(/_/g, ' ')
}

const show = (v: unknown) => (v === null || v === undefined || v === '' ? '(empty)' : typeof v === 'number' ? v.toLocaleString('ja-JP') : String(v))

/** Turns the audit log into sentences a reviewer (or auditor) can read. */
export function describeAudit(a: AuditEntry): { title: string; lines: string[] } {
  const d = (a.details ?? {}) as Record<string, unknown>
  switch (a.action) {
    case 'received': return { title: 'Received', lines: [] }
    case 'extracted': return { title: 'Read from the document', lines: [] }
    case 'extraction_failed': return { title: 'Could not be read', lines: [String(d.error ?? '')] }
    case 'edited': {
      const changes = (d.changes as { field: string; old: unknown; new: unknown }[]) ?? []
      return { title: 'Corrected by reviewer', lines: changes.map((c) => `${fieldName(c.field)}: ${show(c.old)} → ${show(c.new)}`) }
    }
    case 'annotation_acknowledged':
      return { title: 'Handwritten note resolved', lines: [`“${d.annotation}”`, ...(d.note ? [`Decision: ${d.note}`] : [])] }
    case 'approved': return { title: 'Approved for registration', lines: [] }
    case 'registered': return { title: `Registered as ${d.accounting_id}`, lines: [] }
    case 'registration_rejected': {
      const err = (d.error ?? {}) as Record<string, unknown>
      return { title: 'Refused by the accounting system', lines: [String(err.message ?? '')] }
    }
    case 'registration_failed':
    case 'registration_unknown': return { title: 'Accounting system unavailable', lines: [] }
    case 'rejected': return { title: 'Rejected', lines: [String(d.reason ?? '')] }
    default: return { title: a.action.replace(/_/g, ' '), lines: [] }
  }
}

export const toast = (message: string) => window.dispatchEvent(new CustomEvent('app:toast', { detail: message }))

export function readPref(key: string): string | null {
  try { return window.sessionStorage.getItem(key) } catch { return null }
}
export function writePref(key: string, value: string) {
  try { window.sessionStorage.setItem(key, value) } catch { /* storage unavailable */ }
}
