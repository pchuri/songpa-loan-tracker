"""대출한 책솔이가 책솔이 현황에 '입수'로 남아 두 번 세어지지 않는지. 자료는 모두 지어낸 것이다."""

import asyncio
from datetime import datetime

import pytest

from songpa_cli.html_view import _book_cells
from songpa_cli.plan import build_plan, format_plan_text
from songpa_cli.report import build_report
from songpa_core import actions, copies, splib

COLLECTION = """<table><thead><tr><th>도서관</th><th>대출상태</th><th>등록번호</th></tr></thead><tbody>{}</tbody></table>"""


def collection_row(manage="MB", reg="CM1"):
    return f'<tr class="{manage}"><td>[거마]</td><td>대출불가</td><td> {reg} </td></tr>'


def loan(title="시험 책", reg="CM1", library="거마", booksole=True):
    return {"title": title, "library": library, "loan_date": "2026.12.08", "due_date": "2026.12.22",
            "is_booksole": booksole, "rec_key": f"K{reg}", "reg_no": reg, "manage_code": "MB"}


def entry(title="시험 책", status="입수", provider="거마", receiver="영어"):
    return {"title": title, "status": status, "receiving_library": receiver, "providing_library": provider,
            "reg_no": "", "manage_code": "", "transaction_no": "", "applied_date": "2026.12.06"}


def copy(title="시험 책", reg="CM1", library="거마도서관"):
    return {"title": title, "library": library, "reg_no": reg, "manage_code": "MB" if reg else None,
            "collection_args": {"recKey": "1"}}


@pytest.fixture
def catalog(monkeypatch):
    """공개 검색 대역. searched에 검색한 제목이 남는다."""
    state = {"results": [copy()], "partial": False, "copies": [("MB", "CM1")], "searched": [], "error": None}

    async def search(title, pages):
        state["searched"].append(title)
        if state["error"]:
            raise state["error"]
        return {"results": state["results"], "partial": state["partial"]}

    async def collection(args):
        return state["copies"]

    monkeypatch.setattr(copies, "search_books", search)
    monkeypatch.setattr(copies, "_collection_copies", collection)
    return state


def merge(loans, entries):
    asyncio.run(copies.attach_loaned_copy_ids(loans, entries))
    return splib.merge_loans_and_interlibrary(loans, entries)


def assert_kept_apart(loans, entries):
    books, _, warnings = merge(loans, entries)
    assert len(books) == len(loans) + len(entries)
    assert any(b.get("possible_duplicate") for b in books) and warnings


def test_proven_same_copy_is_one_book_with_its_pickup_library(catalog):
    books, count, warnings = merge([loan()], [entry()])
    assert (len(books), count, warnings) == (1, 1, [])
    assert (books[0]["receiving_library"], books[0]["providing_library"]) == ("영어", "거마")
    assert books[0]["due_date"] == "2026.12.22"


def test_row_without_button_is_proven_by_the_collection_table(catalog):
    catalog["results"] = [copy(reg=None)]
    assert len(merge([loan()], [entry()])[0]) == 1
    catalog["copies"] = [("MB", "CM1"), ("MH", "WM1")]  # 다른 도서관의 복본은 상관없다
    assert len(merge([loan()], [entry()])[0]) == 1


@pytest.mark.parametrize("found", [[], [("MB", "CM2")], [("MB", "CM1"), ("MB", "CM2")]])
def test_collection_table_without_proof_keeps_both(catalog, found):
    catalog["results"], catalog["copies"] = [copy(reg=None)], found
    assert_kept_apart([loan()], [entry()])


@pytest.mark.parametrize("change", [
    {"results": [copy(), copy(reg="CM2")]},       # 같은 도서관에 복본이 있다
    {"results": [copy(), copy(reg=None)]},        # 등록번호를 모르는 복본이 있다
    {"results": [copy(reg="CM2")]},               # 다른 권이다
    {"results": []},
    {"partial": True},
    {"error": copies.HttpError("x")},
    {"error": asyncio.TimeoutError()},
])
def test_unproven_copy_keeps_the_pickup(catalog, change):
    catalog.update(change)
    assert_kept_apart([loan()], [entry()])


def test_slow_search_does_not_fail_the_account(catalog, monkeypatch):
    async def slow(title, pages):
        await asyncio.sleep(5)

    monkeypatch.setattr(copies, "search_books", slow)
    monkeypatch.setattr(copies, "LOOKUP_TIMEOUT_SECONDS", 0.05)
    assert_kept_apart([loan()], [entry()])


@pytest.mark.parametrize("loans, entries", [
    ([loan(booksole=False)], [entry()]),                  # 책솔이 대출이 아니다
    ([loan()], [entry(), entry(receiver="스마트")]),       # 입수 건이 둘이다
    ([loan()], [entry(status="발송")]),                   # 아직 이동 중이다
    ([loan()], [entry(provider="위례")]),                 # 제공 도서관이 다르다
    ([loan(), loan(reg="CM2")], [entry()]),               # 같은 제목을 두 권 빌렸다
])
def test_ambiguous_rows_are_not_even_looked_up(catalog, loans, entries):
    assert_kept_apart(loans, entries)
    assert catalog["searched"] == []


def test_unrelated_pickup_is_untouched(catalog):
    books, _, _ = merge([loan()], [entry(), entry(title="도착한 책")])
    pickup = [b for b in books if b["due_date"] == "입수"]
    assert [b["title"] for b in pickup] == ["도착한 책"]


def test_collection_table_parsing():
    html = COLLECTION.format(collection_row() + collection_row("MH", "WM1"))
    assert copies.parse_collection_copies(html) == [("MB", "CM1"), ("MH", "WM1")]
    assert copies.parse_collection_copies(COLLECTION.format("<tr><td>모양이 다름</td></tr>")) == []
    assert copies.parse_collection_copies("<html></html>") == []


def test_outputs_count_once_and_return_to_the_pickup_library(catalog):
    books, _, _ = merge([loan()], [entry(receiver="스마트"), entry(title="도착한 책")])
    info = {"name": "홍길동", "reservations": [], "books": [
        {"title": b["title"], "due_date": b["due_date"], "is_interlibrary": b["is_booksole"],
         "library": b.get("receiving_library") or b["library"], "providing_library": b.get("providing_library")}
        for b in books]}
    report = build_report([{"label": "홍길동"}], [info], now=datetime(2026, 12, 20))
    account = report["accounts"][0]
    assert (account["book_count"], account["interlibrary_count"], account["ready_for_pickup_count"]) == (2, 2, 1)

    text = format_plan_text(build_plan(report))
    assert "[스마트도서관 반납]\n- 시험 책 (길동, 12/22까지, 반납처 확인(거마 책))" in text
    assert "[영어도서관 픽업]\n- 도착한 책 (길동, 상호대차)" in text

    loaned = next(b for b in account["books"] if b["status"] == "loaned")
    library_cell, title_cell, _ = _book_cells(loaned, 3)
    assert "스마트" in library_cell and "수령/반납" in library_cell and "소장: 거마" in title_cell


def test_booksole_limit_agrees_with_the_merged_count(catalog):
    loans, entries = [loan()], [entry(), entry(title="도착한 책"), entry(title="오는 책", status="발송")]
    snapshot = actions.Snapshot(loans, entries, [], [], False)
    books, _, _ = merge(loans, entries)
    assert actions.booksole_in_use(snapshot) == sum(b["is_booksole"] for b in books) == 3
