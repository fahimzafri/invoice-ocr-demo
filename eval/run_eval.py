"""End-to-end evaluation against hand-typed ground truth.

Runs the real pipeline through the running app's HTTP API (locally or on Cloud Run):
  reset -> import the 12 samples -> wait for extraction -> compare field by field.

    python eval/run_eval.py                       # against http://localhost:8000
    python eval/run_eval.py --base-url https://...run.app
    python eval/run_eval.py --register            # also bulk-approve clean ones and check the API

The number that matters most is UNSAFE: invoices that should need a human but were
routed READY. It must be 0. Field accuracy tells you how much reviewers will have to fix.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
FIELDS = ["invoice_number", "partner_code", "issue_date", "due_date", "line_amounts", "subtotal", "tax_by_code", "total"]


def actual_fields(doc: dict) -> dict:
    n = doc.get("normalized") or {}
    return {
        "invoice_number": n.get("invoice_number"),
        "partner_code": n.get("partner_code"),
        "issue_date": n.get("issue_date"),
        "due_date": n.get("due_date"),
        "line_amounts": [l.get("amount") for l in n.get("lines", [])],
        "subtotal": n.get("printed_subtotal"),
        "tax_by_code": n.get("printed_tax_by_code"),
        "total": n.get("printed_total"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--no-reset", action="store_true", help="keep existing documents")
    ap.add_argument("--register", action="store_true", help="bulk-approve clean invoices afterwards")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()

    truth = {t["file"]: t for t in json.loads((HERE / "ground_truth.json").read_text(encoding="utf-8"))}
    c = httpx.Client(base_url=args.base_url, timeout=60)

    if not args.no_reset:
        c.post("/api/reset").raise_for_status()
    c.post("/api/documents/import-samples").raise_for_status()

    deadline = time.time() + args.timeout
    while True:
        docs = c.get("/api/documents").json()
        pending = [d for d in docs if d["status"] == "PROCESSING"]
        print(f"\r  waiting for extraction: {len(docs) - len(pending)}/{len(docs)} done", end="", flush=True)
        if not pending:
            break
        if time.time() > deadline:
            print("\n! timeout")
            return 2
        time.sleep(2)
    print()

    field_ok = {f: 0 for f in FIELDS}
    rows, unsafe, routed_ok = [], [], 0
    details = []
    for d in sorted(docs, key=lambda d: d["file_name"]):
        t = truth.get(d["file_name"])
        if not t:
            continue
        full = c.get(f"/api/documents/{d['id']}").json()
        act = actual_fields(full)
        wrong = []
        for f in FIELDS:
            if act[f] == t[f]:
                field_ok[f] += 1
            else:
                wrong.append(f)
        codes = {i["code"] for i in full.get("issues", [])}
        status_ok = d["status"] == t["expected_status"]
        issue_ok = t["expected_issue"] is None or t["expected_issue"] in codes
        routed_ok += status_ok and issue_ok
        if t["expected_status"] == "NEEDS_REVIEW" and d["status"] == "READY":
            unsafe.append(d["file_name"])
        rows.append((d["file_name"], t["expected_status"], d["status"], "ok" if status_ok and issue_ok else "MISS",
                     ",".join(sorted(codes)) or "-", ",".join(wrong) or "-"))
        details.append({"file": d["file_name"], "status": d["status"], "issues": sorted(codes),
                        "wrong_fields": {f: {"expected": t[f], "actual": act[f]} for f in wrong},
                        "meta": full.get("meta")})

    n = len(rows)
    print(f"\n{'file':<16}{'expected':<14}{'actual':<14}{'route':<6} {'issues':<46} wrong fields")
    for r in rows:
        print(f"{r[0]:<16}{r[1]:<14}{r[2]:<14}{r[3]:<6} {r[4][:45]:<46} {r[5]}")

    print("\nField accuracy (extraction vs ground truth):")
    for f in FIELDS:
        print(f"  {f:<16}{field_ok[f]:>3}/{n}")
    print(f"\nRouting correct: {routed_ok}/{n}")
    print(f"UNSAFE (should need review, routed READY): {len(unsafe)} {unsafe or ''}")

    stats = c.get("/api/stats").json()
    print(f"\nReading cost: {stats['llm_calls']} real extractions, total ${stats['total_cost_usd']}, "
          f"avg ${stats['avg_cost_usd']}/invoice, avg {stats['avg_latency_s']}s, "
          f"avg tokens in/out {stats['avg_prompt_tokens']}/{stats['avg_completion_tokens']}")

    if args.register:
        res = c.post("/api/approve-clean").json()
        reg = c.get("/api/accounting/invoices").json()
        print(f"\nBulk-approved {sum(r['status'] == 'REGISTERED' for r in res)}/{len(res)} clean invoices; "
              f"accounting system now holds {len(reg)} invoice(s).")

    out = HERE / "results"
    out.mkdir(exist_ok=True)
    path = out / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"field_accuracy": field_ok, "n": n, "routing_correct": routed_ok, "unsafe": unsafe,
                                "stats": stats, "details": details}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nDetails written to {path}")
    return 1 if unsafe else 0


if __name__ == "__main__":
    sys.exit(main())
