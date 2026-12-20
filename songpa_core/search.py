"""도서 검색 (로그인 없이 되는 공개 검색 화면)."""

from __future__ import annotations

import re
from urllib.parse import urlencode

import aiohttp
from bs4 import BeautifulSoup

from songpa_core import config
from songpa_core.http_utils import FetchError, fetch
from songpa_core.splib import collect_pages

ROWS_PER_PAGE = 50
DEFAULT_SEARCH_PAGES = 4
MAX_SEARCH_PAGES = 20

RESERVE_FN = re.compile(r"fnLoanReservationApplyProc\(([^)]*)\)")
BOOKSOLE_FN = re.compile(r"fnDooraeApplyPop\(([^)]*)\)")
DETAIL_FN = re.compile(r"fnSearchResultDetail\(\s*(\d+)\s*,\s*(\d+)")
COLLECTION_FN = re.compile(
    r"fnCollectionBookList\(\s*\d+\s*,\s*'(\d+)'\s*,\s*'(\w+)'\s*,\s*'(\w*)'\s*,\s*'([^']*)'\s*\)")
QUEUE_PATTERN = re.compile(r"예약\s*:\s*(\d+)\s*명\s*/\s*(\d+)\s*명")
DUE_PATTERN = re.compile(r"반납예정일\s*:\s*(\d{4}\.\d{2}\.\d{2})")
TOTAL_PATTERN = re.compile(r"fnSearchMenuCategory\('ALL'\)[^>]*>\s*전체\s*\(([\d,]+)\)")


def _squash(text) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _text(node) -> str:
    return _squash(node.get_text()) if node else ""


def _call_args(pattern, html: str, count: int) -> tuple | None:
    """버튼이 부르는 함수의 인자. 같은 행에서 서로 다른 호출이 나오면 대상을 알 수 없으므로 None."""
    calls = {tuple(a.strip().strip("'\"") for a in m.split(",")) for m in pattern.findall(html)}
    if len(calls) != 1:
        return None
    args = calls.pop()
    return args if len(args) == count and all(re.fullmatch(r"\w+", a) for a in args) else None


def parse_search_rows(content):
    """(검색 결과 행, 원래 행 수)."""
    soup = BeautifulSoup(content, "html.parser")
    items = [li for li in soup.select("ul.listWrap > li") if not li.select_one(".noResult")]
    rows = []
    for item in items:
        title = _text(item.select_one(".book_name .title"))
        places = [_text(s) for s in item.select(".info03 span")]
        status = re.sub(r"\s+", "", _text(item.select_one("span.status strong")))
        if not title or not places or not status:
            continue
        html = " ".join(a.get("onclick") or "" for a in item.find_all("a"))
        reserve = _call_args(RESERVE_FN, html, 4)
        booksole = _call_args(BOOKSOLE_FN, html, 2)
        detail = DETAIL_FN.search(html)
        collection = COLLECTION_FN.search(html)
        info = _text(item.select_one(".info04"))
        queue, due = QUEUE_PATTERN.search(info), DUE_PATTERN.search(info)
        publication = [_text(s) for s in item.select(".info02 span")]
        ids = set()
        if reserve:
            ids.add((reserve[2], reserve[1]))
        if booksole:
            ids.add((booksole[0], booksole[1]))
        if len(ids) > 1:
            continue  # 두 버튼이 서로 다른 책을 가리킨다. 읽지 못한 행으로 센다.
        manage_code, reg_no = ids.pop() if ids else (None, None)
        rows.append({
            "title": title,
            "author": _text(item.select_one(".info01")),
            "publisher": publication[0] if publication else "",
            "year": publication[1] if len(publication) > 1 else "",
            "call_number": publication[2] if len(publication) > 2 else "",
            "library": places[0],
            "room": places[1] if len(places) > 1 else "",
            "status": status,
            "reservation_count": int(queue.group(1)) if queue else None,
            "reservation_limit": int(queue.group(2)) if queue else None,
            "due_date": due.group(1) if due else None,
            "actions": [name for name, args in (("reserve", reserve), ("booksole", booksole)) if args],
            # 사이트는 신청 버튼이 있는 행에만 등록번호를 싣는다. 버튼이 없으면 None이다.
            "copy_id": f"{manage_code}:{reg_no}" if reg_no else None,
            "manage_code": manage_code,
            "reg_no": reg_no,
            "reg_code": reserve[0] if reserve else None,
            "publish_form_code": reserve[3] if reserve else None,
            "book_key": detail.group(2) if detail else None,
            # 소장정보(모든 소장본의 등록번호) 화면을 여는 인자
            "collection_args": dict(zip(("recKey", "publishFormCode", "libCode", "isbn"), collection.groups()))
            if collection else None,
        })
    return rows, len(items)


def parse_total(content) -> int | None:
    match = TOTAL_PATTERN.search(content)
    return int(match.group(1).replace(",", "")) if match else None


def search_url(title: str, page: int = 1) -> str:
    query = {
        "searchType": "SIMPLE", "searchCategory": "BOOK", "searchLibrary": "ALL", "searchKey": "TITLE",
        "searchKeyword": title, "searchRecordCount": ROWS_PER_PAGE, "currentPageNo": page,
    }
    return f"{config.SEARCH_URL}?{urlencode(query)}"


async def search_books(title: str, max_pages: int = DEFAULT_SEARCH_PAGES) -> dict:
    """제목으로 전체 도서관을 검색한다. {total, results, warnings, partial}."""
    total = None

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        async def get_page(page):
            nonlocal total
            content = await fetch(search_url(title, page), session, max_retries=3, timeout=20)
            if "listWrap" not in content and "noResult" not in content:
                raise FetchError("검색 결과 화면을 읽지 못했습니다 (사이트 구조가 바뀌었을 수 있음).")
            if page == 1:
                total = parse_total(content)
            return content

        results, warnings, partial = await collect_pages(
            get_page, parse_search_rows,
            lambda r: (False, (r["book_key"], r["copy_id"], r["library"], r["room"], r["call_number"])),
            kind="검색", max_pages=max_pages)
    return {"total": total, "results": results, "warnings": warnings, "partial": partial}
