"""Deterministic conversion of LLM transcriptions into API-shaped values.

No LLM here: everything is pure Python so it can be unit-tested. The LLM is told to
transcribe exactly what is printed; interpretation (eras, △ minus signs, tax codes)
happens here where it is predictable.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Optional

from .models import Issue, Line, NormalizedInvoice, RawInvoice

ERA_OFFSETS = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988}

_CORP_TOKENS = [
    "株式会社", "有限会社", "合同会社", "合名会社", "合資会社",
    "(株)", "(有)", "(同)", "㈱", "㈲",
]


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


# --------------------------------------------------------------------------- amounts


class ParseError(ValueError):
    pass


_KANJI_DIGITS = {"〇": 0, "零": 0, "一": 1, "壱": 1, "二": 2, "弐": 2, "三": 3, "参": 3, "四": 4,
                 "五": 5, "伍": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_KANJI_SMALL = {"十": 10, "拾": 10, "百": 100, "千": 1000, "阡": 1000}
_KANJI_LARGE = {"万": 10_000, "萬": 10_000, "億": 100_000_000}
_KANJI_ALL = set(_KANJI_DIGITS) | set(_KANJI_SMALL) | set(_KANJI_LARGE)


def _kanji_to_int(s: str) -> int:
    """'壱拾万' -> 100000, '三千五百' -> 3500, '一二〇〇' -> 1200 (digit-by-digit style)."""
    if all(c in _KANJI_DIGITS for c in s):
        return int("".join(str(_KANJI_DIGITS[c]) for c in s))
    total = section = digit = 0
    for c in s:
        if c in _KANJI_DIGITS:
            digit = _KANJI_DIGITS[c]
        elif c in _KANJI_SMALL:
            section += (digit or 1) * _KANJI_SMALL[c]
            digit = 0
        else:  # 万 / 億
            total += ((section + digit) or 1) * _KANJI_LARGE[c]
            section = digit = 0
    return total + section + digit


def parse_amount(value: Optional[str]) -> Optional[int]:
    """'¥1,250' -> 1250, '△30,000' -> -30000, '' -> None. Decimals raise.

    Also handles the Japanese ways of writing amounts: '¥110,000-' / '¥110,000.-' (a trailing
    dash so nobody can add digits), '金110,000円也', '一金壱拾万円也', '(税込)' labels, ※ marks.
    """
    if value is None:
        return None
    s = nfkc(str(value)).strip()
    if s in ("", "-", "—", "ー", "−"):
        return None
    s = re.sub(r"\(?(税込み?|税抜き?|税別|内税|外税)\)?", "", s)
    s = re.sub(r"^[※*\s]+|[※*\s]+$", "", s)
    s = re.sub(r"^一?金", "", s)
    s = re.sub(r"(円也|也|\.-|\.ー|-|ー|—|−)$", "", s.strip())
    negative = False
    if s and s[0] in "△▲-−":
        negative = True
        s = s[1:]
    s = re.sub(r"[¥,円\s]", "", s)
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    if s and all(c in _KANJI_ALL for c in s):
        n = _kanji_to_int(s)
        return -n if negative else n
    if not re.fullmatch(r"\d+", s):
        raise ParseError(f"not an integer yen amount: {value!r}")
    n = int(s)
    return -n if negative else n


def parse_rate(value: Optional[str]) -> Optional[int]:
    """'10%' -> 10, '軽減8%' -> 8, '※8%' -> 8."""
    if value is None:
        return None
    m = re.search(r"(\d+)\s*%", nfkc(str(value)))
    if not m:
        return None
    return int(m.group(1))


# --------------------------------------------------------------------------- dates


def parse_date(value: Optional[str]) -> Optional[date]:
    """Accepts 2026年1月7日, 2026/01/18, 2026-01-18, 2026.1.18, 令和8年2月5日, R8.2.5."""
    if value is None:
        return None
    s = nfkc(str(value)).strip().replace(" ", "")
    if not s:
        return None

    m = re.fullmatch(r"(令和|平成|R|H)(\d{1,2}|元)[年./-](\d{1,2})[月./-](\d{1,2})日?", s)
    if m:
        era, y, mo, d = m.groups()
        year = ERA_OFFSETS[era] + (1 if y == "元" else int(y))
        return date(year, int(mo), int(d))

    m = re.fullmatch(r"(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        return date(y, mo, d)

    raise ParseError(f"unrecognised date: {value!r}")


# --------------------------------------------------------------------------- partners


# Variant characters that print differently on letterheads, stamps and in the master.
_NAME_FOLD = str.maketrans({"ヶ": "ケ", "ヵ": "カ", "髙": "高", "﨑": "崎", "嶋": "島", "邊": "辺", "邉": "辺",
                            "齋": "斎", "齊": "斉", "濱": "浜", "澤": "沢", "櫻": "桜",
                            "‐": "-", "－": "-", "・": "", "･": "", ".": ""})


def strip_corp(name: str) -> str:
    """Comparable form of a company name: NFKC (half-width kana, full-width letters), the
    corporate form removed wherever it sits (株式会社○○ / ○○株式会社 / ㈱), variant kanji
    (髙→高, 﨑→崎) and punctuation folded."""
    s = nfkc(name)
    s = s.replace("（", "(").replace("）", ")")
    for token in _CORP_TOKENS:
        s = s.replace(nfkc(token), "")
    s = s.translate(_NAME_FOLD)
    return re.sub(r"\s+", "", s)


def normalize_reg_no(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    s = re.sub(r"[\s-]", "", nfkc(value)).upper()
    return s or None


def match_partner(supplier_name: Optional[str], reg_no: Optional[str], partners: list[dict]) -> dict:
    """Returns {"by_reg_no": code|None, "by_name": code|None}.

    Registration number (適格請求書発行事業者登録番号) is the strongest key; names vary
    (ヤマダ製作所 vs 株式会社山田製作所), so names are matched against the master's aliases too.
    """
    reg = normalize_reg_no(reg_no)
    by_reg = next((p["partner_code"] for p in partners if reg and normalize_reg_no(p.get("registration_no")) == reg), None)

    by_name = None
    if supplier_name:
        target = strip_corp(supplier_name)
        candidates = []
        for p in partners:
            for n in [p["name"], *p.get("aliases", [])]:
                cand = strip_corp(n)
                if not cand:
                    continue
                if cand == target:
                    candidates.append((0, p["partner_code"]))
                elif len(cand) >= 3 and len(target) >= 3 and (cand in target or target in cand):
                    candidates.append((1, p["partner_code"]))
        if candidates:
            best = min(c[0] for c in candidates)
            codes = {c[1] for c in candidates if c[0] == best}
            if len(codes) == 1:
                by_name = codes.pop()
    return {"by_reg_no": by_reg, "by_name": by_name}


# --------------------------------------------------------------------------- main


def rate_to_code(rate: Optional[int], tax_codes: dict[str, float]) -> Optional[str]:
    if rate is None:
        return None
    for code, r in tax_codes.items():
        if round(r * 100) == rate:
            return code
    return None


def normalize(raw: RawInvoice, partners: list[dict], tax_codes: dict[str, float]) -> tuple[NormalizedInvoice, list[Issue]]:
    """Returns the normalized invoice plus notes about what had to be interpreted.

    Notes are informational/warnings produced only at extraction time (e.g. a unit was
    defaulted). Hard problems are left in the data (None / raw string) so that
    validation flags them, and keeps flagging them until a human fixes them.
    """
    notes: list[Issue] = []
    inv = NormalizedInvoice(
        supplier_name=raw.supplier_name,
        supplier_registration_no=normalize_reg_no(raw.supplier_registration_no),
        addressee=raw.addressee,
        invoice_number=nfkc(raw.invoice_number).strip() if raw.invoice_number else None,
        annotations=raw.annotations,
        uncertain_fields=raw.uncertain_fields,
    )

    # Dates: keep the raw string if it can't be parsed; validation will flag it.
    for field in ("issue_date", "due_date"):
        rv = getattr(raw, field)
        try:
            d = parse_date(rv)
            setattr(inv, field, d.isoformat() if d else None)
            if d and rv and re.search(r"令和|平成|^R|^H", nfkc(rv)):
                notes.append(Issue(code="ERA_DATE_CONVERTED", severity="info", field=field,
                                   message=f"Japanese era date '{rv}' converted to {d.isoformat()}"))
        except (ParseError, ValueError):
            setattr(inv, field, rv)

    # Amounts printed on the document.
    def amt(field_name: str, value: Optional[str]) -> Optional[int]:
        try:
            return parse_amount(value)
        except ParseError:
            notes.append(Issue(code="UNPARSEABLE_AMOUNT", severity="warning", field=field_name,
                               message=f"Could not read '{value}' as a yen amount"))
            return None

    inv.printed_subtotal = amt("printed_subtotal", raw.subtotal)
    inv.printed_total = amt("printed_total", raw.total)
    inv.printed_header_total = amt("printed_header_total", raw.header_total)

    for row in raw.tax_rows:
        code = rate_to_code(parse_rate(row.rate), tax_codes)
        tax = amt("printed_tax_by_code", row.tax)
        if code is None:
            notes.append(Issue(code="UNKNOWN_TAX_RATE", severity="warning", field="printed_tax_by_code",
                               message=f"Tax row with rate '{row.rate}' does not map to a known tax code"))
            continue
        if tax is not None:
            inv.printed_tax_by_code[code] = inv.printed_tax_by_code.get(code, 0) + tax

    # Lines: per-line tax rate if printed, else the single rate on the invoice.
    single_code = next(iter(inv.printed_tax_by_code)) if len(inv.printed_tax_by_code) == 1 else None
    for i, rl in enumerate(raw.lines):
        line = Line(description=(rl.description or "").strip())
        line.amount = amt(f"lines[{i}].amount", rl.amount)
        line.quantity = amt(f"lines[{i}].quantity", rl.quantity)
        line.unit_price = amt(f"lines[{i}].unit_price", rl.unit_price)

        code = rate_to_code(parse_rate(rl.tax_rate), tax_codes)
        if code is None and single_code:
            code = single_code
        line.tax_code = code

        unit = (rl.unit or "").strip()
        if not unit:
            unit = "式" if line.quantity is None else "個"
            notes.append(Issue(code="UNIT_DEFAULTED", severity="info", field=f"lines[{i}].unit",
                               message=f"No unit printed; defaulted to '{unit}' (the API requires one)"))
        line.unit = unit
        inv.lines.append(line)

    # Partner suggestion. Conflicts are judged in validation, not here.
    m = match_partner(inv.supplier_name, inv.supplier_registration_no, partners)
    inv.partner_code = m["by_reg_no"] or m["by_name"]
    if inv.partner_code and m["by_reg_no"] is None:
        notes.append(Issue(code="PARTNER_MATCHED_BY_NAME", severity="info", field="partner_code",
                           message=f"Supplier matched to {inv.partner_code} by name/alias (registration number did not match)"))
    return inv, notes
