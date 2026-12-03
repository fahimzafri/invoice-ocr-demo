import type { AccountingRecord, DocDetail, DocSummary, Health, Master, NormalizedInvoice, Stats } from './types'

export class ApiError extends Error {
  status: number
  body: unknown
  constructor(status: number, message: string, body: unknown) {
    super(message)
    this.status = status
    this.body = body
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init)
  const text = await res.text()
  const body = text ? JSON.parse(text) : null
  if (!res.ok) {
    const detail = body && typeof body === 'object' && 'detail' in body ? String(body.detail) : res.statusText
    throw new ApiError(res.status, detail, body)
  }
  return body as T
}

const json = (method: string, data?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: data === undefined ? undefined : JSON.stringify(data),
})

export const api = {
  health: () => req<Health>('/api/health'),
  master: () => req<Master>('/api/master'),
  stats: () => req<Stats>('/api/stats'),
  list: () => req<DocSummary[]>('/api/documents'),
  get: (id: number) => req<DocDetail>(`/api/documents/${id}`),
  save: (id: number, inv: NormalizedInvoice) => req<DocDetail>(`/api/documents/${id}`, json('PUT', inv)),
  approve: (id: number) => req<DocDetail>(`/api/documents/${id}/approve`, json('POST')),
  reject: (id: number, reason: string) => req<DocDetail>(`/api/documents/${id}/reject`, json('POST', { reason })),
  retry: (id: number) => req<DocSummary>(`/api/documents/${id}/retry`, json('POST')),
  acknowledge: (id: number, index: number, note: string) =>
    req<DocDetail>(`/api/documents/${id}/annotations/${index}/acknowledge`, json('POST', { note })),
  importSamples: () => req<(DocSummary & { duplicate_file: boolean })[]>('/api/documents/import-samples', json('POST')),
  upload: (files: FileList) => {
    const fd = new FormData()
    Array.from(files).forEach((f) => fd.append('files', f))
    return req<(DocSummary & { duplicate_file: boolean })[]>('/api/documents', { method: 'POST', body: fd })
  },
  approveClean: () =>
    req<{ id: number; status: string; accounting_id?: string; error?: string }[]>('/api/approve-clean', json('POST')),
  reset: () => req<{ ok: boolean }>('/api/reset', json('POST')),
  accountingInvoices: () => req<AccountingRecord[]>('/api/accounting/invoices'),
  pageUrl: (id: number, n: number) => `/api/documents/${id}/pages/${n}`,
}
