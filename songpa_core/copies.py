"""책솔이 현황의 '입수' 건이 이미 대출한 그 책인지 등록번호로 확인한다.

책솔이로 받은 책은 대출한 뒤에도 반납 전까지 책솔이 현황에 '입수'로 남는데, 그 행에는 등록번호가
없다(2026-12-20 확인). 대신 공개 검색은 소장본마다 등록번호를 알려 준다. 제공 도서관에 그 제목의
소장본이 한 권뿐이고 그 등록번호가 지금 대출 중인 책과 같으면, '입수' 건은 바로 그 책이다.

복본이 있거나, 검색을 끝까지 읽지 못했거나, 등록번호가 다르면 아무것도 채우지 않는다. 그 건은
지금까지처럼 따로 보이고 possible_duplicate 표시가 붙는다.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlencode

import aiohttp
from bs4 import BeautifulSoup

from songpa_core import config
from songpa_core.config import DOORAE_STATUS
from songpa_core.http_utils import HttpError, _same_location
from songpa_core.search import search_books
from songpa_core.splib_utils import library_key, title_key

LOOKUP_TIMEOUT_SECONDS = 8  # 확인 전체에 쓰는 시간. 넘으면 확인하지 못한 건은 그대로 둔다.
LOOKUP_SEARCH_PAGES = 2


def _pairs(loan_rows, doorae_entries):
    """(대출 행, 입수 건) 중 제목·제공 도서관이 양쪽에서 하나씩만 맞는 것."""
    def key(title, library):
        return title_key(title), library_key(library)

    for loan in loan_rows:
        if not (loan["is_booksole"] and loan["reg_no"] and loan["manage_code"]):
            continue
        wanted = key(loan["title"], loan["library"])
        entries = [e for e in doorae_entries if key(e["title"], e["providing_library"]) == wanted]
        loans = [r for r in loan_rows if key(r["title"], r["library"]) == wanted]
        if (len(entries) == len(loans) == 1 and not entries[0]["reg_no"]
                and entries[0]["status"] == DOORAE_STATUS.OBTAINED.value):
            yield loan, entries[0]


def parse_collection_copies(content) -> list[tuple[str, str]]:
    """소장정보 표의 [(manage_code, 등록번호)]. 표 모양이 다르면 빈 목록."""
    soup = BeautifulSoup(content or "", "html.parser")
    heads = [th.get_text(strip=True) for th in soup.select("thead th")]
    if "등록번호" not in heads:
        return []
    column = heads.index("등록번호")
    copies = []
    for row in soup.select("tbody tr"):
        cells = row.find_all("td")
        if len(cells) != len(heads) or not row.get("class"):
            return []
        copies.append((row["class"][0], "".join(cells[column].get_text().split())))
    return copies


async def _collection_copies(args: dict) -> list[tuple[str, str]]:
    url = f"{config.COLLECTION_URL}?{urlencode(args)}"
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200 or not _same_location(url, str(response.url)):
                return []
            return parse_collection_copies(await response.text())


async def _is_only_copy(loan) -> bool:
    """제공 도서관에 이 제목의 소장본이 대출 중인 그 책 하나뿐인지."""
    found = await search_books(loan["title"], LOOKUP_SEARCH_PAGES)
    if found["partial"]:
        return False
    rows = [r for r in found["results"] if title_key(r["title"]) == title_key(loan["title"])
            and library_key(r["library"]) == library_key(loan["library"])]
    if len(rows) != 1:
        return False
    copy = (loan["manage_code"], loan["reg_no"])
    if rows[0]["reg_no"]:
        return (rows[0]["manage_code"], rows[0]["reg_no"]) == copy
    # 예약이 가득 차는 등 신청 버튼이 없는 행에는 등록번호가 없다. 그 책의 소장정보에서 읽는다.
    if not rows[0]["collection_args"]:
        return False
    copies = await _collection_copies(rows[0]["collection_args"])
    return [c for c in copies if c[0] == loan["manage_code"]] == [copy]


async def attach_loaned_copy_ids(loan_rows, doorae_entries) -> None:
    """같은 책으로 증명된 입수 건에 대출 행의 등록번호를 채운다. 실패해도 조회를 막지 않는다."""
    async def check(loan, entry):
        try:
            if await _is_only_copy(loan):
                entry["reg_no"] = loan["reg_no"]
        except (aiohttp.ClientError, asyncio.TimeoutError, HttpError, ValueError):
            pass

    checks = [check(loan, entry) for loan, entry in _pairs(loan_rows, doorae_entries)]
    if not checks:
        return
    try:
        await asyncio.wait_for(asyncio.gather(*checks), LOOKUP_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        pass
