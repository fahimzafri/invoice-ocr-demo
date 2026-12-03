# Screenshots

Captured from the running app with the 12 sample invoices.

| File | Shows |
|---|---|
| `01_queue_attention.png` | The queue: each invoice that needs a person says why (already received, total doesn't add up, supplier not in master, handwriting) |
| `02_queue_ready.png` | Invoices that passed every check, registered in one click |
| `03_review_09_total.png` | invoice_09: printed total is ¥1 off from lines + tax, so it's blocked as a supplier error |
| `04_review_08_handwriting.png` | invoice_08: the model read only "5 に変更"; the correction marker blocks it regardless |
| `05_review_01_clean.png` | A clean invoice: document beside the editable data, printed vs recalculated totals |
| `06_review_07_duplicate.png` | invoice_07: a rescan of invoice_01, refused as a duplicate with a link to the earlier copy |
| `07_review_registered.png` | A registered invoice with its accounting entry number and history |
| `08_ledger.png` | Live `GET /invoices` from the accounting system |
| `11_flow_08_resolved.png` | invoice_08 after the reviewer entered 2026-03-15 and resolved the notes |
| `12_flow_after_register.png` | After registering, the page moves on to the next open invoice |
| `09_mobile_queue.png`, `10_mobile_review.png` | Phone width |
