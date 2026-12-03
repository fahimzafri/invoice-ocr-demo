from datetime import date

from app.models import Annotation, Line, NormalizedInvoice
from app.validate import Context, OtherDoc, has_errors, validate

PARTNERS = [
    {"partner_code": "P-1001", "name": "株式会社山田製作所", "aliases": ["ヤマダ製作所"], "registration_no": "T1010001000101"},
    {"partner_code": "P-1004", "name": "大阪機械工業株式会社", "aliases": ["大阪機械"], "registration_no": "T4040004000404"},
]
TAX = {"T10": 0.10, "T08": 0.08}


def ctx(**kw):
    base = dict(partners=PARTNERS, tax_codes=TAX, registered=[], today=date(2026, 12, 1))
    base.update(kw)
    return Context(**base)


def good_invoice(**kw) -> NormalizedInvoice:
    base = dict(
        partner_code="P-1001", supplier_name="株式会社山田製作所", supplier_registration_no="T1010001000101",
        addressee="株式会社サンプル商事 経理部", invoice_number="YM-2026-0107",
        issue_date="2026-01-07", due_date="2026-02-28",
        lines=[Line(description="精密部品A-100", quantity=120, unit="個", unit_price=1250, amount=150000, tax_code="T10"),
               Line(description="精密部品B-220", quantity=40, unit="個", unit_price=3400, amount=136000, tax_code="T10"),
               Line(description="梱包・輸送費", unit="式", amount=18000, tax_code="T10")],
        printed_subtotal=304000, printed_tax_by_code={"T10": 30400}, printed_total=334400, printed_header_total=334400,
    )
    base.update(kw)
    return NormalizedInvoice(**base)


def codes(issues):
    return {i.code for i in issues}


def test_clean_invoice_has_no_issues():
    assert validate(good_invoice(), ctx()) == []


def test_supplier_arithmetic_error_is_caught():
    # invoice_09: 134,088 + 13,408 = 147,496 but 147,497 printed
    inv = good_invoice(
        partner_code="P-1004", supplier_name="大阪機械工業株式会社", supplier_registration_no="T4040004000404",
        invoice_number="OSK-26-0128",
        lines=[Line(description="シャフト加工", quantity=37, unit="個", unit_price=2733, amount=101121, tax_code="T10"),
               Line(description="熱処理", quantity=37, unit="個", unit_price=891, amount=32967, tax_code="T10")],
        printed_subtotal=134088, printed_tax_by_code={"T10": 13408}, printed_total=147497, printed_header_total=147497)
    issues = validate(inv, ctx())
    assert codes(issues) == {"TOTAL_MISMATCH"}
    assert issues[0].details["expected"] == 147496


def test_mixed_rates_floor_per_code():
    inv = good_invoice(
        lines=[Line(description="a", quantity=24, unit="個", unit_price=2800, amount=67200, tax_code="T08"),
               Line(description="b", quantity=30, unit="個", unit_price=1200, amount=36000, tax_code="T10"),
               Line(description="c", quantity=48, unit="個", unit_price=180, amount=8640, tax_code="T08"),
               Line(description="d", unit="式", amount=3500, tax_code="T10")],
        printed_subtotal=115340, printed_tax_by_code={"T10": 3950, "T08": 6067},  # 6,067.2 floored
        printed_total=125357, printed_header_total=125357)
    assert validate(inv, ctx()) == []


def test_negative_discount_line():
    inv = good_invoice(
        lines=[Line(description="改修", unit="式", amount=450000, tax_code="T10"),
               Line(description="値引き", unit="式", amount=-30000, tax_code="T10")],
        printed_subtotal=420000, printed_tax_by_code={"T10": 42000}, printed_total=462000, printed_header_total=462000)
    assert validate(inv, ctx()) == []


def test_line_math_misread():
    inv = good_invoice()
    inv.lines[0].amount = 160000
    assert {"LINE_MATH", "SUBTOTAL_MISMATCH"} <= codes(validate(inv, ctx()))


def test_unknown_partner_blocks():
    inv = good_invoice(partner_code=None, supplier_name="新星ロジスティクス株式会社", supplier_registration_no="T9090009000909")
    issues = validate(inv, ctx())
    assert "PARTNER_NOT_FOUND" in codes(issues) and has_errors(issues)


def test_reg_no_mismatch_blocks():
    inv = good_invoice(supplier_registration_no="T4040004000404")
    assert "REG_NO_MISMATCH" in codes(validate(inv, ctx()))


def test_duplicate_in_accounting_system():
    reg = [{"accounting_id": "ACC-0001", "partner_code": "P-1001", "invoice_number": "YM-2026-0107", "total_amount": 334400}]
    assert "DUPLICATE_INVOICE" in codes(validate(good_invoice(), ctx(registered=reg)))


def test_local_duplicate_later_copy_is_flagged_earlier_is_not():
    others = [OtherDoc(1, "READY", "P-1001", "YM-2026-0107", 334400, "2026-01-07"),
              OtherDoc(7, "NEEDS_REVIEW", "P-1001", "YM-2026-0107", 334400, "2026-01-07")]
    assert "DUPLICATE_INVOICE" in codes(validate(good_invoice(), ctx(others=others, self_id=7)))
    assert "DUPLICATE_INVOICE" not in codes(validate(good_invoice(), ctx(others=others, self_id=1)))


def test_original_gets_no_soft_duplicate_warning_from_its_own_copy():
    others = [OtherDoc(1, "READY", "P-1001", "YM-2026-0107", 334400, "2026-01-07"),
              OtherDoc(7, "NEEDS_REVIEW", "P-1001", "YM-2026-0107", 334400, "2026-01-07")]
    assert validate(good_invoice(), ctx(others=others, self_id=1)) == []


def test_same_amount_and_date_different_number_is_soft_duplicate():
    others = [OtherDoc(3, "READY", "P-1001", "YM-2026-9999", 334400, "2026-01-07")]
    issues = validate(good_invoice(), ctx(others=others, self_id=1))
    assert codes(issues) == {"POSSIBLE_DUPLICATE"} and not has_errors(issues)


def test_rejected_copy_does_not_count_as_duplicate():
    others = [OtherDoc(1, "REJECTED", "P-1001", "YM-2026-0107", 334400, "2026-01-07")]
    assert validate(good_invoice(), ctx(others=others, self_id=7)) == []


def test_handwritten_change_blocks_until_acknowledged():
    ann = Annotation(text="→3/15に変更", location_hint="near due date", affects_field="due_date", suggested_value="3/15")
    inv = good_invoice(annotations=[ann])
    assert "HANDWRITTEN_CHANGE" in codes(validate(inv, ctx()))
    inv.annotations[0].acknowledged = True
    assert validate(inv, ctx()) == []


def test_correction_note_blocks_even_if_model_says_no_field_affected():
    # Real Gemini output for invoice_08: partial read, affects_field null.
    inv = good_invoice(annotations=[Annotation(text="5 に変更", location_hint="next to account number")])
    issues = validate(inv, ctx())
    assert "HANDWRITTEN_CHANGE" in codes(issues) and has_errors(issues)


def test_urgent_stamp_is_only_a_warning():
    inv = good_invoice(annotations=[Annotation(text="至急", location_hint="after addressee")])
    assert codes(validate(inv, ctx())) == {"HANDWRITTEN_NOTE"}


def test_receipt_stamp_is_only_a_warning():
    inv = good_invoice(annotations=[Annotation(text="受領 1/20 経理", location_hint="after addressee")])
    issues = validate(inv, ctx())
    assert codes(issues) == {"HANDWRITTEN_NOTE"} and not has_errors(issues)


def test_dates():
    assert "DUE_BEFORE_ISSUE" in codes(validate(good_invoice(due_date="2026-01-01"), ctx()))
    assert "INVALID_DATE" in codes(validate(good_invoice(due_date="3/15"), ctx()))


PDF_TEXT_01 = ("請求書番号: YM-2026-0107 登録番号: T1010001000101 御請求金額（税込） 334,400 精密部品A-100 120 個 "
               "1,250 150,000 精密部品B-220 40 個 3,400 136,000 梱包・輸送費 式 18,000 小計 304,000 "
               "消費税 10%（対象 304,000） 30,400 合計 334,400")


def _codes(issues):
    return [i.code for i in issues]


def test_text_layer_agrees_with_reading():
    assert "NOT_IN_PDF_TEXT" not in _codes(validate(good_invoice(), ctx(source_text=PDF_TEXT_01)))


def test_text_layer_catches_consistent_misread():
    # 1,250 read as 1,260 on BOTH unit price and an amount the model "fixed" to match: the arithmetic
    # on that line still balances, the text layer does not.
    inv = good_invoice()
    inv.lines[0].unit_price, inv.lines[0].amount = 1260, 151200
    issues = validate(inv, ctx(source_text=PDF_TEXT_01))
    bad = [i for i in issues if i.code == "NOT_IN_PDF_TEXT"]
    assert {i.field for i in bad} == {"lines[0]"} and has_errors(issues)


def test_text_layer_catches_wrong_invoice_number_and_trusts_human_edits():
    inv = good_invoice(invoice_number="YM-2026-0101")
    assert "invoice_number" in [i.field for i in validate(inv, ctx(source_text=PDF_TEXT_01)) if i.code == "NOT_IN_PDF_TEXT"]
    # A reviewer typed it in (e.g. a handwritten correction): their value wins over the printed text.
    assert "NOT_IN_PDF_TEXT" not in _codes(validate(inv, ctx(source_text=PDF_TEXT_01, human_entered={"invoice_number"})))


def test_no_text_layer_means_no_check():
    inv = good_invoice(invoice_number="anything")
    assert "NOT_IN_PDF_TEXT" not in _codes(validate(inv, ctx(source_text=None)))
