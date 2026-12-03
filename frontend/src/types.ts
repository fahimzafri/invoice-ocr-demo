export type Status = 'PROCESSING' | 'EXTRACTION_FAILED' | 'NEEDS_REVIEW' | 'READY' | 'REGISTERED' | 'REJECTED'
export type Severity = 'error' | 'warning' | 'info'

export interface Issue {
  code: string
  severity: Severity
  field: string | null
  message: string
  details?: Record<string, unknown> | null
}

export interface Line {
  description: string
  quantity: number | null
  unit: string
  unit_price: number | null
  amount: number | null
  tax_code: string | null
}

export interface Annotation {
  text: string
  location_hint: string
  affects_field: string | null
  suggested_value: string | null
  acknowledged: boolean
}

export interface NormalizedInvoice {
  partner_code: string | null
  supplier_name: string | null
  supplier_registration_no: string | null
  addressee: string | null
  invoice_number: string | null
  issue_date: string | null
  due_date: string | null
  lines: Line[]
  printed_subtotal: number | null
  printed_tax_by_code: Record<string, number>
  printed_total: number | null
  printed_header_total: number | null
  annotations: Annotation[]
  uncertain_fields: string[]
}

export interface DocSummary {
  id: number
  file_name: string
  status: Status
  created_at: string
  supplier_name: string | null
  partner_code: string | null
  invoice_number: string | null
  issue_date: string | null
  total: number | null
  errors: number
  warnings: number
  accounting_id: string | null
  error: string | null
  reject_reason: string | null
  top_issue: string | null
}

export interface AuditEntry {
  ts: string
  action: string
  details: Record<string, unknown> | null
}

export interface DocDetail extends DocSummary {
  page_count: number
  normalized: NormalizedInvoice | null
  raw: unknown
  notes: Issue[]
  issues: Issue[]
  meta: Record<string, unknown> | null
  audit: AuditEntry[]
}

export interface Partner {
  partner_code: string
  name: string
  aliases: string[]
  registration_no: string
}

export interface Master {
  partners: Partner[]
  tax_codes: Record<string, number>
}

export interface Stats {
  documents: number
  by_status: Record<string, number>
  llm_calls: number
  total_cost_usd: number
  avg_cost_usd: number | null
  avg_latency_s: number | null
  avg_prompt_tokens: number | null
  avg_completion_tokens: number | null
}

export interface Health {
  ok: boolean
  accounting_api: boolean
  reader_configured: boolean
}

export interface AccountingRecord {
  accounting_id: string
  partner_code: string
  invoice_number: string
  issue_date: string
  due_date: string
  subtotal: number
  tax_amount: number
  total_amount: number
  line_count: number
}
