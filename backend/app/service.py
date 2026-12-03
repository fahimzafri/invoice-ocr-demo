"""Orchestration: ingest -> extract -> normalize -> validate -> (human) -> register."""

from __future__ import annotations

import functools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from . import accounting, config, db
from .extract import ExtractionError, extract
from .ingest import load_pages, page_count, pdf_text, sha256
from .models import OPEN_STATUSES, Issue, NormalizedInvoice, RawInvoice
from .normalize import normalize
from .validate import Context, OtherDoc, has_errors, validate

log = logging.getLogger("intake")

executor = ThreadPoolExecutor(max_workers=config.EXTRACTION_WORKERS, thread_name_prefix="extract")
# Serialises registration + revalidation. Single instance, so a process lock is enough;
# with several instances this must become a DB-level lock / unique constraint.
register_lock = threading.RLock()


class NotFound(Exception):
    pass


class Conflict(Exception):
    def __init__(self, message: str, issues: Optional[list] = None):
        super().__init__(message)
        self.issues = issues or []


def files_dir() -> Path:
    p = config.DATA_DIR / "files"
    p.mkdir(parents=True, exist_ok=True)
    return p


def file_path(doc: dict) -> Path:
    return files_dir() / f"{doc['sha256']}{doc['suffix']}"


# --------------------------------------------------------------------------- intake


def add_file(file_name: str, data: bytes) -> tuple[dict, bool]:
    """Stores the file and queues extraction. Returns (document, created)."""
    suffix = Path(file_name).suffix.lower()
    if suffix not in config.ALLOWED_SUFFIXES:
        raise ValueError(f"unsupported file type {suffix}")
    sha = sha256(data)
    existing = db.find_by_sha(sha)
    if existing:
        return existing, False  # identical file already received: never process twice
    path = files_dir() / f"{sha}{suffix}"
    path.write_bytes(data)
    doc_id = db.insert_document(file_name, sha, suffix, page_count(path))
    db.audit(doc_id, "received", {"file_name": file_name, "sha256": sha})
    executor.submit(process, doc_id)
    return db.get_document(doc_id), True


def process(doc_id: int, force: bool = False) -> None:
    doc = db.get_document(doc_id)
    if doc is None:
        return
    try:
        model = config.LLM_MODEL
        cached = None if force else db.cache_get(doc["sha256"], model)
        if cached:
            raw_dict, meta = cached
            meta = {**meta, "cached": True}
        else:
            pages = load_pages(file_path(doc).read_bytes(), doc["suffix"])
            result = extract(pages, model)
            raw_dict, meta = result.raw.model_dump(), result.meta
            db.cache_put(doc["sha256"], model, raw_dict, meta)
        raw = RawInvoice.model_validate(raw_dict)
        normalized, notes = normalize(raw, accounting.get_partners(), accounting.get_tax_codes())
        # Status stays PROCESSING until the first validation pass has run, so nobody
        # (reviewer or eval) ever sees an unvalidated document as reviewable.
        db.update_document(doc_id, raw=raw_dict, normalized=normalized.model_dump(),
                           notes=[n.model_dump() for n in notes], meta=meta, error=None)
        db.audit(doc_id, "extracted", {"model": model, "cached": bool(cached), "cost_usd": meta.get("cost_usd")})
    except (ExtractionError, accounting.AccountingUnavailable) as e:
        log.warning("extraction failed for %s: %s", doc_id, e)
        db.update_document(doc_id, status="EXTRACTION_FAILED", error=str(e))
        db.audit(doc_id, "extraction_failed", {"error": str(e)})
        return
    except Exception as e:  # noqa: BLE001 - keep the worker alive, surface the error
        log.exception("unexpected failure for %s", doc_id)
        db.update_document(doc_id, status="EXTRACTION_FAILED", error=f"{type(e).__name__}: {e}")
        return
    if not revalidate_all():
        # Checks could not run (accounting API down). Never leave it looking clean.
        db.update_document(doc_id, status="NEEDS_REVIEW",
                           error="Checks could not run: accounting system unavailable. Save to re-check later.")


# --------------------------------------------------------------------------- validation


def _context(registered: Optional[list] = None) -> tuple[Context, list[dict]]:
    docs = db.list_documents()
    others = []
    for d in docs:
        n = d.get("normalized") or {}
        others.append(OtherDoc(id=d["id"], status=d["status"], partner_code=n.get("partner_code"),
                               invoice_number=n.get("invoice_number"), total=n.get("printed_total"),
                               issue_date=n.get("issue_date"), file_name=d["file_name"]))
    ctx = Context(partners=accounting.get_partners(), tax_codes=accounting.get_tax_codes(),
                  registered=registered if registered is not None else accounting.list_invoices(),
                  others=others, our_company_keyword=config.OUR_COMPANY_KEYWORD)
    return ctx, docs


@functools.lru_cache(maxsize=256)
def _source_text(sha: str, path: str) -> Optional[str]:
    """PDF text layer, keyed by content hash (the file never changes)."""
    try:
        return pdf_text(Path(path))
    except Exception:  # noqa: BLE001 - a broken text layer just means no cross-check
        log.warning("could not read text layer of %s", path)
        return None


def _revalidate(doc: dict, ctx: Context) -> list[Issue]:
    ctx.self_id = doc["id"]
    ctx.source_text = _source_text(doc["sha256"], str(file_path(doc)))
    ctx.human_entered = {c["field"] for a in db.get_audit(doc["id"]) if a["action"] == "edited"
                         for c in (a["details"] or {}).get("changes", [])}
    inv = NormalizedInvoice.model_validate(doc["normalized"])
    issues = validate(inv, ctx)
    status = "NEEDS_REVIEW" if has_errors(issues) else "READY"
    db.update_document(doc["id"], issues=[i.model_dump() for i in issues], status=status)
    return issues


def revalidate_all() -> bool:
    """Re-run checks on every open document (duplicates depend on the others).

    Also picks up freshly extracted documents (PROCESSING with data). Returns False if
    the checks could not run.
    """
    with register_lock:
        try:
            ctx, docs = _context()
        except accounting.AccountingUnavailable as e:
            log.warning("cannot revalidate, accounting API unavailable: %s", e)
            return False
        for d in docs:
            if d.get("normalized") and (d["status"] in OPEN_STATUSES or d["status"] == "PROCESSING"):
                _revalidate(d, ctx)
        return True


# --------------------------------------------------------------------------- human actions


def _flatten(obj, prefix=""):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else k))
        return out
    if isinstance(obj, list):
        out = {}
        for i, v in enumerate(obj):
            out.update(_flatten(v, f"{prefix}[{i}]"))
        if not obj:
            out[prefix] = []
        return out
    return {prefix: obj}


def save_edits(doc_id: int, new: NormalizedInvoice) -> dict:
    doc = _open_doc(doc_id)
    old_flat, new_flat = _flatten(doc["normalized"]), _flatten(new.model_dump())
    changes = [{"field": k, "old": old_flat.get(k), "new": new_flat.get(k)}
               for k in sorted(set(old_flat) | set(new_flat)) if old_flat.get(k) != new_flat.get(k)]
    if changes:
        db.update_document(doc_id, normalized=new.model_dump(), error=None)
        db.audit(doc_id, "edited", {"changes": changes})
    revalidate_all()
    return db.get_document(doc_id)


def acknowledge_annotation(doc_id: int, index: int, note: str) -> dict:
    doc = _open_doc(doc_id)
    n = doc["normalized"]
    if not 0 <= index < len(n["annotations"]):
        raise ValueError("no such annotation")
    n["annotations"][index]["acknowledged"] = True
    db.update_document(doc_id, normalized=n)
    db.audit(doc_id, "annotation_acknowledged", {"annotation": n["annotations"][index]["text"], "note": note})
    revalidate_all()
    return db.get_document(doc_id)


def reject(doc_id: int, reason: str) -> dict:
    doc = db.get_document(doc_id)
    if doc is None:
        raise NotFound(doc_id)
    if doc["status"] == "REGISTERED":
        raise Conflict("Already registered in the accounting system; it cannot be rejected here.")
    db.update_document(doc_id, status="REJECTED", reject_reason=reason)
    db.audit(doc_id, "rejected", {"reason": reason})
    revalidate_all()  # a rejected copy no longer makes others duplicates
    return db.get_document(doc_id)


def _open_doc(doc_id: int) -> dict:
    doc = db.get_document(doc_id)
    if doc is None:
        raise NotFound(doc_id)
    if doc["status"] not in OPEN_STATUSES:
        raise Conflict(f"Document is {doc['status']}; only documents under review can be changed.")
    return doc


def approve(doc_id: int) -> dict:
    """Human approval -> registration. Re-checks everything right before posting."""
    with register_lock:
        doc = _open_doc(doc_id)
        # Fresh view of the accounting system: the API has no idempotency key, this is our guard.
        ctx, _ = _context()
        issues = _revalidate(doc, ctx)
        if has_errors(issues):
            raise Conflict("Resolve the open issues before registering this invoice.", [i.model_dump() for i in issues])

        inv = NormalizedInvoice.model_validate(doc["normalized"])
        payload = accounting.to_payload(inv)
        db.audit(doc_id, "approved", {"payload": payload})
        status, body = accounting.post_invoice(payload)

        if status is None:
            # Outcome unknown (timeout). Check before anyone retries, or we risk a double registration.
            hit = accounting.find_registered(inv.partner_code, inv.invoice_number)
            if hit is None:
                db.audit(doc_id, "registration_unknown", body)
                raise accounting.AccountingUnavailable(body["error"]["message"])
            status, body = 201, {"success": True, "data": hit}

        if status == 201 and body.get("success"):
            acc_id = body["data"]["accounting_id"]
            db.update_document(doc_id, status="REGISTERED", accounting_id=acc_id, error=None)
            db.audit(doc_id, "registered", {"accounting_id": acc_id})
        elif status == 401:
            db.audit(doc_id, "registration_failed", body)
            raise accounting.AccountingUnavailable("Accounting API rejected our API key")
        else:
            err = body.get("error") or {}
            # Our validation should have caught this. Keep the document open with the API's reason.
            msg = f"Accounting API rejected the invoice: {err.get('code')}: {err.get('message')} {err.get('details') or ''}"
            db.update_document(doc_id, status="NEEDS_REVIEW", error=msg)
            db.audit(doc_id, "registration_rejected", body)
    revalidate_all()
    return db.get_document(doc_id)


def approve_all_clean() -> list[dict]:
    """Bulk-approve READY documents with no warnings. Anything with a warning needs a human look."""
    results = []
    for d in db.list_documents():
        if d["status"] != "READY":
            continue
        if any(i["severity"] == "warning" for i in (d.get("issues") or [])):
            continue
        try:
            r = approve(d["id"])
            results.append({"id": d["id"], "status": r["status"], "accounting_id": r.get("accounting_id"), "error": r.get("error")})
        except Conflict as e:
            results.append({"id": d["id"], "status": "NEEDS_REVIEW", "error": str(e)})
    return results


def reset() -> None:
    """Demo helper: clear local documents and the accounting system. The extraction cache is kept."""
    with register_lock:
        db.delete_all_documents()
        accounting.delete_all()
