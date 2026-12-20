"""예약·책솔이·반납연기 신청과 취소.

모든 동작은 같은 순서로 움직인다.

1. prepare_*: 로그인해서 목록을 끝까지 읽고 대상 하나와 보낼 요청(Plan)을 정한다. 쓰기 없음.
2. execute: 회원 표시를 다시 확인하고 요청을 한 번만 보낸다. 다시 보내지 않는다.
3. 목록을 다시 읽어 결과를 판정한다. 사이트의 응답 문구는 성공 근거로 쓰지 않는다.

prepare와 execute는 한 로그인 세션 안에서 이어서 실행된다. 그래서 보내기 직전에 본 상태로 보낸다.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlencode, urlparse

import aiohttp
from bs4 import BeautifulSoup

from songpa_core import config
from songpa_core.http_utils import (
    FetchError, HttpError, SessionError, _same_location, check_cookie_rotation, fetch, login, parse_cookie_header,
)
from songpa_core.search import MAX_SEARCH_PAGES, search_books
from songpa_core.splib import (
    ACTIVE_DOORAE_STATUSES, _doorae_key, _loan_key, _reservation_key, _row_count, collect_pages,
    normalize_identity, page_url, parse_doorae_rows, parse_loan_rows,
    parse_reservation_status,
)
from songpa_core.splib_utils import parse_index_content

BOOKSOLE_LIMIT = 3  # 사이트 안내: "신청가능 권수 1인당 3권"
POST_TIMEOUT_SECONDS = 20
VERIFY_ATTEMPTS = 3
VERIFY_DELAY_SECONDS = 2

CONFIRMED = "confirmed"
NOT_APPLIED = "not_applied"
UNVERIFIED = "unverified"


class ActionRefused(Exception):
    """보내기 전 검사에서 멈췄다. 아무것도 보내지 않았다."""


class TargetNotUnique(ActionRefused):
    """대상이 하나로 정해지지 않았다. candidates에 고를 수 있는 항목이 있다."""

    def __init__(self, message: str, candidates: list[dict] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


# --- 비교용 이름 -----------------------------------------------------------------

# splib_utils.LIBRARY_ALIASES로 줄인 이름도 정식 이름과 같게 본다.
_LIBRARY_ALIASES = {"엘스": "어린이", "영어": "어린이영어", "스마트": "스마트(잠실나루역)"}


def library_key(name) -> str:
    """화면마다 다른 도서관 표기를 맞춘다 (소나무언덕2호도서관 / 소나무2호, 송이골 작은도서관 / 송이골작은도서관)."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFC", str(name or "")))
    key = re.sub(r"송파|도서관|작은|언덕|소나무", "", text)
    return _LIBRARY_ALIASES.get(key, key) or text


def title_key(title) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", str(title or ""))).casefold()


def match_library(query: str, names: list[str]) -> list[str]:
    """이름이 정확히 맞는 도서관이 있으면 그것만, 없으면 일부가 맞는 도서관 모두."""
    wanted = library_key(query)
    if wanted == library_key("스마트") and "잠실나루" not in query:
        # 스마트도서관은 여러 곳이다. 사용자가 역을 적지 않았으면 잠실나루역으로 단정하지 않는다.
        return [n for n in names if library_key(n).startswith("스마트")]
    exact = [n for n in names if library_key(n) == wanted]
    return exact or [n for n in names if wanted in library_key(n)]


# --- 로그인 세션 -----------------------------------------------------------------

@dataclass
class Snapshot:
    loans: list[dict]
    doorae: list[dict]
    reservations: list[dict]
    warnings: list[str]
    partial: bool

    @property
    def active_doorae(self) -> list[dict]:
        return [e for e in self.doorae if e["status"] in ACTIVE_DOORAE_STATUSES]


class MemberSession:
    """한 계정의 로그인 세션. 쿠키를 고정하고 회원 표시가 그대로인지 확인한다."""

    def __init__(self, credential: dict):
        self._credential = credential
        self._session = None
        self._pinned = {}
        self.member_name = ""

    async def __aenter__(self):
        cookies = await login(self._credential["userId"], self._credential["password"])
        self._pinned = parse_cookie_header(cookies)
        self._session = aiohttp.ClientSession(headers={"Cookie": cookies}, cookie_jar=aiohttp.DummyCookieJar())
        try:
            self.member_name = await self._read_member_name()
            expected = self._credential.get("expected_name")
            if expected and normalize_identity(expected) != normalize_identity(self.member_name):
                raise SessionError("사이트에 표시된 회원이 설정한 신원과 다릅니다.")
        except BaseException:
            await self._session.close()
            raise
        return self

    async def __aexit__(self, *exc):
        await self._session.close()

    @property
    def identity_confirmed(self) -> bool:
        """사이트의 회원 표시가 계정 설정의 expected_name(없으면 등록한 이름)과 같은지."""
        expected = self._credential.get("expected_name") or self._credential.get("label")
        return bool(normalize_identity(expected)) and (
            normalize_identity(expected) == normalize_identity(self.member_name))

    async def _get(self, url: str) -> str:
        return await fetch(url, self._session, pinned_cookies=self._pinned)

    async def _read_member_name(self) -> str:
        self._index = parse_index_content(await self._get(config.INDEX_URL))
        return self._index[0]

    async def check_member(self) -> None:
        if normalize_identity(await self._read_member_name()) != normalize_identity(self.member_name):
            raise SessionError("사이트의 회원 표시가 바뀌었습니다.")

    async def _collect(self, url, parse, key, kind):
        return await collect_pages(lambda page: self._get(page_url(url, page)), parse, key, kind=kind)

    async def loans(self):
        items, warnings, partial = await self._collect(config.LOAN_URL, parse_loan_rows, _loan_key, "대출")
        if len(items) < self._index[1]:
            warnings.append(f"첫 화면의 대출 {self._index[1]}권보다 목록이 적습니다 ({len(items)}권)")
            partial = True
        return items, warnings, partial

    async def doorae(self):
        def parse(content):
            entries, _, raw = parse_doorae_rows(content)
            return entries, raw
        return await self._collect(config.INTERLIBRARY_LOAN_URL, parse, _doorae_key, "책솔이")

    async def reservations(self):
        def parse(content):
            return parse_reservation_status(content), _row_count(BeautifulSoup(content, "html.parser"))
        return await self._collect(config.RESERVATION_URL, parse, _reservation_key, "예약")

    async def snapshot(self, *kinds: str) -> Snapshot:
        """필요한 목록만 끝까지 읽는다. 하나라도 불완전하면 partial이다."""
        lists, warnings, partial = {"loans": [], "doorae": [], "reservations": []}, [], False
        for kind in kinds:
            lists[kind], w, p = await getattr(self, kind)()
            warnings += w
            partial |= p
        await self.check_member()
        return Snapshot(warnings=warnings, partial=partial, **lists)

    async def get_popup(self, url: str) -> str:
        """footer 표시가 없는 팝업 화면을 한 번 읽는다."""
        async with self._session.get(
            url, timeout=aiohttp.ClientTimeout(total=POST_TIMEOUT_SECONDS), allow_redirects=False
        ) as response:
            text = await response.text()
            check_cookie_rotation(response, self._pinned)
            if 300 <= response.status < 400 or not _same_location(url, str(response.url)):
                raise SessionError("신청 화면이 다른 곳으로 이동하라고 응답했습니다 (세션 만료 가능).")
            if response.status != 200:
                raise FetchError(f"신청 화면을 읽지 못했습니다 (HTTP {response.status}).")
            return text

    async def post_once(self, request: "Request") -> str:
        """쓰기 요청을 한 번만 보낸다. 리다이렉트를 따라가지 않고 재시도하지 않는다. 사이트 문구를 돌려준다."""
        site = urlparse(request.url)
        headers = {"Origin": f"{site.scheme}://{site.netloc}", "Referer": request.referer}
        if request.ajax:
            headers.update({"X-Requested-With": "XMLHttpRequest",
                            "Accept": "application/json, text/javascript, */*; q=0.01"})
        async with self._session.post(
            request.url, data=request.data, headers=headers, allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=POST_TIMEOUT_SECONDS),
        ) as response:
            text = await response.text()
            check_cookie_rotation(response, self._pinned)
            if response.status != 200:
                raise FetchError(f"HTTP {response.status}")
            return response_message(text, request.ajax)


ALERT_PATTERN = re.compile(r"""\balert\(\s*(["'])(.*?)(?<!\\)\1\s*\)""", re.S)
SCRIPT_COMMENT = re.compile(r"/\*.*?\*/|<!--.*?-->|^\s*//[^\n]*", re.S | re.M)


def alert_messages(html: str) -> list[str]:
    messages = []
    for _, text in ALERT_PATTERN.findall(SCRIPT_COMMENT.sub("", html)):
        messages.append(re.sub(r"\s+", " ", re.sub(r"\\[nrt]", " ", text)).strip())
    return messages


def response_message(text: str, ajax: bool) -> str:
    """사이트가 보여 주려던 문구. 성공 판정에는 쓰지 않는다. 회원번호·전화번호일 수 있는 긴 숫자는 가린다."""
    message = ""
    if ajax:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            message = str(data.get("msg") or "")
    else:
        message = " / ".join(alert_messages(text))
    message = re.sub(r"\d[\d-]{5,}\d", "***", re.sub(r"\s+", " ", message))
    return message.strip()[:200]


# --- 계획 ------------------------------------------------------------------------

@dataclass
class Request:
    url: str
    data: dict
    referer: str
    ajax: bool = True


@dataclass
class Plan:
    action: str
    target: dict                 # 화면·JSON에 보여 줄 대상
    request: Request
    kinds: tuple                 # 보낸 뒤 다시 읽을 목록
    applied: object              # (Snapshot) -> bool. 다시 읽은 목록에 결과가 보이는지
    unchanged: object            # (Snapshot) -> bool. 보내기 전과 그대로인지
    warnings: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    status: str
    detail: str
    site_message: str = ""


def _require_complete(snapshot: Snapshot) -> None:
    if snapshot.partial:
        raise ActionRefused("계정의 목록을 끝까지 읽지 못해 중복·한도를 확인할 수 없습니다: "
                            + "; ".join(snapshot.warnings))


def _pick_one(items: list[dict], what: str, describe) -> dict:
    if not items:
        raise ActionRefused(f"조건에 맞는 항목이 없습니다 ({what}).")
    if len(items) > 1:
        raise TargetNotUnique(f"조건에 맞는 항목이 {len(items)}건입니다 ({what}). 하나만 지정해 주세요.",
                              [describe(i) for i in items])
    return items[0]


async def _find_copy(title, action, label, copy_id, library) -> dict:
    """제목 검색 결과에서 신청할 책 한 권을 고른다."""
    found = await search_books(title, MAX_SEARCH_PAGES)
    rows = found["results"]
    if copy_id:
        rows = [r for r in rows if r["copy_id"] == copy_id]
        if not rows:
            raise ActionRefused(f"'{title}' 검색 결과에 식별자 {copy_id}인 신청 가능한 책이 없습니다. "
                                "상태가 바뀌었을 수 있으니 다시 검색해 주세요.")
        if action not in rows[0]["actions"]:
            raise ActionRefused(f"이 책은 지금 {label} 신청을 할 수 없습니다 (상태: {rows[0]['status']}).")
    else:
        if found["partial"]:
            raise ActionRefused("검색 결과를 끝까지 읽지 못했습니다. 제목을 더 자세히 적거나 --copy로 지정해 주세요.")
        rows = [r for r in rows if action in r["actions"]]
        exact = [r for r in rows if title_key(r["title"]) == title_key(title)]
        rows = exact or rows
    if library:
        names = match_library(library, sorted({r["library"] for r in rows}))
        rows = [r for r in rows if r["library"] in names]
    return _pick_one(rows, f"{label} 가능한 책", copy_summary)


def copy_summary(row: dict) -> dict:
    return {k: row[k] for k in ("title", "author", "year", "library", "room", "status", "reservation_count",
                                "reservation_limit", "due_date", "copy_id")}


def _same_title_warnings(title, snapshot: Snapshot) -> list[str]:
    key = title_key(title)
    warnings = []
    if any(title_key(r["title"]) == key for r in snapshot.loans):
        warnings.append("같은 제목의 책을 이미 대출 중입니다")
    for e in snapshot.active_doorae:
        if title_key(e["title"]) == key:
            warnings.append(f"같은 제목의 책솔이가 진행 중입니다 ({e['providing_library']} → {e['receiving_library']}, {e['status']})")
    for r in snapshot.reservations:
        if title_key(r["title"]) == key:
            warnings.append(f"같은 제목의 예약이 있습니다 ({r['library']})")
    return warnings


async def prepare_reserve(session: MemberSession, title, copy_id=None, library=None) -> Plan:
    book = await _find_copy(title, "reserve", "예약", copy_id, library)
    before = await session.snapshot("loans", "doorae", "reservations")
    _require_complete(before)
    count, limit = book["reservation_count"], book["reservation_limit"]
    if count is not None and limit is not None and count >= limit:
        raise ActionRefused(f"이 책의 예약이 가득 찼습니다 ({count}명/{limit}명).")

    def matching(snapshot):
        return [r for r in snapshot.reservations if title_key(r["title"]) == title_key(book["title"])
                and library_key(r["library"]) == library_key(book["library"])]

    if matching(before):
        raise ActionRefused("같은 도서관의 같은 책을 이미 예약했습니다.")
    if any((r["manage_code"], r["reg_no"]) == (book["manage_code"], book["reg_no"]) for r in before.loans):
        raise ActionRefused("이 책을 이 계정으로 이미 대출 중입니다.")
    known = {r["reservation_id"] for r in before.reservations}

    def new_ids(snapshot):
        return {r["reservation_id"] for r in snapshot.reservations} - known

    return Plan(
        action="reserve", target=copy_summary(book),
        request=Request(config.RESERVE_URL, {
            "regCode": book["reg_code"], "regNo": book["reg_no"], "manageCode": book["manage_code"],
            "publishFormCode": book["publish_form_code"]}, referer=config.SEARCH_URL),
        kinds=("reservations",),
        applied=lambda s: any(r["reservation_id"] and r["reservation_id"] not in known for r in matching(s)),
        unchanged=lambda s: not new_ids(s),
        warnings=_same_title_warnings(book["title"], before))


def parse_booksole_form(html: str) -> dict:
    """책솔이 신청 팝업. {fields, options: [{code, name}], title, provider}."""
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", id="registForm")
    if form is None:
        messages = alert_messages(html)
        if any("로그인" in m for m in messages):
            raise SessionError("책솔이 신청 화면이 로그인을 요구합니다 (세션 만료 가능).")
        raise ActionRefused("사이트가 책솔이 신청 화면을 열어 주지 않았습니다"
                            + (f": {' / '.join(messages)}" if messages else "."))
    fields = {}
    for element in form.find_all(["input", "select", "textarea"]):
        name = element.get("name")
        if element.name == "select" and name == "requestLibCode":
            continue
        # 아는 모양(숨은 값 + 수령 도서관 선택)이 아니면 빠뜨린 값이 있을 수 있어 보내지 않는다.
        if element.name != "input" or (element.get("type") or "").lower() != "hidden" or not name or name in fields:
            raise ActionRefused("책솔이 신청 화면의 구조가 바뀌어 신청할 수 없습니다.")
        fields[name] = element.get("value", "")
    select = form.find("select", {"name": "requestLibCode"})
    options = [{"code": o["value"].strip(), "name": re.sub(r"\s+", " ", o.get_text()).strip()}
               for o in (select.find_all("option") if select else []) if (o.get("value") or "").strip()]
    cells = {}
    for row in form.find_all("tr"):
        head, cell = row.find("th"), row.find("td")
        if head and cell:
            cells[head.get_text(strip=True)] = cell
    title = ""
    if "신청도서" in cells:
        for li in cells["신청도서"].find_all("li"):
            label, _, value = li.get_text(strip=True).partition(":")
            if label.strip() == "서명":
                title = re.sub(r"\s+", " ", value).strip()
    provider = cells["보내는 도서관"].get_text(strip=True) if "보내는 도서관" in cells else ""
    if not (fields.get("manageCode") and fields.get("regNo") and fields.get("giveLibCode")
            and options and title and provider):
        raise ActionRefused("책솔이 신청 화면을 읽지 못해 신청할 수 없습니다.")
    return {"fields": fields, "options": options, "title": title, "provider": provider}


def _doorae_signature(entry) -> tuple:
    return (title_key(entry["title"]), library_key(entry["providing_library"]), library_key(entry["receiving_library"]))


def booksole_in_use(snapshot: Snapshot) -> int:
    """이용 중인 책솔이 권수: 진행 중인 신청 + 책솔이로 받은 대출.

    대출한 뒤에도 책솔이 목록에는 반납 전까지 '입수'로 남는다(2026-12 확인). 제목과 제공 도서관이
    같은 대출과 신청은 같은 책으로 보고 한 번만 센다.
    """
    applied = Counter((title_key(e["title"]), library_key(e["providing_library"])) for e in snapshot.active_doorae)
    loaned = Counter((title_key(r["title"]), library_key(r["library"])) for r in snapshot.loans if r["is_booksole"])
    return sum((applied | loaned).values())


async def prepare_booksole(session: MemberSession, title, pickup=None, copy_id=None, library=None) -> Plan:
    book = await _find_copy(title, "booksole", "책솔이", copy_id, library)
    before = await session.snapshot("loans", "doorae", "reservations")
    _require_complete(before)

    used = booksole_in_use(before)
    if used >= BOOKSOLE_LIMIT:
        raise ActionRefused(f"책솔이를 이미 {used}권 이용 중입니다 (1인당 {BOOKSOLE_LIMIT}권).")
    if any(title_key(e["title"]) == title_key(book["title"])
           and library_key(e["providing_library"]) == library_key(book["library"]) for e in before.active_doorae):
        raise ActionRefused("같은 도서관의 같은 책을 이미 책솔이로 신청했습니다.")

    query = urlencode({"manageCode": book["manage_code"], "regNo": book["reg_no"]})
    form_url = f"{config.BOOKSOLE_FORM_URL}?{query}"
    form = parse_booksole_form(await session.get_popup(form_url))
    fields = form["fields"]
    if ((fields["manageCode"], fields["regNo"]) != (book["manage_code"], book["reg_no"])
            or title_key(form["title"]) != title_key(book["title"])
            or library_key(form["provider"]) != library_key(book["library"])):
        raise ActionRefused("신청 화면의 책이 검색한 책과 다릅니다. 신청하지 않습니다.")

    options = form["options"]
    if not pickup:
        raise TargetNotUnique("받을 도서관을 --to로 지정해 주세요.", options)
    chosen = [o for o in options if o["code"] == pickup.strip()]
    if not chosen:
        names = match_library(pickup, [o["name"] for o in options])
        chosen = [o for o in options if o["name"] in names]
    if not chosen:
        raise TargetNotUnique(f"'{pickup}'은(는) 이 책을 받을 수 있는 도서관이 아닙니다.", options)
    if len(chosen) > 1:
        raise TargetNotUnique(f"'{pickup}'에 맞는 받을 도서관이 여러 곳입니다.", chosen)
    receiver = chosen[0]

    known = {e["transaction_no"] for e in before.doorae if e["transaction_no"]}
    signature = (title_key(book["title"]), library_key(book["library"]), library_key(receiver["name"]))
    active_before = len(before.active_doorae)
    return Plan(
        action="booksole", target={**copy_summary(book), "pickup_library": receiver["name"],
                                   "pickup_code": receiver["code"], "booksole_used": used,
                                   "booksole_limit": BOOKSOLE_LIMIT},
        request=Request(config.BOOKSOLE_APPLY_URL, {**fields, "requestLibCode": receiver["code"]},
                        referer=form_url, ajax=False),
        kinds=("doorae",),
        applied=lambda s: any(e["transaction_no"] and e["transaction_no"] not in known
                              and _doorae_signature(e) == signature for e in s.active_doorae),
        unchanged=lambda s: len(s.active_doorae) == active_before
        and not {e["transaction_no"] for e in s.doorae if e["transaction_no"]} - known,
        warnings=_same_title_warnings(book["title"], before))


def _filter_owned(items, title, library, library_field):
    if title:
        items = [i for i in items if title_key(title) in title_key(i["title"])]
        items = [i for i in items if title_key(title) == title_key(i["title"])] or items
    if library:
        names = match_library(library, sorted({i[library_field] or "" for i in items}))
        items = [i for i in items if (i[library_field] or "") in names]
    return items


def reservation_summary(r: dict) -> dict:
    return {"id": r["reservation_id"], "title": r["title"], "library": r["library"], "room": r["room"],
            "reserved_date": r["reserved_date"], "rank": r["rank"] or None, "pickup_deadline": r["expiry_date"] or None}


async def prepare_reserve_cancel(session: MemberSession, title=None, target_id=None, library=None) -> Plan:
    before = await session.snapshot("reservations")
    _require_complete(before)
    items = [r for r in before.reservations if r["reservation_id"]]
    if target_id:
        items = [r for r in items if r["reservation_id"] == target_id]
    chosen = _pick_one(_filter_owned(items, title, library, "library"), "취소할 수 있는 예약", reservation_summary)
    chosen_id = chosen["reservation_id"]
    others = {r["reservation_id"] for r in before.reservations} - {chosen_id}

    def ids(snapshot):
        return {r["reservation_id"] for r in snapshot.reservations}

    return Plan(
        action="reserve-cancel", target=reservation_summary(chosen),
        request=Request(config.RESERVE_CANCEL_URL, {"recKey": chosen_id}, referer=config.RESERVATION_URL),
        kinds=("reservations",),
        # 다른 예약은 그대로 있고 이 예약만 사라져야 취소로 본다. 빈 화면을 취소로 오인하지 않기 위해서다.
        applied=lambda s: ids(s) == others,
        unchanged=lambda s: chosen_id in ids(s),
        warnings=["예약한 책이 도착해 수령을 기다리고 있습니다"] if chosen["expiry_date"] else [])


def doorae_summary(e: dict) -> dict:
    return {"id": e["transaction_no"], "title": e["title"], "library": e["providing_library"],
            "pickup_library": e["receiving_library"], "status": e["status"], "applied_date": e["applied_date"]}


async def prepare_booksole_cancel(session: MemberSession, title=None, target_id=None, library=None) -> Plan:
    before = await session.snapshot("doorae")
    _require_complete(before)
    items = [e for e in before.active_doorae if e["transaction_no"]]
    if target_id:
        items = [e for e in items if e["transaction_no"] == target_id]
    chosen = _pick_one(_filter_owned(items, title, library, "providing_library"),
                       "취소할 수 있는 책솔이 신청", doorae_summary)

    def signature(entry):
        return (*_doorae_signature(entry), entry["applied_date"])

    def active(snapshot):
        return Counter(signature(e) for e in snapshot.active_doorae)

    expected = active(before) - Counter([signature(chosen)])

    def cancel_ids(snapshot):
        return {e["transaction_no"] for e in snapshot.doorae}

    return Plan(
        action="booksole-cancel", target=doorae_summary(chosen),
        request=Request(config.BOOKSOLE_CANCEL_URL, {"transactionNo": chosen["transaction_no"]},
                        referer=config.INTERLIBRARY_LOAN_URL),
        kinds=("doorae",),
        # 발송되면 취소 버튼만 없어지고 건은 남는다. 그래서 버튼이 아니라 진행 중인 건이 줄었는지 본다.
        # 취소한 건은 지난 기록으로 남으므로 전체 행이 사라진 화면은 취소로 보지 않는다.
        applied=lambda s: (chosen["transaction_no"] not in cancel_ids(s) and active(s) == expected
                           and len(s.doorae) >= len(before.doorae) - 1 and bool(s.doorae or len(before.doorae) == 1)),
        unchanged=lambda s: chosen["transaction_no"] in cancel_ids(s))


def parse_due(text) -> date | None:
    try:
        return datetime.strptime(str(text or "").strip()[:10], "%Y.%m.%d").date()
    except ValueError:
        return None


def loan_summary(r: dict) -> dict:
    # 반납일을 식별자에 넣는다. 이미 연장된 책에 예전 명령을 다시 실행해도 맞는 대상이 없어 보내지 않는다.
    return {"id": f"{r['rec_key']}@{r['due_date'][:10]}", "title": r["title"], "library": r["library"],
            "loan_date": r["loan_date"], "due_date": r["due_date"]}


async def prepare_renew(session: MemberSession, title=None, target_id=None, library=None) -> Plan:
    before = await session.snapshot("loans")
    _require_complete(before)
    today = date.today()
    items = [r for r in before.loans if r["renewal_form_code"] and not r["is_booksole"]
             and (parse_due(r["due_date"]) or date.min) >= today]
    if target_id:
        items = [r for r in items if loan_summary(r)["id"] == target_id]
    chosen = _pick_one(_filter_owned(items, title, library, "library"), "연장할 수 있는 대출", loan_summary)
    old_due = parse_due(chosen["due_date"])

    def due_dates(snapshot):
        return [parse_due(r["due_date"]) for r in snapshot.loans if r["rec_key"] == chosen["rec_key"]]

    return Plan(
        action="renew", target=loan_summary(chosen),
        request=Request(config.RENEW_URL, {
            "recKey": chosen["rec_key"], "regNo": chosen["reg_no"], "manageCode": chosen["manage_code"],
            "publishFormCode": chosen["renewal_form_code"]}, referer=config.LOAN_URL),
        kinds=("loans",),
        applied=lambda s: len(due_dates(s)) == 1 and due_dates(s)[0] is not None and due_dates(s)[0] > old_due,
        unchanged=lambda s: due_dates(s) == [old_due])


# --- 실행 ------------------------------------------------------------------------

# 사이트가 됐다고 말했는데 목록에 안 보이면 "안 됐다"고 단정하지 않는다.
_POSITIVE_WORDS = re.compile(r"되었습니다|됐습니다|하였습니다|완료|성공")
_NEGATIVE_WORDS = re.compile(r"없습니다|않습니다|못|불가|초과|실패|이미|오류|제한")


def _site_refused(message: str) -> bool:
    return bool(message) and (bool(_NEGATIVE_WORDS.search(message)) or not _POSITIVE_WORDS.search(message))


async def execute(session: MemberSession, plan: Plan, on_send=lambda: None) -> Outcome:
    """계획을 한 번 보내고 다시 읽어 판정한다. 보낸 뒤에는 예외 대신 UNVERIFIED를 돌려준다.

    on_send는 요청을 보내기 직전에 불린다. 중단(Ctrl-C)됐을 때 호출한 쪽이 "보냈을 수 있음"을 알기 위한 것이다.
    """
    if not session.identity_confirmed:
        raise ActionRefused("사이트의 회원 표시가 등록한 계정 이름과 달라 본인 계정인지 확인할 수 없습니다. "
                            "accounts.json의 계정에 expected_name(사이트에 보이는 이름)을 적어 주세요.")
    await session.check_member()
    on_send()
    message, problem = "", ""
    try:
        message = await session.post_once(plan.request)
    except (aiohttp.ClientError, asyncio.TimeoutError, HttpError, UnicodeError) as exc:
        problem = f"응답을 확인하지 못했습니다 ({type(exc).__name__})"

    after = None
    for attempt in range(VERIFY_ATTEMPTS):
        if attempt:
            await asyncio.sleep(VERIFY_DELAY_SECONDS)
        try:
            after = await session.snapshot(*plan.kinds)
        except (aiohttp.ClientError, asyncio.TimeoutError, HttpError, ValueError) as exc:
            return Outcome(UNVERIFIED, f"보낸 뒤 목록을 다시 읽지 못했습니다 ({type(exc).__name__})", message)
        if after.partial:
            return Outcome(UNVERIFIED, "보낸 뒤 목록을 끝까지 읽지 못했습니다", message)
        if plan.applied(after):
            return Outcome(CONFIRMED, "다시 조회한 목록에서 확인했습니다", message)
        if not plan.unchanged(after):
            break
    if not problem and plan.unchanged(after) and _site_refused(message):
        return Outcome(NOT_APPLIED, "다시 조회해도 목록이 그대로입니다", message)
    return Outcome(UNVERIFIED, problem or "다시 조회한 목록에서 결과를 확인하지 못했습니다", message)
