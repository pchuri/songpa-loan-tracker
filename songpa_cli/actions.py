"""songpa의 검색·신청·취소·연장 명령. 쓰기 명령은 --yes가 없으면 미리보기만 한다."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shlex
import sys

from songpa_cli.accounts import AccountError, AccountStore
from songpa_cli.text import clean

EXIT_OK = 0
EXIT_FAILED = 1       # 조회 실패, 보내기 전 검사에서 멈춤, 보냈지만 반영되지 않음
EXIT_USAGE = 2        # 잘못된 옵션, 대상이 하나로 정해지지 않음
EXIT_UNVERIFIED = 3   # 보냈지만 결과를 확인하지 못함

ACTION_NAMES = {
    "reserve": "예약 신청",
    "reserve-cancel": "예약 취소",
    "booksole": "책솔이 신청",
    "booksole-cancel": "책솔이 신청 취소",
    "renew": "대출 연장(반납연기)",
}
COMMANDS = ("search", *ACTION_NAMES)
FIELD_NAMES = (
    ("title", "책"), ("author", "저자"), ("library", "소장 도서관"), ("room", "자료실"),
    ("pickup_library", "받을 도서관"), ("pickup_code", "받을 도서관 코드"), ("status", "상태"),
    ("reservation_count", "현재 예약자"), ("rank", "예약 순번"), ("reserved_date", "예약일"),
    ("pickup_deadline", "수령 마감일"), ("applied_date", "신청일"), ("loan_date", "대출일"),
    ("due_date", "반납예정일"), ("booksole_used", "이용 중인 책솔이"), ("copy_id", "식별자"), ("id", "식별자"),
)


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 합니다")
    return value


def build_parser(command: str) -> argparse.ArgumentParser:
    if command == "search":
        p = argparse.ArgumentParser(prog="songpa search", description="제목으로 전체 도서관의 책을 찾습니다 (로그인 없음).")
        p.add_argument("title", metavar="제목", help="책 제목 (저자는 넣지 않기)")
        p.add_argument("--library", metavar="도서관", help="이 도서관의 책만")
        p.add_argument("--pages", type=_positive_int, default=4, metavar="쪽",
                       help="최대로 읽을 쪽수, 한 쪽에 50건 (기본 4, 최대 20)")
        p.add_argument("--json", action="store_true", help="JSON으로 출력")
        return p

    p = argparse.ArgumentParser(
        prog=f"songpa {command}",
        description=f"{ACTION_NAMES[command]}. 기본은 미리보기이고, 미리보기가 알려 준 명령(--yes 포함)만 실제로 보냅니다.")
    applying = command in ("reserve", "booksole")
    p.add_argument("title", metavar="제목", nargs=None if applying else "?", help="책 제목")
    p.add_argument("-u", "--user", required=True, metavar="이름", help="계정 이름이나 아이디 (하나)")
    p.add_argument("--library", metavar="도서관", help="책을 가진 도서관")
    if applying:
        p.add_argument("--copy", dest="target_id", metavar="식별자", help="songpa search가 보여 주는 책 식별자")
    else:
        p.add_argument("--id", dest="target_id", metavar="식별자", help="미리보기가 보여 주는 식별자")
    if command == "booksole":
        p.add_argument("--to", dest="pickup", metavar="도서관", help="받을 도서관 이름이나 코드")
    p.add_argument("--yes", action="store_true", help="실제로 보내기 (식별자 필수)")
    p.add_argument("--json", action="store_true", help="JSON으로 출력")
    return p


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def run_search(args) -> int:
    from songpa_core.actions import match_library
    from songpa_core.search import MAX_SEARCH_PAGES, search_books

    found = asyncio.run(search_books(args.title, min(args.pages, MAX_SEARCH_PAGES)))
    rows = found["results"]
    if args.library:
        names = match_library(args.library, sorted({r["library"] for r in rows}))
        rows = [r for r in rows if r["library"] in names]
    if args.json:
        hidden = ("manage_code", "reg_no", "reg_code", "publish_form_code", "book_key", "collection_args")
        _print_json({"query": args.title, "total": found["total"], "complete": not found["partial"],
                     "warnings": found["warnings"],
                     "results": [{k: v for k, v in r.items() if k not in hidden} for r in rows]})
        return EXIT_OK

    print(clean(f"'{args.title}' 검색 결과 {len(rows)}건" + (f" (전체 {found['total']}건)" if found["total"] else "")))
    for r in rows:
        print()
        print(clean(f"{r['title']} — {r['author']} ({r['publisher']}, {r['year']})"))
        print(clean(f"  {r['library']} · {r['room']} · {r['call_number']}"))
        details = [r["status"]]
        if r["reservation_count"] is not None:
            details.append(f"예약 {r['reservation_count']}/{r['reservation_limit']}명")
        if r["due_date"]:
            details.append(f"반납예정 {r['due_date']}")
        print(clean("  " + " · ".join(details)))
        if r["copy_id"]:
            names = {"reserve": "예약", "booksole": "책솔이"}
            print(clean(f"  가능: {', '.join(names[a] for a in r['actions'])} · 식별자 {r['copy_id']}"))
    for warning in found["warnings"]:
        print(clean(f"⚠️ {warning}"), file=sys.stderr)
    return EXIT_OK


def confirm_command(command: str, args, target: dict) -> str:
    """미리보기에서 본 대상을 그대로 실행하는 명령."""
    parts = ["songpa", command]
    if command in ("reserve", "booksole"):
        parts += [args.title, "-u", args.user, "--copy", target["copy_id"]]
    else:
        parts += ["-u", args.user, "--id", target["id"]]
    if command == "booksole":
        parts += ["--to", target["pickup_code"]]
    # 제목이 '-'로 시작하면 옵션으로 읽히므로 맨 뒤로 보낸다.
    if command in ("reserve", "booksole") and args.title.startswith("-"):
        parts = [p for i, p in enumerate(parts) if i != 2] + ["--yes", "--", args.title]
    else:
        parts.append("--yes")
    return " ".join(shlex.quote(p) for p in parts)


def _print_target(target: dict) -> None:
    for key, name in FIELD_NAMES:
        value = target.get(key)
        if value in (None, ""):
            continue
        if key == "reservation_count":
            value = f"{value}/{target.get('reservation_limit')}명"
        elif key == "booksole_used":
            value = f"{value}/{target.get('booksole_limit')}권"
        print(clean(f"  {name}: {value}"))


def _print_result(command: str, result: dict) -> None:
    status = result["status"]
    failed = status in ("refused", "error", "not_unique")
    if not failed:
        headline = {"preview": "미리보기 (아직 보내지 않았습니다)", "confirmed": "✅ 확인됨",
                    "not_applied": "❌ 반영되지 않음", "unverified": "⚠️ 결과 미확인"}[status]
        print(clean(f"{ACTION_NAMES[command]}: {headline}"))
        print(clean(f"  계정: {result['account']}"))
        _print_target(result.get("target") or {})
        for warning in result.get("warnings", []):
            print(clean(f"  ⚠️ {warning}"))
    if status == "preview":
        print("\n이대로 보내려면:")
        print(clean(f"  {result['confirm_command']}"))
        return
    if not failed:
        print(clean(f"  {result['detail']}"))
        if result.get("site_message"):
            print(clean(f"  사이트 문구: {result['site_message']}"))
        if status == "unverified":
            print("  이미 처리됐을 수 있습니다. 같은 명령을 다시 실행하지 말고 도서관 사이트에서 확인해 주세요.")
        return
    print(clean(f"보내지 않았습니다: {result['detail']}"), file=sys.stderr)
    for candidate in result.get("candidates", []):
        if "code" in candidate:
            print(clean(f"  {candidate['code']}  {candidate['name']}"), file=sys.stderr)
            continue
        identifier = candidate.get("copy_id") or candidate.get("id")
        where = candidate["library"] + (f" → {candidate['pickup_library']}" if candidate.get("pickup_library") else "")
        when = f" · 반납예정 {candidate['due_date']}" if candidate.get("due_date") else ""
        print(clean(f"  {identifier}  {candidate['title']} · {where}{when}"), file=sys.stderr)


async def _run_action(command: str, args, credential: dict, progress: dict) -> dict:
    from songpa_core import actions

    async with actions.MemberSession(credential) as session:
        if command == "reserve":
            plan = await actions.prepare_reserve(session, args.title, args.target_id, args.library)
        elif command == "booksole":
            plan = await actions.prepare_booksole(session, args.title, args.pickup, args.target_id, args.library)
        elif command == "reserve-cancel":
            plan = await actions.prepare_reserve_cancel(session, args.title, args.target_id, args.library)
        elif command == "booksole-cancel":
            plan = await actions.prepare_booksole_cancel(session, args.title, args.target_id, args.library)
        else:
            plan = await actions.prepare_renew(session, args.title, args.target_id, args.library)

        result = {"target": plan.target, "warnings": list(plan.warnings)}
        progress.update(result)
        if not args.yes:
            if not session.identity_confirmed:
                result["warnings"].append("사이트의 회원 표시가 등록한 계정 이름과 달라 --yes로 보낼 수 없습니다. "
                                          "accounts.json의 계정에 expected_name을 적어 주세요.")
            return {"status": "preview", **result, "confirm_command": confirm_command(command, args, plan.target)}

        outcome = await actions.execute(session, plan, on_send=lambda: progress.update(sent=True))
        return {"status": outcome.status, **result, "detail": outcome.detail, "site_message": outcome.site_message}


def run_action(command: str, args, store: AccountStore) -> int:
    from songpa_core.actions import ActionRefused, TargetNotUnique

    credentials = store.credentials([args.user])
    if len(credentials) != 1:
        raise AccountError("계정이 하나로 정해지지 않습니다. 아이디로 지정해 주세요.")

    progress = {}
    try:
        result = asyncio.run(_run_action(command, args, credentials[0], progress))
    except TargetNotUnique as exc:
        result = {"status": "not_unique", "detail": str(exc), "candidates": exc.candidates}
    except ActionRefused as exc:
        result = {"status": "refused", "detail": str(exc)}
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        if progress.pop("sent", False):
            # 요청이 나간 뒤의 중단·오류다. 처리됐을 수 있으므로 실패라고 하지 않는다.
            result = {"status": "unverified", **progress, "detail": f"결과를 확인하기 전에 중단됐습니다 ({type(exc).__name__})"}
        elif isinstance(exc, Exception):
            result = {"status": "error", "detail": str(exc) or type(exc).__name__}
        else:
            result = {"status": "error", "detail": "중단됐습니다"}

    result = {"action": command, "account": credentials[0]["label"], **result}
    if args.json:
        _print_json(result)
    else:
        _print_result(command, result)
    return {"preview": EXIT_OK, "confirmed": EXIT_OK, "not_unique": EXIT_USAGE,
            "unverified": EXIT_UNVERIFIED}.get(result["status"], EXIT_FAILED)


def run_command(argv: list[str], store: AccountStore) -> int:
    command = argv[0]
    parser = build_parser(command)
    args = parser.parse_args(argv[1:])
    if getattr(args, "title", None) is not None and not args.title.strip():
        parser.error("제목이 비어 있습니다.")
    if getattr(args, "yes", False):
        # 미리보기와 실행 사이에 검색 결과나 목록이 바뀌어도 사용자가 본 대상만 보내게 한다.
        if not args.target_id:
            parser.error("--yes는 미리보기가 알려 준 식별자"
                         f"({'--copy' if command in ('reserve', 'booksole') else '--id'})와 함께 써 주세요.")
        if command == "booksole" and not args.pickup:
            parser.error("--yes는 받을 도서관(--to)과 함께 써 주세요.")
    logging.getLogger("songpa_core").setLevel(logging.CRITICAL)
    try:
        if command == "search":
            return run_search(args)
        return run_action(command, args, store)
    except AccountError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - 검색 실패를 한 줄로 알린다
        print(clean(f"오류: {exc}"), file=sys.stderr)
        return EXIT_FAILED
