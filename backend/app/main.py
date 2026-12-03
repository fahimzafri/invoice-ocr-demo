"""HTTP API + static frontend."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import accounting, config, db, service
from .ingest import load_pages
from .models import NormalizedInvoice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="Invoice Intake", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(service.Conflict)
def _conflict(_, exc: service.Conflict):
    return JSONResponse(status_code=409, content={"detail": str(exc), "issues": exc.issues})


@app.exception_handler(accounting.AccountingUnavailable)
def _unavailable(_, exc: accounting.AccountingUnavailable):
    return JSONResponse(status_code=503, content={"detail": f"Accounting system unavailable: {exc}"})


@app.exception_handler(service.NotFound)
def _not_found(_, exc: service.NotFound):
    return JSONResponse(status_code=404, content={"detail": f"Document {exc} not found"})


# --------------------------------------------------------------------------- views


def _summary(d: dict) -> dict:
    n = d.get("normalized") or {}
    issues = d.get("issues") or []
    return {
        "id": d["id"], "file_name": d["file_name"], "status": d["status"], "created_at": d["created_at"],
        "supplier_name": n.get("supplier_name"), "partner_code": n.get("partner_code"),
        "invoice_number": n.get("invoice_number"), "issue_date": n.get("issue_date"),
        "total": n.get("printed_total"),
        "errors": sum(i["severity"] == "error" for i in issues),
        "warnings": sum(i["severity"] == "warning" for i in issues),
        "accounting_id": d.get("accounting_id"), "error": d.get("error"),
        "reject_reason": d.get("reject_reason"),
        # The most important open issue, so the queue can say *why* without opening the invoice.
        "top_issue": next((i["code"] for sev in ("error", "warning") for i in issues if i["severity"] == sev), None),
    }


def _detail(d: dict) -> dict:
    return {**_summary(d), "page_count": d["page_count"], "normalized": d.get("normalized"), "raw": d.get("raw"),
            "notes": d.get("notes") or [], "issues": d.get("issues") or [], "meta": d.get("meta"),
            "audit": db.get_audit(d["id"])}


# --------------------------------------------------------------------------- routes


@app.get("/api/health")
def health():
    return {"ok": True, "accounting_api": accounting.health(), "reader_configured": bool(config.OPENROUTER_API_KEY)}


@app.get("/api/master")
def master():
    return {"partners": accounting.get_partners(), "tax_codes": accounting.get_tax_codes()}


@app.get("/api/documents")
def list_documents():
    return [_summary(d) for d in db.list_documents()]


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int):
    d = db.get_document(doc_id)
    if d is None:
        raise service.NotFound(doc_id)
    return _detail(d)


@app.post("/api/documents")
async def upload(files: list[UploadFile] = File(...)):
    out = []
    for f in files:
        data = await f.read()
        if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(413, f"{f.filename} exceeds {config.MAX_UPLOAD_MB} MB")
        try:
            doc, created = service.add_file(f.filename or "upload", data)
        except ValueError as e:
            raise HTTPException(400, str(e))
        out.append({**_summary(doc), "duplicate_file": not created})
    return out


@app.post("/api/documents/import-samples")
def import_samples():
    out = []
    for path in sorted(config.INVOICES_DIR.iterdir()):
        if path.suffix.lower() in config.ALLOWED_SUFFIXES:
            doc, created = service.add_file(path.name, path.read_bytes())
            out.append({**_summary(doc), "duplicate_file": not created})
    return out


@app.get("/api/documents/{doc_id}/pages/{n}")
def page_image(doc_id: int, n: int):
    d = db.get_document(doc_id)
    if d is None:
        raise service.NotFound(doc_id)
    cache = config.DATA_DIR / "pages" / f"{d['sha256']}_{n}.jpg"
    if not cache.exists():
        pages = load_pages(service.file_path(d).read_bytes(), d["suffix"])
        if not 0 <= n < len(pages):
            raise HTTPException(404, "no such page")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(pages[n].jpeg)
    return Response(cache.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.put("/api/documents/{doc_id}")
def save(doc_id: int, body: NormalizedInvoice):
    return _detail(service.save_edits(doc_id, body))


class AckBody(BaseModel):
    note: str = ""


@app.post("/api/documents/{doc_id}/annotations/{index}/acknowledge")
def acknowledge(doc_id: int, index: int, body: AckBody):
    return _detail(service.acknowledge_annotation(doc_id, index, body.note))


@app.post("/api/documents/{doc_id}/approve")
def approve(doc_id: int):
    return _detail(service.approve(doc_id))


class RejectBody(BaseModel):
    reason: str


@app.post("/api/documents/{doc_id}/reject")
def reject(doc_id: int, body: RejectBody):
    if not body.reason.strip():
        raise HTTPException(400, "A reason is required")
    return _detail(service.reject(doc_id, body.reason.strip()))


@app.post("/api/documents/{doc_id}/retry")
def retry(doc_id: int):
    d = db.get_document(doc_id)
    if d is None:
        raise service.NotFound(doc_id)
    if d["status"] != "EXTRACTION_FAILED":
        raise service.Conflict("Only failed extractions can be retried")
    db.update_document(doc_id, status="PROCESSING", error=None)
    service.executor.submit(service.process, doc_id, True)
    return _summary(db.get_document(doc_id))


@app.post("/api/approve-clean")
def approve_clean():
    return service.approve_all_clean()


@app.post("/api/reset")
def reset():
    service.reset()
    return {"ok": True}


@app.get("/api/accounting/invoices")
def accounting_invoices():
    return accounting.list_invoices()


@app.get("/api/stats")
def stats():
    docs = db.list_documents()
    # Every real LLM call is in the extraction cache (survives demo resets), so measure from there.
    metas = [m for m in db.cache_metas() if m.get("model") == config.LLM_MODEL and m.get("attempts", 0) > 0]
    by_status: dict[str, int] = {}
    for d in docs:
        by_status[d["status"]] = by_status.get(d["status"], 0) + 1
    n = len(metas)
    return {
        "documents": len(docs), "by_status": by_status, "llm_calls": n,
        "total_cost_usd": round(sum(m.get("cost_usd", 0) for m in metas), 5),
        "avg_cost_usd": round(sum(m.get("cost_usd", 0) for m in metas) / n, 5) if n else None,
        "avg_latency_s": round(sum(m.get("latency_s", 0) for m in metas) / n, 2) if n else None,
        "avg_prompt_tokens": round(sum(m.get("prompt_tokens", 0) for m in metas) / n) if n else None,
        "avg_completion_tokens": round(sum(m.get("completion_tokens", 0) for m in metas) / n) if n else None,
    }


# --------------------------------------------------------------------------- frontend

if config.FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=config.FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        target = config.FRONTEND_DIST / path
        if path and target.is_file() and config.FRONTEND_DIST in target.resolve().parents:
            return FileResponse(target)
        return FileResponse(config.FRONTEND_DIST / "index.html")
