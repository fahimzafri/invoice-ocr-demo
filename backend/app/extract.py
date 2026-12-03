"""LLM extraction via OpenRouter (OpenAI-compatible chat completions with images).

The model only *transcribes*. It is told not to calculate, correct or infer. All
interpretation happens in normalize.py and all checking in validate.py.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from . import config
from .ingest import Page
from .models import RawInvoice

SYSTEM_PROMPT = """You transcribe Japanese supplier invoices (請求書) into JSON for an accounting team.

Rules. Follow them exactly:
1. Transcribe values EXACTLY as printed. Do not calculate, correct, round or infer anything.
   If the printed total looks wrong, still return what is printed.
2. Keep amounts as printed strings, including symbols: "¥240,900", "△30,000" (△ / ▲ mean minus).
3. Keep dates as printed: "2026年1月7日", "2026/01/18", "令和8年2月5日". Do not convert eras.
4. If a field or cell is blank on the document, return null. Never guess a value.
5. lines: every item row in the item table, across ALL pages, in order. Do not include
   subtotal / tax / total rows as lines. If the table has a per-line tax rate column (税率), fill tax_rate.
6. tax_rows: one entry per printed 消費税 row, e.g. {"rate": "10%", "taxable_base": "304,000", "tax": "30,400"}.
7. header_total: the amount in the 御請求金額 box near the top. total: the 合計 at the bottom.
8. supplier = the issuer (請求元), usually top-right with its 登録番号. addressee = the 御中 company.
9. annotations: list EVERY handwritten mark, stamp or manual correction (any ink that is not
   part of the printed form). Do NOT apply them to other fields: the printed value stays in its field.
   - text: transcription of the note
   - location_hint: where it is (e.g. "next to the payment due date", "after addressee")
   - affects_field: if the note appears to change an invoice field, one of
     invoice_number, issue_date, due_date, lines, printed_total, partner_code; otherwise null.
     A receipt stamp like "受領 1/20" does not change any field → null.
     Notes with 変更 / 訂正 / an arrow (→) ARE changes: transcribe the whole note including
     any date or number before the arrow, and give your best guess for affects_field.
   - suggested_value: the new value the note implies, as written (e.g. "3/15"), else null.
   - acknowledged: always false.
10. uncertain_fields: names of fields you could not read with confidence (blurry, overlapping, cut off).
Return ONLY the JSON object."""

_NULLABLE_STR = {"type": ["string", "null"]}

RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["supplier_name", "supplier_registration_no", "addressee", "invoice_number", "issue_date",
                 "due_date", "header_total", "lines", "subtotal", "tax_rows", "total", "annotations",
                 "uncertain_fields"],
    "properties": {
        "supplier_name": _NULLABLE_STR,
        "supplier_registration_no": _NULLABLE_STR,
        "addressee": _NULLABLE_STR,
        "invoice_number": _NULLABLE_STR,
        "issue_date": _NULLABLE_STR,
        "due_date": _NULLABLE_STR,
        "header_total": _NULLABLE_STR,
        "lines": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["description", "quantity", "unit", "unit_price", "tax_rate", "amount"],
            "properties": {"description": {"type": "string"}, "quantity": _NULLABLE_STR, "unit": _NULLABLE_STR,
                           "unit_price": _NULLABLE_STR, "tax_rate": _NULLABLE_STR, "amount": _NULLABLE_STR}}},
        "subtotal": _NULLABLE_STR,
        "tax_rows": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["rate", "taxable_base", "tax"],
            "properties": {"rate": _NULLABLE_STR, "taxable_base": _NULLABLE_STR, "tax": _NULLABLE_STR}}},
        "total": _NULLABLE_STR,
        "annotations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["text", "location_hint", "affects_field", "suggested_value", "acknowledged"],
            "properties": {"text": {"type": "string"}, "location_hint": {"type": "string"},
                           "affects_field": _NULLABLE_STR, "suggested_value": _NULLABLE_STR,
                           "acknowledged": {"type": "boolean"}}}},
        "uncertain_fields": {"type": "array", "items": {"type": "string"}},
    },
}


class ExtractionError(RuntimeError):
    pass


@dataclass
class ExtractionResult:
    raw: RawInvoice
    meta: dict  # model, tokens, cost, latency, attempts


def _content(pages: list[Page]) -> list[dict]:
    parts: list[dict] = [{"type": "text", "text": f"This invoice has {len(pages)} page(s)."}]
    for i, p in enumerate(pages, 1):
        if p.text:
            parts.append({"type": "text", "text":
                          f"Page {i} has an embedded PDF text layer. Use it as the authoritative source for characters "
                          f"and digits, and the image for layout and handwriting:\n<<<\n{p.text}\n>>>"})
        b64 = base64.b64encode(p.jpeg).decode()
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return parts


def _parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object in response")
    return json.loads(text[start:end + 1])


def extract(pages: list[Page], model: str | None = None) -> ExtractionResult:
    if not config.OPENROUTER_API_KEY:
        raise ExtractionError("OPENROUTER_API_KEY is not set")
    model = model or config.LLM_MODEL
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _content(pages)}]
    response_format = {"type": "json_schema",
                       "json_schema": {"name": "invoice", "strict": True, "schema": RESPONSE_SCHEMA}}

    meta = {"model": model, "attempts": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0,
            "latency_s": 0.0}
    last_error = None
    started = time.monotonic()
    with httpx.Client(timeout=config.LLM_TIMEOUT_S) as client:
        for attempt in range(3):
            meta["attempts"] = attempt + 1
            body = {"model": model, "messages": messages, "temperature": 0,
                    "response_format": response_format, "usage": {"include": True}}
            try:
                r = client.post(config.OPENROUTER_URL, json=body, headers={
                    "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                    "X-Title": "Invoice Intake Demo",
                })
            except httpx.HTTPError as e:
                last_error = f"network error: {e}"
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 400 and response_format["type"] == "json_schema":
                # Provider doesn't support strict schemas: fall back to plain JSON mode.
                response_format = {"type": "json_object"}
                last_error = f"json_schema unsupported: {r.text[:200]}"
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last_error = f"HTTP {r.status_code}: {r.text[:200]}"
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise ExtractionError(f"OpenRouter HTTP {r.status_code}: {r.text[:500]}")

            payload = r.json()
            usage = payload.get("usage") or {}
            meta["prompt_tokens"] += usage.get("prompt_tokens", 0)
            meta["completion_tokens"] += usage.get("completion_tokens", 0)
            meta["cost_usd"] += float(usage.get("cost") or 0)
            meta["provider"] = payload.get("provider")
            if payload.get("error"):
                last_error = f"provider error: {payload['error']}"
                continue
            text = payload["choices"][0]["message"].get("content") or ""
            try:
                raw = RawInvoice.model_validate(_parse_json(text))
            except (ValueError, ValidationError) as e:
                # Feed the error back once so the model can repair its output.
                last_error = f"invalid JSON from model: {e}"
                messages = messages + [{"role": "assistant", "content": text},
                                       {"role": "user", "content": f"That was not valid JSON for the schema ({e}). Return only the corrected JSON object."}]
                continue
            for a in raw.annotations:
                a.acknowledged = False  # only humans acknowledge
            meta["latency_s"] = round(time.monotonic() - started, 2)
            return ExtractionResult(raw=raw, meta=meta)

    raise ExtractionError(f"extraction failed after {meta['attempts']} attempts: {last_error}")
