"""Data shapes.

Three layers, deliberately separate:
  RawInvoice        what the LLM transcribed, as printed (strings). Never edited.
  NormalizedInvoice deterministic Python conversion of RawInvoice. The human edits this.
  Issue             output of validation. Recomputed on every change, never stored as truth.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


def _to_str(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(v)
    return v


# --------------------------------------------------------------------------- raw (LLM)


class RawLine(BaseModel):
    description: str = ""
    quantity: Optional[str] = None
    unit: Optional[str] = None
    unit_price: Optional[str] = None
    tax_rate: Optional[str] = None
    amount: Optional[str] = None

    _coerce = field_validator("quantity", "unit_price", "tax_rate", "amount", "unit", mode="before")(_to_str)


class RawTaxRow(BaseModel):
    rate: Optional[str] = None
    taxable_base: Optional[str] = None
    tax: Optional[str] = None

    _coerce = field_validator("rate", "taxable_base", "tax", mode="before")(_to_str)


class Annotation(BaseModel):
    text: str = ""
    location_hint: str = ""
    affects_field: Optional[str] = None  # e.g. "due_date" when a handwritten note changes it
    suggested_value: Optional[str] = None
    acknowledged: bool = False  # set by a human reviewer, never by the LLM


class RawInvoice(BaseModel):
    supplier_name: Optional[str] = None
    supplier_registration_no: Optional[str] = None
    addressee: Optional[str] = None
    invoice_number: Optional[str] = None
    issue_date: Optional[str] = None
    due_date: Optional[str] = None
    header_total: Optional[str] = None
    lines: list[RawLine] = Field(default_factory=list)
    subtotal: Optional[str] = None
    tax_rows: list[RawTaxRow] = Field(default_factory=list)
    total: Optional[str] = None
    annotations: list[Annotation] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(default_factory=list)

    _coerce = field_validator("header_total", "subtotal", "total", mode="before")(_to_str)


# --------------------------------------------------------------------------- normalized


class Line(BaseModel):
    description: str = ""
    quantity: Optional[int] = None
    unit: str = ""
    unit_price: Optional[int] = None
    amount: Optional[int] = None
    tax_code: Optional[str] = None


class NormalizedInvoice(BaseModel):
    """Shaped like the accounting API payload, plus the printed totals for cross-checks."""

    partner_code: Optional[str] = None
    supplier_name: Optional[str] = None
    supplier_registration_no: Optional[str] = None
    addressee: Optional[str] = None
    invoice_number: Optional[str] = None
    issue_date: Optional[str] = None  # ISO if parseable, otherwise the raw string (flagged)
    due_date: Optional[str] = None
    lines: list[Line] = Field(default_factory=list)
    # Values as printed on the document (never recomputed by us):
    printed_subtotal: Optional[int] = None
    printed_tax_by_code: dict[str, int] = Field(default_factory=dict)
    printed_total: Optional[int] = None
    printed_header_total: Optional[int] = None
    annotations: list[Annotation] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(default_factory=list)

    @property
    def printed_tax_total(self) -> Optional[int]:
        return sum(self.printed_tax_by_code.values()) if self.printed_tax_by_code else None


# --------------------------------------------------------------------------- issues

Severity = Literal["error", "warning", "info"]


class Issue(BaseModel):
    code: str
    severity: Severity
    field: Optional[str] = None
    message: str
    details: Optional[dict] = None


# --------------------------------------------------------------------------- statuses

# PROCESSING  -> extraction running
# EXTRACTION_FAILED
# NEEDS_REVIEW -> at least one error; approval blocked
# READY        -> no errors (may have warnings); can be approved
# REGISTERED   -> posted to accounting system
# REJECTED     -> human rejected with a reason (supplier error, duplicate, ...)
OPEN_STATUSES = ("NEEDS_REVIEW", "READY")
