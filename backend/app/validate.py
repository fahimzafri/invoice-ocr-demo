"""Verification of extracted data. The LLM reads, this module checks.

Every check is deterministic and independent of the model:
  - arithmetic cross-checks (the document checks itself: lines -> subtotal -> tax -> total)
  - master data (partner master, tax codes)
  - history (duplicates, locally and in the accounting system)
  - things only a human can decide (handwritten changes)

Severity:
  error   -> blocks approval until fixed (or the invoice is rejected)
  warning -> approval allowed, but excluded from bulk approval: a human must look
  info    -> FYI, does not affect routing
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from .models import Issue, NormalizedInvoice
from .normalize import match_partner

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

FIELD_LABELS = {
    "invoice_number": "invoice number", "issue_date": "issue date", "due_date": "due date",
    "partner_code": "supplier", "supplier_name": "supplier name", "supplier_registration_no": "registration number",
    "lines": "line items", "printed_total": "total", "printed_subtotal": "subtotal", "subtotal": "subtotal",
    "total": "total", "header_total": "billed amount", "tax_rows": "tax", "addressee": "addressee",
}


@dataclass
class OtherDoc:
    id: int
    status: str
    partner_code: Optional[str]
    invoice_number: Optional[str]
    total: Optional[int]
    issue_date: Optional[str]
    file_name: str = ""


@dataclass
class Context:
    partners: list[dict]
    tax_codes: dict[str, float]
    registered: list[dict]  # from GET /invoices on the accounting API
    others: list[OtherDoc] = field(default_factory=list)
    self_id: Optional[int] = None
    our_company_keyword: str = "サンプル商事"
    today: date = field(default_factory=date.today)
    source_text: Optional[str] = None  # embedded text layer of a digital PDF, None for scans
    human_entered: set = field(default_factory=set)  # fields a reviewer typed in (trusted over the PDF text)


def expected_tax_by_code(inv: NormalizedInvoice, tax_codes: dict[str, float]) -> dict[str, int]:
    """Same rule as the accounting API: per tax code, on that code's subtotal, rounded down."""
    by_code: dict[str, int] = {}
    for line in inv.lines:
        if line.tax_code in tax_codes and line.amount is not None:
            by_code[line.tax_code] = by_code.get(line.tax_code, 0) + line.amount
    return {code: math.floor(sub * tax_codes[code]) for code, sub in by_code.items()}


def _err(code, field, message, **details):
    return Issue(code=code, severity="error", field=field, message=message, details=details or None)


def _warn(code, field, message, **details):
    return Issue(code=code, severity="warning", field=field, message=message, details=details or None)


def validate(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    issues: list[Issue] = []
    issues += _check_required(inv, ctx)
    issues += _check_dates(inv, ctx)
    issues += _check_arithmetic(inv, ctx)
    issues += _check_partner(inv, ctx)
    issues += _check_duplicates(inv, ctx)
    issues += _check_annotations(inv)
    issues += _check_misc(inv, ctx)
    issues += _check_text_layer(inv, ctx)
    return issues


# --------------------------------------------------------------------------- checks


def _check_required(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    out = []
    if not inv.invoice_number:
        out.append(_err("MISSING_FIELD", "invoice_number", "Invoice number is missing"))
    if not inv.lines:
        out.append(_err("MISSING_FIELD", "lines", "No line items were extracted"))
    for i, line in enumerate(inv.lines):
        if not line.description:
            out.append(_err("MISSING_FIELD", f"lines[{i}].description", f"Line {i + 1}: description is missing"))
        if not line.unit:
            out.append(_err("MISSING_FIELD", f"lines[{i}].unit", f"Line {i + 1}: unit is missing"))
        if line.amount is None:
            out.append(_err("MISSING_FIELD", f"lines[{i}].amount", f"Line {i + 1}: amount is missing"))
        if line.tax_code is None:
            out.append(_err("MISSING_TAX_CODE", f"lines[{i}].tax_code",
                            f"Line {i + 1}: tax rate could not be determined (several rates on the invoice, none printed on this line)"))
        elif line.tax_code not in ctx.tax_codes:
            out.append(_err("UNKNOWN_TAX_CODE", f"lines[{i}].tax_code",
                            f"Line {i + 1}: unknown tax code {line.tax_code}"))
    return out


def _check_dates(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    out = []
    parsed = {}
    for field_name, label in (("issue_date", "Issue date"), ("due_date", "Due date")):
        v = getattr(inv, field_name)
        if not v:
            out.append(_err("MISSING_FIELD", field_name, f"{label} is missing"))
            continue
        if not ISO_DATE.match(v):
            out.append(_err("INVALID_DATE", field_name, f"{label} '{v}' is not a valid YYYY-MM-DD date"))
            continue
        try:
            parsed[field_name] = date.fromisoformat(v)
        except ValueError:
            out.append(_err("INVALID_DATE", field_name, f"{label} '{v}' is not a real date"))
    if "issue_date" in parsed and "due_date" in parsed and parsed["due_date"] < parsed["issue_date"]:
        out.append(_err("DUE_BEFORE_ISSUE", "due_date", "Due date is earlier than the issue date"))
    if "issue_date" in parsed and parsed["issue_date"] > ctx.today:
        out.append(_warn("ISSUE_DATE_IN_FUTURE", "issue_date", "Issue date is in the future"))
    return out


def _check_arithmetic(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    """The document must agree with itself. A misread digit almost always breaks one of these.

    We never "fix" a mismatch by sending recomputed numbers: either the model misread
    (a human corrects the field) or the supplier made an error (reject and contact them).
    """
    out = []
    for i, line in enumerate(inv.lines):
        if line.quantity is not None and line.unit_price is not None and line.amount is not None:
            if line.quantity * line.unit_price != line.amount:
                out.append(_err("LINE_MATH", f"lines[{i}].amount",
                                f"Line {i + 1}: {line.quantity} × {line.unit_price:,} = {line.quantity * line.unit_price:,}, but amount reads {line.amount:,}",
                                expected=line.quantity * line.unit_price, printed=line.amount))
        elif (line.quantity is None) != (line.unit_price is None):
            out.append(_warn("PARTIAL_QTY_PRICE", f"lines[{i}].quantity",
                             f"Line {i + 1}: only one of quantity / unit price was read"))

    if any(line.amount is None for line in inv.lines):
        return out  # cannot cross-check totals without all amounts

    computed_subtotal = sum(line.amount for line in inv.lines)
    if inv.printed_subtotal is None:
        out.append(_err("MISSING_FIELD", "printed_subtotal", "Printed subtotal (小計) was not read"))
    elif inv.printed_subtotal != computed_subtotal:
        out.append(_err("SUBTOTAL_MISMATCH", "printed_subtotal",
                        f"Sum of lines is {computed_subtotal:,} but the printed subtotal is {inv.printed_subtotal:,}",
                        expected=computed_subtotal, printed=inv.printed_subtotal))

    expected_tax = expected_tax_by_code(inv, ctx.tax_codes)
    if not inv.printed_tax_by_code:
        out.append(_err("MISSING_FIELD", "printed_tax_by_code", "Printed consumption tax (消費税) was not read"))
    else:
        for code in sorted(set(expected_tax) | set(inv.printed_tax_by_code)):
            exp, got = expected_tax.get(code), inv.printed_tax_by_code.get(code)
            if exp != got:
                if isinstance(exp, int) and isinstance(got, int):
                    msg = f"Tax {code}: expected {exp:,} (per rate, rounded down) but printed {got:,}"
                else:
                    msg = f"Tax {code}: expected {exp}, printed {got} (tax rows and line rates disagree)"
                out.append(_err("TAX_MISMATCH", "printed_tax_by_code", msg, tax_code=code, expected=exp, printed=got))

    expected_total = computed_subtotal + sum(expected_tax.values())
    if inv.printed_total is None:
        out.append(_err("MISSING_FIELD", "printed_total", "Printed total (合計) was not read"))
    elif inv.printed_total != expected_total:
        out.append(_err("TOTAL_MISMATCH", "printed_total",
                        f"Lines + tax = {expected_total:,} but the printed total is {inv.printed_total:,} "
                        f"(difference {inv.printed_total - expected_total:+,} yen). If the document really says this, it is a supplier error: reject and contact them.",
                        expected=expected_total, printed=inv.printed_total))

    if inv.printed_header_total is not None and inv.printed_total is not None and inv.printed_header_total != inv.printed_total:
        out.append(_err("HEADER_TOTAL_MISMATCH", "printed_header_total",
                        f"Amount in the 御請求金額 box ({inv.printed_header_total:,}) differs from the 合計 ({inv.printed_total:,})"))
    return out


def _check_partner(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    out = []
    codes = {p["partner_code"]: p for p in ctx.partners}
    if not inv.partner_code:
        out.append(_err("PARTNER_NOT_FOUND", "partner_code",
                        f"Supplier '{inv.supplier_name}' (登録番号 {inv.supplier_registration_no or '—'}) is not in the partner master. "
                        "It must be added to the accounting system before this invoice can be registered."))
        return out
    if inv.partner_code not in codes:
        out.append(_err("PARTNER_NOT_FOUND", "partner_code", f"Partner code {inv.partner_code} does not exist"))
        return out

    master = codes[inv.partner_code]
    if not inv.supplier_registration_no:
        out.append(_warn("REG_NO_MISSING", "supplier_registration_no",
                         "No registration number (登録番号) read; supplier identity rests on the name only"))
    elif inv.supplier_registration_no != master.get("registration_no"):
        m = match_partner(None, inv.supplier_registration_no, ctx.partners)
        other = f" It belongs to {m['by_reg_no']}." if m["by_reg_no"] else ""
        out.append(_err("REG_NO_MISMATCH", "supplier_registration_no",
                        f"Registration number {inv.supplier_registration_no} does not match {inv.partner_code}'s "
                        f"({master.get('registration_no')}).{other} Check for a misread, or a different supplier.",
                        ))

    name_match = match_partner(inv.supplier_name, None, ctx.partners)["by_name"]
    if inv.supplier_name and name_match and name_match != inv.partner_code:
        out.append(_err("PARTNER_CONFLICT", "partner_code",
                        f"Supplier name '{inv.supplier_name}' matches {name_match}, but the selected partner is {inv.partner_code}"))
    return out


def _check_duplicates(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    """Duplicate payment is the failure the client explicitly worried about."""
    out = []
    if not inv.partner_code or not inv.invoice_number:
        return out
    key = (inv.partner_code, inv.invoice_number)

    hit = next((r for r in ctx.registered if (r["partner_code"], r["invoice_number"]) == key), None)
    if hit:
        out.append(_err("DUPLICATE_INVOICE", "invoice_number",
                        f"Already registered in the accounting system as {hit.get('accounting_id')} "
                        f"(total {hit.get('total_amount', 0):,}). Do not register again.",
                        accounting_id=hit.get("accounting_id")))
        return out

    # Locally: an earlier document (lower id) with the same key wins; later ones are duplicates.
    for o in ctx.others:
        if o.id == ctx.self_id or o.status == "REJECTED":
            continue
        if (o.partner_code, o.invoice_number) == key and (o.id < (ctx.self_id or 0) or o.status == "REGISTERED"):
            state = "already registered" if o.status == "REGISTERED" else "waiting in this queue"
            out.append(_err("DUPLICATE_INVOICE", "invoice_number",
                            f"The same supplier and invoice number arrived earlier as {o.file_name or 'another file'} "
                            f"({state}). This is most likely the same invoice received twice. Reject this copy.",
                            other_document_id=o.id))
            return out

    total = inv.printed_total
    for o in ctx.others:
        if o.id == ctx.self_id or o.status == "REJECTED":
            continue
        if (o.partner_code == inv.partner_code and o.invoice_number != inv.invoice_number
                and total is not None and o.total == total and o.issue_date == inv.issue_date):
            out.append(_warn("POSSIBLE_DUPLICATE", "invoice_number",
                             f"{o.file_name or 'Another invoice'} from the same supplier has the same amount and issue date, "
                             f"but a different number ({o.invoice_number}). Make sure this isn't a re-issue.",
                             other_document_id=o.id))
    return out


# Words that mean "something on this document was changed by hand". Deliberately not
# left to the model: in testing it transcribed "→3/15に変更" as "5 に変更" and judged
# that it affected no field. A correction mark must block approval regardless.
CORRECTION_MARKERS = ("変更", "訂正", "修正", "取消", "取り消", "削除", "差替", "差し替", "誤", "→", "⇒")


def _is_correction(text: str) -> bool:
    t = unicodedata.normalize("NFKC", text)
    return any(m in t for m in CORRECTION_MARKERS)


def _check_annotations(inv: NormalizedInvoice) -> list[Issue]:
    out = []
    for i, a in enumerate(inv.annotations):
        if a.acknowledged:
            continue
        where = f" ({a.location_hint})" if a.location_hint else ""
        if not a.affects_field and _is_correction(a.text):
            out.append(_err("HANDWRITTEN_CHANGE", None,
                            f"Written by hand{where}. It isn't clear what it changes, possibly the due date "
                            "or the bank account. Check the document, correct the field if needed, then mark it resolved.",
                            annotation_index=i))
        elif a.affects_field:
            label = FIELD_LABELS.get(a.affects_field, a.affects_field)
            out.append(_err("HANDWRITTEN_CHANGE", a.affects_field,
                            f"Written by hand{where}. It may change the {label}"
                            + (f" to {a.suggested_value}" if a.suggested_value else "")
                            + ". Decide which value is correct, then mark it resolved.",
                            annotation_index=i))
        else:
            out.append(_warn("HANDWRITTEN_NOTE", None,
                             f"Written or stamped on the document{where}. Usually harmless, but take a look.",
                             annotation_index=i))
    return out


def _check_misc(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    out = []
    for f in inv.uncertain_fields:
        out.append(_warn("LOW_CONFIDENCE", f,
                         f"The {FIELD_LABELS.get(f, f)} was hard to read on this document. Check it against the image."))
    if inv.addressee and ctx.our_company_keyword not in inv.addressee:
        out.append(_warn("ADDRESSEE_MISMATCH", "addressee",
                         f"Invoice is addressed to '{inv.addressee}', not to us"))
    return out


def _text_numbers(text: str) -> set[int]:
    """Every integer printed in the text layer: '1,250' and '１，２５０' both -> 1250."""
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    return {int(n) for n in re.findall(r"\d+", t)}


def _check_text_layer(inv: NormalizedInvoice, ctx: Context) -> list[Issue]:
    """Digital PDFs carry their own characters. Every number the model read must literally
    appear there; this catches a misread or invented digit even when it happens to keep the
    arithmetic consistent. Scans have no text layer and rely on the arithmetic checks alone."""
    if not ctx.source_text:
        return []
    printed = _text_numbers(ctx.source_text)
    flat = re.sub(r"\s", "", unicodedata.normalize("NFKC", ctx.source_text))
    out = []
    # (key as recorded in the edit history, field the reviewer is sent to, value)
    amounts = [("printed_subtotal", "printed_subtotal", inv.printed_subtotal),
               ("printed_total", "printed_total", inv.printed_total),
               ("printed_header_total", "header_total", inv.printed_header_total),
               *[(f"printed_tax_by_code.{c}", "tax_rows", v) for c, v in inv.printed_tax_by_code.items()]]
    for i, ln in enumerate(inv.lines):
        amounts += [(f"lines[{i}].{a}", f"lines[{i}]", getattr(ln, a)) for a in ("amount", "unit_price", "quantity")]
    seen = set()
    for key, f, v in amounts:
        if v is None or key in ctx.human_entered or abs(v) in printed or (f, abs(v)) in seen:
            continue
        seen.add((f, abs(v)))
        out.append(_err("NOT_IN_PDF_TEXT", f,
                        f"{abs(v):,} does not appear anywhere in this PDF's text. It was probably misread; "
                        f"check it against the document."))
    for f in ("invoice_number", "supplier_registration_no"):
        val = getattr(inv, f)
        if f in ctx.human_entered:
            continue
        if val and re.sub(r"\s", "", unicodedata.normalize("NFKC", val)) not in flat:
            out.append(_err("NOT_IN_PDF_TEXT", f,
                            f"The {FIELD_LABELS[f]} '{val}' does not appear in this PDF's text. Check it against the document."))
    return out


def has_errors(issues: list[Issue]) -> bool:
    return any(i.severity == "error" for i in issues)
