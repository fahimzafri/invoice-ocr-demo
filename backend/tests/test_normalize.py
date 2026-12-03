from datetime import date

import pytest

from app.models import RawInvoice, RawLine, RawTaxRow
from app.normalize import ParseError, match_partner, normalize, parse_amount, parse_date

PARTNERS = [
    {"partner_code": "P-1001", "name": "株式会社山田製作所", "aliases": ["ヤマダ製作所", "山田製作所"], "registration_no": "T1010001000101"},
    {"partner_code": "P-1002", "name": "有限会社佐藤商店", "aliases": ["佐藤商店"], "registration_no": "T2020002000202"},
    {"partner_code": "P-1005", "name": "みらいITソリューションズ株式会社", "aliases": ["みらいIT"], "registration_no": "T5050005000505"},
]
TAX = {"T10": 0.10, "T08": 0.08}


@pytest.mark.parametrize("raw,expected", [
    ("150,000", 150000), ("¥240,900", 240900), ("△30,000", -30000), ("▲1,000", -1000),
    ("１２，０００", 12000), ("1,250円", 1250), (None, None), ("", None), (" ", None),
])
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


def test_parse_amount_rejects_decimals():
    with pytest.raises(ParseError):
        parse_amount("12.5")


@pytest.mark.parametrize("raw,expected", [
    ("2026年1月7日", date(2026, 1, 7)),
    ("2026/01/18", date(2026, 1, 18)),
    ("2026-03-31", date(2026, 3, 31)),
    ("令和8年2月5日", date(2026, 2, 5)),
    ("令和8年3月31日", date(2026, 3, 31)),
    ("R8.2.5", date(2026, 2, 5)),
    ("令和元年5月1日", date(2019, 5, 1)),
    ("２０２６年２月１０日", date(2026, 2, 10)),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


def test_parse_date_rejects_garbage():
    with pytest.raises(ParseError):
        parse_date("3/15")  # no year: must not be guessed


@pytest.mark.parametrize("name,reg,expected", [
    ("株式会社山田製作所", "T1010001000101", {"by_reg_no": "P-1001", "by_name": "P-1001"}),
    ("ヤマダ製作所", "T1010001000101", {"by_reg_no": "P-1001", "by_name": "P-1001"}),
    ("みらいＩＴソリューションズ株式会社", None, {"by_reg_no": None, "by_name": "P-1005"}),
    ("新星ロジスティクス株式会社", "T9090009000909", {"by_reg_no": None, "by_name": None}),
])
def test_match_partner(name, reg, expected):
    assert match_partner(name, reg, PARTNERS) == expected


def test_normalize_single_rate_and_default_unit():
    raw = RawInvoice(
        supplier_name="株式会社山田製作所", supplier_registration_no="T1010001000101",
        invoice_number="YM-2026-0107", issue_date="2026年1月7日", due_date="2026年2月28日",
        lines=[RawLine(description="精密部品A-100", quantity="120", unit_price="1,250", amount="150,000"),
               RawLine(description="梱包・輸送費", amount="18,000")],
        subtotal="168,000", tax_rows=[RawTaxRow(rate="10%", tax="16,800")], total="184,800",
    )
    inv, notes = normalize(raw, PARTNERS, TAX)
    assert inv.partner_code == "P-1001"
    assert inv.issue_date == "2026-01-07"
    assert [l.tax_code for l in inv.lines] == ["T10", "T10"]
    assert [l.unit for l in inv.lines] == ["個", "式"]
    assert inv.printed_tax_by_code == {"T10": 16800}
    assert {n.code for n in notes} == {"UNIT_DEFAULTED"}


def test_normalize_mixed_rates_and_era_dates():
    raw = RawInvoice(
        supplier_name="有限会社佐藤商店", supplier_registration_no="T2020002000202",
        invoice_number="X-1", issue_date="令和8年2月5日", due_date="令和8年3月31日",
        lines=[RawLine(description="a", unit="箱", quantity="12", unit_price="8,600", tax_rate="8%", amount="103,200"),
               RawLine(description="b", unit="式", tax_rate="10%", amount="6,800")],
        subtotal="110,000", tax_rows=[RawTaxRow(rate="10%", tax="680"), RawTaxRow(rate="8%", tax="8,256")],
        total="118,936",
    )
    inv, notes = normalize(raw, PARTNERS, TAX)
    assert inv.issue_date == "2026-02-05" and inv.due_date == "2026-03-31"
    assert [l.tax_code for l in inv.lines] == ["T08", "T10"]
    assert inv.printed_tax_by_code == {"T10": 680, "T08": 8256}
    assert "ERA_DATE_CONVERTED" in {n.code for n in notes}


def test_normalize_keeps_unparseable_date_for_validation():
    raw = RawInvoice(invoice_number="X", issue_date="2026年1月7日", due_date="3/15", lines=[])
    inv, _ = normalize(raw, PARTNERS, TAX)
    assert inv.due_date == "3/15"  # not guessed; validation flags it


@pytest.mark.parametrize("raw,expected", [
    ("¥110,000-", 110000), ("¥110,000.-", 110000), ("￥110,000－", 110000),   # trailing dash against tampering
    ("金110,000円也", 110000), ("一金壱拾万円也", 100000), ("110,000円(税込)", 110000),
    ("三千五百", 3500), ("壱萬弐阡", 12000), ("一二〇〇", 1200), ("※1,000", 1000), ("△ 500", -500),
])
def test_parse_amount_japanese_conventions(raw, expected):
    assert parse_amount(raw) == expected


@pytest.mark.parametrize("name,expected", [
    ("㈱山田製作所", "P-1001"), ("山田製作所㈱", "P-1001"), ("（株）山田製作所", "P-1001"),
    ("株式会社　山田製作所", "P-1001"), ("ﾔﾏﾀﾞ製作所", "P-1001"),          # half-width kana, full-width space
])
def test_match_partner_name_variants(name, expected):
    assert match_partner(name, None, PARTNERS)["by_name"] == expected


def test_strip_corp_folds_variant_kanji():
    from app.normalize import strip_corp
    assert strip_corp("髙橋商事株式会社") == strip_corp("高橋商事") == "高橋商事"
    assert strip_corp("ケ崎物産") == strip_corp("ヶ﨑物産")
