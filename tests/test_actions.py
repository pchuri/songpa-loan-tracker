"""검색·예약·책솔이·연장 흐름. 실제 HTTP로 가짜 도서관 서버에 붙는다. 자료는 모두 지어낸 것이다."""

import asyncio
import json
import threading
from datetime import date, timedelta

import pytest
from aiohttp import web

from songpa_cli import actions as cli
from songpa_cli.accounts import AccountStore
from songpa_core import actions, config, http_utils, splib
from songpa_core.search import parse_search_rows
from songpa_core.splib_utils import abbreviate_library_name

FOOTER = "<!-- footer -->"
DUE = (date.today() + timedelta(days=3)).strftime("%Y.%m.%d")
LATER = (date.today() + timedelta(days=10)).strftime("%Y.%m.%d")
OVERDUE = (date.today() - timedelta(days=1)).strftime("%Y.%m.%d")


def search_row(title, library, button="", status="대출불가<span>(대출중)</span>", queue="예약 : 1명/5명"):
    return f"""<li><div class="book_name"><a onclick="fnSearchResultDetail(1,2,'BO'); return false;">
      <b class="book_kind">도서</b><span class="title">{title}</span></a></div>
      <div class="book_info info01">가나다 지음</div>
      <div class="book_info info02"><span>출판사</span><span> 2020 </span><span>813-가</span></div>
      <div class="book_info info03"><span>{library}</span><span>자료실</span></div>
      <div class="book_info info04"><span>{queue}</span><span>반납예정일 : 2026.12.24</span></div>
      <span class="status"><strong class="x">{status}</strong></span>{button}</li>"""


def reserve_button(reg_no="AA0000000001", manage="MH"):
    return f"""<a href="#btn" onclick="fnLoanReservationApplyProc('AA','{reg_no}','{manage}','BO'); return false;">도서예약신청</a>"""


def booksole_button(reg_no="BB0000000001", manage="MH"):
    return f"""<a href="#pop" onclick="fnDooraeApplyPop('{manage}','{reg_no}'); return false;">책솔이 신청</a>"""


class FakeLibrary:
    """상태를 가진 가짜 도서관. 쓰기 요청을 posts에 남긴다."""

    def __init__(self):
        self.member = "홍길동"
        self.posts = []
        self.search = [
            search_row("시험 책", "송파위례도서관", reserve_button()),
            search_row("시험 책", "거마도서관", booksole_button(), "대출가능<span>(비치중)</span>", ""),
            search_row("시험 책 둘", "거마도서관", "", "대출불가<span>(재정리자료)</span>", ""),
        ]
        self.reservations = [("11", "다른 책", "소나무2호")]
        self.doorae = [("", "예전 책", "거마도서관", "송파위례도서관", "완료")]
        self.loans = [("501", "빌린 책", "거마도서관", DUE, True, "대출중")]
        self.apply = True            # 쓰기를 실제로 반영할지
        self.reply = None            # 응답 문구를 바꾸고 싶을 때
        self.post_status = 200
        self.hang = False
        self.after_post = lambda: None
        self.form_title = "시험 책"
        self.form_extra = ""
        self.broken_lists = False

    # --- 화면 ---

    def page(self, body):
        return web.Response(text=f"<html><body>{body}{FOOTER}</body></html>", content_type="text/html")

    async def login(self, request):
        await request.post()
        response = self.page("ok")
        response.set_cookie("JSESSIONID", "fake-session")
        return response

    async def index(self, request):
        return self.page(f"""<div class="barcodeInfo">{self.member}<span>x</span></div>
          <a href="{splib.LOAN_PATH}"><span>{len(self.loans)}</span></a>
          <a href="{splib.INTERLIBRARY_PATH}"><span>0</span></a>""")

    def rows(self, rows):
        if self.broken_lists and self.posts:
            rows = [*rows, '<div class="myArticle-list"><div class="infoBox"></div></div>']
        return self.page("".join(rows))

    async def loan_list(self, request):
        return self.rows([f"""<div class="myArticle-list">
          <input name="check" type="checkbox" {"" if ok else "disabled"} value="{rec}^R{rec}^MB^MO^{title}">
          <div class="infoBox"><div class="title">{title}</div>
          <div class="info"><span><strong>{library}</strong></span><span>자료실</span></div>
          <div class="info"><span>대출일 : 2026.12.01</span><span>반납예정일 : {due}</span></div></div>
          <div class="statusBox"><span>{status}</span>{
            f'''<a onclick="fnReturnDelayProc({rec}, 'R{rec}','MB','MO'); return false;">반납연기</a>''' if ok else ""
          }</div></div>""" for rec, title, library, due, ok, status in self.loans])

    async def doorae_list(self, request):
        return self.rows([f"""<div class="myArticle-list"><div class="infoBox"><div class="title">{title}</div>
          <div class="info"><span><span class="tit">제공도서관 :</span>{give}</span>
          <span><span class="tit">수령도서관 :</span>{take}</span></div>
          <div class="info"><span><span class="tit">신청일  :</span> 2026.12.20</span></div></div>
          <div class="statusBox"><span class="singF"> {status} </span>{
            f'''<a onclick="javascript:fnDooraeCancelProc('{no}'); return false;">신청취소</a>''' if no else ""
          }</div></div>""" for no, title, give, take, status in self.doorae])

    async def reservation_list(self, request):
        return self.rows([f"""<div class="myArticle-list"><div class="infoBox"><div class="title">{title}</div>
          <div class="info"><span><strong>{library}</strong></span><span>자료실</span></div>
          <div class="info"><span>예약일 : 2026.12.20</span><span>예약순번 : 1번째 (1명 예약)</span></div></div>
          <div class="statusBox"><a onclick="javascript:fnLoanReservationCancelProc({no}); return false;">예약취소</a>
          </div></div>""" for no, title, library in self.reservations])

    async def search_list(self, request):
        return self.page(f'<ul class="listWrap">{"".join(self.search)}</ul>')

    async def popup(self, request):
        q = request.query
        return web.Response(content_type="text/html", text=f"""<script>/* alert("옛 공지") */</script>
          <form id="registForm" method="post">
          <input type="hidden" name="manageCode" value="{q['manageCode']}"/>
          <input type="hidden" name="regNo" value="{q['regNo']}"/>
          <input type="hidden" name="giveLibCode" value="111"/>
          <input type="hidden" name="appendixApplyYn" value="N"/>{self.form_extra}
          <table><tr><th>신청도서</th><td><ul><li>서명 : {self.form_title}</li><li>저자 : 가나다</li></ul></td></tr>
          <tr><th>보내는 도서관</th><td> 거마도서관 </td></tr>
          <tr><th>받는 도서관</th><td><select name="requestLibCode"><option value="">선택</option>
          <option value="222">송파위례도서관</option>
          <option value="901">송파스마트도서관(잠실나루역)</option>
          <option value="902">송파스마트도서관(방이역)</option></select></td></tr></table></form>""")

    # --- 쓰기 ---

    async def write(self, request):
        data = dict(await request.post())
        self.posts.append((request.path, data))
        if self.apply:
            path = request.path
            if path.endswith("ReservationApplyProc.do"):
                self.reservations.append(("12", "시험 책", "위례"))
            elif path.endswith("ReservationCancelProc.do"):
                self.reservations = [r for r in self.reservations if r[0] != data["recKey"]]
            elif path.endswith("ApplyPopProc.do"):
                names = {"222": "송파위례도서관", "901": "송파스마트도서관(잠실나루역)"}
                self.doorae.insert(0, ("77", "시험 책", "거마도서관", names[data["requestLibCode"]], "신청중"))
            elif path.endswith("LillCancelProc.do"):
                self.doorae = [("", *d[1:4], "신청취소") if d[0] == data["transactionNo"] else d for d in self.doorae]
            elif path.endswith("ReturnDelayProc.do"):
                self.loans = [(*r[:3], LATER, False, r[5]) if r[0] == data["recKey"] else r for r in self.loans]
        self.after_post()
        if self.hang:
            await asyncio.sleep(1)
        message = self.reply or ("처리되었습니다." if self.apply else "신청할 수 없습니다.")
        if path_is_form(request.path):
            return web.Response(status=self.post_status, content_type="text/html",
                                text=f'<script>alert("{message}"); self.close();</script>')
        return web.Response(status=self.post_status, content_type="application/json",
                            text=json.dumps({"msg": message}))


def path_is_form(path):
    return path.endswith("ApplyPopProc.do")


@pytest.fixture
def library(monkeypatch, tmp_path):
    fake = FakeLibrary()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state = {}

    async def start():
        app = web.Application()
        for name, handler in (("LOGIN_URL", fake.login), ("BOOKSOLE_APPLY_URL", fake.write), ("RENEW_URL", fake.write),
                              ("RESERVE_URL", fake.write), ("RESERVE_CANCEL_URL", fake.write),
                              ("BOOKSOLE_CANCEL_URL", fake.write)):
            app.router.add_post(path_of(name), handler)
        for name, handler in (("INDEX_URL", fake.index), ("LOAN_URL", fake.loan_list), ("SEARCH_URL", fake.search_list),
                              ("INTERLIBRARY_LOAN_URL", fake.doorae_list), ("RESERVATION_URL", fake.reservation_list),
                              ("BOOKSOLE_FORM_URL", fake.popup)):
            app.router.add_get(path_of(name), handler)
        state["runner"] = web.AppRunner(app)
        await state["runner"].setup()
        site = web.TCPSite(state["runner"], "localhost", 0)
        await site.start()
        state["port"] = site._server.sockets[0].getsockname()[1]
        ready.set()

    def path_of(name):
        return originals[name].replace("https://splib.or.kr", "")

    originals = {n: getattr(config, n) for n in dir(config) if n.endswith("_URL")}
    thread = threading.Thread(target=lambda: (loop.run_until_complete(start()), loop.run_forever()), daemon=True)
    thread.start()
    assert ready.wait(5)
    for name in originals:
        monkeypatch.setattr(config, name, f"http://localhost:{state['port']}{path_of(name)}")
    monkeypatch.setattr(http_utils, "LOGIN_URL", config.LOGIN_URL)
    monkeypatch.setattr(actions, "VERIFY_DELAY_SECONDS", 0)
    fake.store = AccountStore(tmp_path, use_keyring=False)
    fake.store.add("홍길동", "member-id", "secret-pw")
    yield fake
    asyncio.run_coroutine_threadsafe(state["runner"].cleanup(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


def run(library, capsys, *argv):
    code = cli.run_command([*argv, "--json"], library.store)
    return code, json.loads(capsys.readouterr().out)


RESERVE = ("reserve", "시험 책", "-u", "홍길동", "--copy", "MH:AA0000000001")
BOOKSOLE = ("booksole", "시험 책", "-u", "홍길동", "--copy", "MH:BB0000000001", "--to", "901")
RESERVE_CANCEL = ("reserve-cancel", "-u", "홍길동", "--id", "11")
BOOKSOLE_CANCEL = ("booksole-cancel", "-u", "홍길동", "--id", "66")
RENEW = ("renew", "-u", "홍길동", "--id", f"501@{DUE}")
ALL = [RESERVE, BOOKSOLE, RESERVE_CANCEL, BOOKSOLE_CANCEL, RENEW]
IDS = [a[0] for a in ALL]


@pytest.fixture
def with_application(library):
    library.doorae.insert(0, ("66", "신청한 책", "거마도서관", "송파위례도서관", "요청중"))
    return library


# --- 검색 ---

def test_search_json_lists_copies_and_actions(library, capsys):
    code, out = run(library, capsys, "search", "시험 책")
    assert code == 0 and out["complete"] is True
    first, second, third = out["results"]
    assert (first["library"], first["room"], first["status"]) == ("송파위례도서관", "자료실", "대출불가(대출중)")
    assert (first["reservation_count"], first["reservation_limit"], first["due_date"]) == (1, 5, "2026.12.24")
    assert first["actions"] == ["reserve"] and first["copy_id"] == "MH:AA0000000001"
    assert second["actions"] == ["booksole"] and second["copy_id"] == "MH:BB0000000001"
    assert third["actions"] == [] and third["copy_id"] is None


def test_search_without_results_is_complete(library, capsys):
    library.search = ['<li><p class="noResult">검색결과가 없습니다.</p></li>']
    code, out = run(library, capsys, "search", "없는 책")
    assert code == 0 and out["results"] == [] and out["complete"] is True


def test_search_row_with_conflicting_buttons_is_unreadable():
    html = f'<ul class="listWrap">{search_row("가", "나", reserve_button() + booksole_button())}</ul>'
    assert parse_search_rows(html) == ([], 1)


# --- 미리보기와 실행 ---

@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_preview_sends_nothing(with_application, capsys, argv):
    code, out = run(with_application, capsys, *argv)
    assert (code, out["status"]) == (0, "preview")
    assert out["confirm_command"].endswith("--yes")
    assert with_application.posts == []


@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_yes_sends_once_and_confirms_by_rereading(with_application, capsys, argv):
    with_application.reply = "알 수 없는 문구"
    code, out = run(with_application, capsys, *argv, "--yes")
    assert (code, out["status"]) == (0, "confirmed"), out
    assert len(with_application.posts) == 1


def test_request_fields_match_the_site_scripts(with_application, capsys):
    for argv in ALL:
        run(with_application, capsys, *argv, "--yes")
    assert with_application.posts == [
        ("/loanReservationApply/ajaxLoanReservationApplyProc.do",
         {"regCode": "AA", "regNo": "AA0000000001", "manageCode": "MH", "publishFormCode": "BO"}),
        ("/dooraeApply/dooraeLillApplyPopProc.do",
         {"manageCode": "MH", "regNo": "BB0000000001", "giveLibCode": "111", "appendixApplyYn": "N",
          "requestLibCode": "901"}),
        ("/loanReservationApply/ajaxLoanReservationCancelProc.do", {"recKey": "11"}),
        ("/mylibrary/doorae/ajaxDooraeLillCancelProc.do", {"transactionNo": "66"}),
        ("/intro/mypage/ajaxLoanReturnDelayProc.do",
         {"recKey": "501", "regNo": "R501", "manageCode": "MB", "publishFormCode": "MO"}),
    ]


@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_success_message_without_change_is_unverified(with_application, capsys, argv):
    with_application.apply = False
    with_application.reply = "정상적으로 처리되었습니다."
    code, out = run(with_application, capsys, *argv, "--yes")
    assert (code, out["status"]) == (3, "unverified")
    assert len(with_application.posts) == 1


@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_refusal_without_change_is_not_applied(with_application, capsys, argv):
    with_application.apply = False
    code, out = run(with_application, capsys, *argv, "--yes")
    assert (code, out["status"], out["site_message"]) == (1, "not_applied", "신청할 수 없습니다.")
    assert len(with_application.posts) == 1


@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_server_error_is_never_retried(with_application, capsys, argv):
    with_application.apply = False
    with_application.post_status = 500
    code, out = run(with_application, capsys, *argv, "--yes")
    assert (code, out["status"]) == (3, "unverified")
    assert len(with_application.posts) == 1


@pytest.mark.parametrize("applied, expected", [(True, (0, "confirmed")), (False, (3, "unverified"))])
def test_timeout_is_judged_by_rereading(library, capsys, monkeypatch, applied, expected):
    monkeypatch.setattr(actions, "POST_TIMEOUT_SECONDS", 0.2)
    library.hang, library.apply = True, applied
    code, out = run(library, capsys, *RESERVE, "--yes")
    assert (code, out["status"]) == expected
    assert len(library.posts) == 1


def test_incomplete_reread_is_unverified(library, capsys):
    library.broken_lists = True
    code, out = run(library, capsys, *RESERVE, "--yes")
    assert (code, out["status"]) == (3, "unverified")


def test_member_change_after_sending_is_unverified(library, capsys):
    library.after_post = lambda: setattr(library, "member", "다른사람")
    code, out = run(library, capsys, *RESERVE, "--yes")
    assert (code, out["status"]) == (3, "unverified")


def test_interrupt_after_sending_is_unverified(library, capsys, monkeypatch):
    async def interrupted(self, request):
        raise KeyboardInterrupt

    monkeypatch.setattr(actions.MemberSession, "post_once", interrupted)
    code, out = run(library, capsys, *RESERVE, "--yes")
    assert (code, out["status"]) == (3, "unverified")


def test_empty_list_after_cancel_is_not_taken_as_success(library, capsys):
    library.reservations.append(("13", "셋째 책", "위례"))
    library.after_post = lambda: setattr(library, "reservations", [])
    code, out = run(library, capsys, *RESERVE_CANCEL, "--yes")
    assert (code, out["status"]) == (3, "unverified")


def test_booksole_shipped_during_cancel_is_not_success(with_application, capsys):
    def ship():
        with_application.doorae[0] = ("", "신청한 책", "거마도서관", "송파위례도서관", "발송")

    with_application.apply = False
    with_application.after_post = ship
    code, out = run(with_application, capsys, *BOOKSOLE_CANCEL, "--yes")
    assert (code, out["status"]) == (3, "unverified")


# --- 보내기 전 검사 ---

def refused(library, capsys, *argv, status="refused", code=1):
    actual, out = run(library, capsys, *argv, "--yes")
    assert (actual, out["status"]) == (code, status), out
    assert library.posts == []
    return out["detail"]


def test_other_member_is_refused(library, capsys):
    library.member = "다른사람"
    assert "expected_name" in refused(library, capsys, *RESERVE)


def test_duplicate_reservation_is_refused(library, capsys):
    library.reservations.append(("12", "시험 책", "위례"))
    assert "이미 예약" in refused(library, capsys, *RESERVE)


def test_full_queue_is_refused(library, capsys):
    library.search[0] = search_row("시험 책", "송파위례도서관", reserve_button(), queue="예약 : 5명/5명")
    assert "가득" in refused(library, capsys, *RESERVE)


def test_booksole_limit_and_duplicate(library, capsys):
    library.doorae[:0] = [("1", "시험 책", "거마도서관", "송파위례도서관", "요청중")]
    assert "이미 책솔이" in refused(library, capsys, *BOOKSOLE)
    library.doorae[:0] = [("2", "나", "거마도서관", "송파위례도서관", "발송"), ("3", "다", "거마도서관", "송파위례도서관", "입수")]
    assert "3권" in refused(library, capsys, *BOOKSOLE)


def test_borrowed_booksole_still_listed_as_arrived_counts_once(library, capsys):
    for n in ("가", "나"):
        library.doorae.append(("", n, "거마도서관", "송파위례도서관", "입수"))
        library.loans.append((f"60{n}", n, "거마도서관", DUE, False, "책솔이<br>대출중"))
    code, out = run(library, capsys, *BOOKSOLE)
    assert (code, out["status"], out["target"]["booksole_used"]) == (0, "preview", 2)


def test_booksole_form_must_match_the_book(library, capsys):
    library.form_title = "엉뚱한 책"
    assert "다릅니다" in refused(library, capsys, *BOOKSOLE)


def test_unknown_booksole_form_field_is_refused(library, capsys):
    library.form_extra = '<input type="checkbox" name="agree" value="Y">'
    assert "구조" in refused(library, capsys, *BOOKSOLE)


def test_ambiguous_pickup_lists_site_options(library, capsys):
    code, out = run(library, capsys, *BOOKSOLE[:-1], "스마트")
    assert (code, out["status"]) == (2, "not_unique")
    assert [c["code"] for c in out["candidates"]] == ["901", "902"]
    code, out = run(library, capsys, *BOOKSOLE[:-2])
    assert (code, len(out["candidates"])) == (2, 3)


def test_ambiguous_copy_lists_candidates(library, capsys):
    library.search.append(search_row("시험 책", "거마도서관", reserve_button("AA0000000002", "MB")))
    code, out = run(library, capsys, "reserve", "시험 책", "-u", "홍길동")
    assert (code, out["status"], len(out["candidates"])) == (2, "not_unique", 2)
    code, out = run(library, capsys, "reserve", "시험 책", "-u", "홍길동", "--library", "거마")
    assert (code, out["target"]["copy_id"]) == (0, "MB:AA0000000002")


def test_incomplete_lists_are_refused(library, capsys):
    library.broken_lists = True
    library.posts.append("already")  # 처음부터 읽지 못하는 행을 보이게 한다
    code, out = run(library, capsys, *RESERVE, "--yes")
    assert (code, out["status"]) == (1, "refused") and library.posts == ["already"]


def test_renewal_skips_booksole_overdue_and_disabled(library, capsys):
    library.loans = [("1", "책솔이 책", "거마도서관", DUE, True, "책솔이<br>대출중"),
                     ("2", "연체 책", "거마도서관", OVERDUE, True, "대출중"),
                     ("3", "연장한 책", "거마도서관", DUE, False, "대출중")]
    code, out = run(library, capsys, "renew", "-u", "홍길동")
    assert (code, out["status"]) == (1, "refused")


def test_old_renewal_command_does_not_extend_twice(library, capsys):
    assert run(library, capsys, *RENEW, "--yes")[0] == 0
    library.loans = [(*r[:4], True, r[5]) for r in library.loans]
    assert run(library, capsys, *RENEW, "--yes")[1]["status"] == "refused"
    assert len(library.posts) == 1


@pytest.mark.parametrize("argv", [
    ("reserve", "시험 책", "-u", "홍길동", "--yes"),
    ("renew", "-u", "홍길동", "--yes"),
    ("booksole", "시험 책", "-u", "홍길동", "--copy", "MH:BB0000000001", "--yes"),
    ("reserve", "시험 책"),
    ("reserve", " ", "-u", "홍길동"),
])
def test_usage_errors_stop_before_login(library, argv):
    with pytest.raises(SystemExit) as exc:
        cli.run_command(list(argv), library.store)
    assert exc.value.code == 2 and library.posts == []


# --- 출력 ---

@pytest.mark.parametrize("argv", ALL, ids=IDS)
def test_output_has_no_credentials(with_application, capsys, argv):
    with_application.reply = "회원 12345678901 (010-1234-5678) 처리되었습니다."
    cli.run_command([*argv, "--yes"], with_application.store)
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "확인됨" in text
    for secret in ("member-id", "secret-pw", "fake-session", "12345678901", "010-1234-5678"):
        assert secret not in text


def test_confirm_command_quotes_titles(library, capsys):
    import shlex
    args = cli.build_parser("reserve").parse_args(["-u", "홍길동", "--", "-$(x) '책'"])
    command = cli.confirm_command("reserve", args, {"copy_id": "MH:A1"})
    parsed = cli.build_parser("reserve").parse_args(shlex.split(command)[2:])
    assert (parsed.title, parsed.target_id, parsed.yes) == ("-$(x) '책'", "MH:A1", True)


@pytest.mark.parametrize("a, b", [
    ("소나무언덕2호도서관", "소나무2호"), ("송이골 작은도서관", "송이골작은도서관"), ("송파어린이도서관", "엘스"),
    ("송파어린이영어도서관", "영어"), ("소나무언덕잠실본동도서관", "잠실본동"),
])
def test_library_names_match_across_pages(a, b):
    assert actions.library_key(a) == actions.library_key(b)


def test_every_pickup_library_is_distinct_and_survives_abbreviation():
    """신청 화면의 정식 이름과 목록의 줄인 이름이 같은 곳으로 맞아야 신청 결과를 확인할 수 있다."""
    names = ["송파글마루도서관", "송파어린이도서관", "송파위례도서관", "거마도서관", "돌마리도서관", "풍납도서관",
             "소나무언덕2호도서관", "소나무언덕3호도서관", "소나무언덕잠실본동도서관", "송파어린이영어도서관",
             "가락몰도서관", "송이골작은도서관"]
    names += [f"송파스마트도서관({place})" for place in (
        "잠실나루역", "방이역", "마천역", "거여역", "장지역", "잠실2동주민센터", "책박물관", "잠실근린공원", "풍납동", "송파동")]
    assert len({actions.library_key(n) for n in names}) == len(names)
    for name in names:
        assert actions.library_key(abbreviate_library_name(name)) == actions.library_key(name)
        assert actions.match_library(name, names) == [name]
    assert len(actions.match_library("스마트도서관", names)) == 10
    assert actions.match_library("잠실나루역", names) == ["송파스마트도서관(잠실나루역)"]
    assert actions.match_library("어린이도서관", names) == ["송파어린이도서관"]
