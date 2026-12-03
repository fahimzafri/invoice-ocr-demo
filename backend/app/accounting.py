"""Client for the existing accounting system API (spec cannot be changed)."""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx

from . import config
from .models import NormalizedInvoice


class AccountingUnavailable(RuntimeError):
    pass


# One shared, thread-safe client. Creating an httpx.Client per call costs ~0.35 s
# (it builds a TLS context even for plain HTTP), which made every approval feel slow.
_http = httpx.Client(base_url=config.ACCOUNTING_URL, timeout=10,
                     headers={"X-API-Key": config.ACCOUNTING_API_KEY})


def _get(path: str) -> dict:
    try:
        r = _http.get(path)
    except httpx.HTTPError as e:
        raise AccountingUnavailable(str(e)) from e
    body = r.json()
    if not body.get("success"):
        raise AccountingUnavailable(f"{path}: {body.get('error')}")
    return body["data"]


def health() -> bool:
    try:
        return _http.get("/health").status_code == 200
    except httpx.HTTPError:
        return False


_MASTER_TTL_S = 60
_master_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, fetch):
    """Master data changes rarely; a short TTL keeps new suppliers visible within a minute."""
    hit = _master_cache.get(key)
    if hit and time.monotonic() - hit[0] < _MASTER_TTL_S:
        return hit[1]
    value = fetch()
    _master_cache[key] = (time.monotonic(), value)
    return value


def get_partners() -> list[dict]:
    return _cached("partners", lambda: _get("/partners")["partners"])


def get_tax_codes() -> dict[str, float]:
    return _cached("tax_codes", lambda: {t["tax_code"]: t["rate"] for t in _get("/tax-codes")["tax_codes"]})


def list_invoices() -> list[dict]:
    return _get("/invoices")["invoices"]


def find_registered(partner_code: str, invoice_number: str) -> Optional[dict]:
    return next((r for r in list_invoices()
                 if r["partner_code"] == partner_code and r["invoice_number"] == invoice_number), None)


def delete_all() -> int:
    try:
        return _http.delete("/invoices").json()["data"]["removed"]
    except httpx.HTTPError as e:
        raise AccountingUnavailable(str(e)) from e


def to_payload(inv: NormalizedInvoice) -> dict[str, Any]:
    """Send what the supplier printed. Validation has already proved it equals the API's recalculation."""
    return {
        "partner_code": inv.partner_code,
        "invoice_number": inv.invoice_number,
        "issue_date": inv.issue_date,
        "due_date": inv.due_date,
        "currency": "JPY",
        "lines": [{"description": l.description, "quantity": l.quantity, "unit": l.unit,
                   "unit_price": l.unit_price, "amount": l.amount, "tax_code": l.tax_code}
                  for l in inv.lines],
        "subtotal": inv.printed_subtotal,
        "tax_amount": inv.printed_tax_total,
        "total_amount": inv.printed_total,
    }


def post_invoice(payload: dict) -> tuple[Optional[int], dict]:
    """Returns (http_status, body). status None means the outcome is unknown (timeout / network)."""
    try:
        r = _http.post("/invoices", json=payload)
        return r.status_code, r.json()
    except httpx.HTTPError as e:
        return None, {"success": False, "error": {"code": "NETWORK", "message": str(e)}}
