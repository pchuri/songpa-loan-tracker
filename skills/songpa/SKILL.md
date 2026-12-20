---
name: songpa
description: 송파구립도서관(splib.or.kr) 대출·상호대차·예약 현황 조회, 도서 검색, 예약·책솔이(상호대차) 신청과 취소, 대출 연장을 songpa 명령어로 한다. "도서관 대출 현황", "반납 언제야", "상호대차 도착했어?", "이 책 예약해 줘", "책솔이 신청해 줘", "연장해 줘" 같은 요청에 사용. 신청·취소·연장은 사용자가 그 건을 승인한 뒤에만 보낸다.
---

# songpa — 송파구립도서관 조회·신청

`songpa` 명령어로 등록된 계정들의 대출·상호대차·예약 현황을 읽고, 책을 찾아 예약·책솔이·연장을 한다.
도서관 홈페이지의 상태를 바꾸는 것은 `--yes`를 붙인 신청·취소·연장 명령뿐이다.

## 전제 조건

- `songpa`가 설치돼 있어야 한다: `uv tool install git+https://github.com/pchuri/songpa-loan-tracker`
  (설치 확인: `songpa --version`)
- 계정이 등록돼 있어야 한다: `songpa accounts list`. 없으면 사용자에게 직접 `songpa accounts add`를
  실행해 달라고 안내한다. **비밀번호를 대화로 받거나 명령줄 인자로 넘기지 않는다.**
- splib.or.kr에 직접 닿는 네트워크에서만 동작한다. 이 명령은 사용자 PC·휴대폰처럼 로컬에서 도는
  에이전트에서만 쓴다. 클라우드 샌드박스나 회사 VPN에서는 접속이 막혀 실패할 수 있다.

## 사용법

```bash
songpa --json                 # 전체 계정 (분석·답변용으로 권장)
songpa --json -u 홍길동       # 특정 계정만 (이름이나 아이디, 여러 번 가능)
songpa                        # 사람이 읽는 요약
songpa --html                 # 카드 화면을 브라우저로 열기 (사용자가 화면을 원할 때)
songpa --plan                 # 도서관별 반납·픽업 리포트 (메시지로 보낼 글이 필요할 때)
```

종료 코드: `0` 성공, `1` 일부 계정 조회 실패(결과는 출력됨, 다른 계정 결과는 유효), `2` 계정 미등록·
잘못된 옵션·같은 아이디 중복 등록.

## JSON 읽는 법

```json
{
  "fetched_at": "2026-10-05T09:30:00",
  "accounts": [
    {
      "label": "홍길동",
      "name": "홍길동",
      "book_count": 3,
      "interlibrary_count": 2,
      "ready_for_pickup_count": 1,
      "books": [
        {"title": "...", "status": "loaned", "due_date": "2026.10.07", "days_left": 2,
         "transit_status": null, "is_interlibrary": true, "library": "거마", "providing_library": "위례"}
      ],
      "reservations": [
        {"reservation_id": "1001", "title": "...", "library": "잠실", "ready_for_pickup": true,
         "pickup_deadline": "2026.10.08", "rank": null, "waiting_count": null, "reserved_date": "2026.09.30"}
      ]
    }
  ],
  "complete": true
}
```

- `books[].status`
  - `loaned`: 대출 중. `days_left`가 음수면 연체, 0이면 오늘 반납. 반납일을 못 읽으면 `days_left`가
    `null`이고 `due_date`에 사이트 글자가 그대로 들어 있다.
  - `ready_for_pickup`: 상호대차 책이 `library`(수령 도서관)에 도착. 찾아와야 한다.
  - `in_transit`: 상호대차 신청·이동 중. `transit_status`에 사이트 상태(`발송`·`요청중`·`신청중`).
- `is_interlibrary`: 상호대차(책솔이 포함) 여부. 상호대차 대출은 `library`가 수령·반납 도서관,
  `providing_library`가 책을 보내 준 도서관이다.
- `book_count`·`interlibrary_count`는 데스크톱 앱·아이폰 위젯의 `대출권수 (상호대차)` 표시와 같은 기준이다
  (도착·이동 중인 상호대차 건 포함).
- `reservations[].ready_for_pickup`이 true면 예약한 책이 도착해 `pickup_deadline`까지 찾아가야 한다.
  아니면 `rank`가 대기 순번이다.
- 계정에 `error`가 있으면 그 계정은 조회 실패다(비밀번호 오류, 접속 실패, 세션 이상 등). 다른 계정 결과는
  정상이다. 실패한 계정의 `book_count` 등 0은 "없음"이 아니라 **"모름"**이다(`partial: true`).
- `partial: true`(계정)·`complete: false`(최상위)면 합계를 확정치로 말하지 않는다. 이유는 계정의
  `warnings`에 있다(예: 마지막 쪽 전에 빈 쪽, 반복 페이지, 쪽수 상한 50 도달, 읽지 못한 행, 첫 화면 대출 수보다
  목록이 적음, 다른 계정과 같은 회원 표시). 목록은 페이지 표시를 따라 끝까지 읽고, 잘리면 이렇게 드러낸다.
- `books[].possible_duplicate: true`: 대출 중인 책과 **제목만** 같은 진행 중 상호대차다. 같은 권인지 확인되지
  않아 따로 보여 준다. 같은 권으로 묶는 것은 등록번호와 제공 도서관이 양쪽에서 하나로 확인될 때뿐이다.
  대출한 책솔이는 반납 전까지 사이트의 책솔이 현황에 `입수`로 남는데 그 행에는 등록번호가 없다. 그래서 공개 검색에서
  제공 도서관의 소장본이 그 대출 중인 책 하나뿐일 때만 한 권으로 묶는다. 복본이 있거나 검색에 실패하면 이 표시가 남는다.
  상호대차 상태가 바뀌는 중(입수→대출)에는 같은 건이 두 번 보이거나 빠질 수 있으니 확정으로 말하지 않는다.
- `reservations[].reservation_id`: 사이트의 예약 ID(없으면 `null`). 이미 같은 예약이 있는지 판단할 때 쓴다.
  같은 제목을 다른 도서관에 건 예약은 정상적인 별개 건이다.
- 상호대차 합계(예: 가족 합산 18건)는 관측에 기댄 사용 습관일 뿐 도서관 자격 규칙이 아니다.
  `interlibrary_count`는 상호대차 대출·이동 중·입수를 포함하고 복귀중은 뺀다.

## 본인 확인과 그 한계

- 계정은 한 번에 하나씩 조회한다. 같은 아이디(공백·대소문자 차이 포함)가 두 번 등록돼 있으면 로그인 전에
  거부한다. 서로 다른 계정이 같은 세션을 받으면 두 계정 모두 오류로 처리한다.
- 목록은 최종 주소가 요청한 페이지인지, 로그인 화면이 아닌지, 세션 쿠키가 바뀌지 않았는지 확인한 뒤에만 쓴다.
- 조회 시작과 끝에 첫 화면의 회원 표시를 비교해 도중에 바뀌면 오류로 처리한다. `label`은 화면용 별칭이라
  회원 이름과 같다고 가정하지 않는다. `accounts.json`의 계정에 선택 항목 `expected_name`을 적어 두면
  그 값과도 대조한다.
- 회원 표시가 비어 있으면 로그인 세션이 아닌 것으로 보고 그 계정을 오류로 처리한다.
- 서로 다른 계정이 같은 회원 표시로 보이면 두 계정 모두 `partial: true`(경고 포함), 최상위 `complete: false`다.
  동명이인인지 서버 쪽 세션 혼선인지 이름만으로는 구별할 수 없어서다(`expected_name` 대조도 이름 비교라 마찬가지).
  목록은 보여 주되 합계는 확정치로 말하지 않는다.
- 한계: 이름은 동명이인·표기 차이가 있을 수 있어 완전한 신원 증명이 아니다. 한 계정 안에서 서버 쪽 세션 혼선으로
  같은 이름의 다른 사람 화면이 오는 경우는 감지하지 못한다.

## 검색

```bash
songpa search 아몬드 --json                  # 제목만. 저자를 넣으면 0건이 나온다
songpa search 아몬드 --json --library 위례
```

- 결과: `title`, `author`, `library`, `room`, `status`, `reservation_count`/`reservation_limit`, `due_date`,
  `actions`(`reserve`·`booksole`), `copy_id`. `actions`가 비면 지금 신청할 수 없는 책이고 `copy_id`는 `null`이다.
- 보통 대출 중인 책은 예약, 비치 중인 책은 책솔이가 된다. `actions`를 그대로 따른다.
- `complete: false`면 결과가 잘렸다. 제목을 더 자세히 적거나 `--pages`(최대 20)를 늘린다.

## 신청·취소·연장 (쓰기)

| 명령 | 하는 일 | 대상 지정 |
|---|---|---|
| `songpa reserve 제목 -u 이름` | 예약 신청 | `--library`, `--copy` |
| `songpa reserve-cancel [제목] -u 이름` | 예약 취소 | `--library`, `--id` |
| `songpa booksole 제목 -u 이름 --to 받을도서관` | 책솔이 신청 | `--library`, `--copy` |
| `songpa booksole-cancel [제목] -u 이름` | 책솔이 신청 취소 | `--library`, `--id` |
| `songpa renew [제목] -u 이름` | 대출 연장 | `--library`, `--id` |

순서를 지킨다.

1. `--yes` 없이 `--json`으로 미리보기를 실행한다. 아무것도 보내지 않는다.
2. `status: "preview"`면 계정, 책, 소장 도서관, 받을 도서관, 날짜, `warnings`를 사용자에게 보여 주고 승인을 받는다.
   승인은 그 건에만 유효하다. 여러 건이면 모두 보여 준다.
3. 승인받으면 결과의 `confirm_command`를 바꾸지 않고 한 번 실행한다(`--json`은 붙여도 된다).
4. `status`대로 전한다.

| `status` | 종료 코드 | 뜻과 할 일 |
|---|---|---|
| `preview` | 0 | 보내지 않음 |
| `confirmed` | 0 | 목록을 다시 읽어 확인함. 이때만 "됐다"고 말한다 |
| `not_applied` | 1 | 사이트가 거절했고 목록도 그대로. `site_message`를 전한다 |
| `refused` / `error` | 1 | 검사나 조회에서 멈춤. 보내지 않음. `detail`을 전한다 |
| `not_unique` | 2 | 대상이 하나가 아님. `candidates`에서 사용자가 고르게 한다 |
| `unverified` | 3 | **처리됐는지 모름. 다시 실행하지 않는다.** 사용자에게 사이트 확인을 부탁한다 |

- 잘못된 옵션도 종료 코드 2이고 JSON 없이 사용법이 나온다.
- 받을 도서관은 `--to`에 이름이나 코드로 적는다. 빼고 실행하면 사이트가 주는 목록이 `candidates`로 나온다.
  "스마트도서관"은 여러 곳이라 역 이름까지 필요하다(예: `잠실나루역`).
- 책솔이는 1인당 3권이다(사이트 안내). 진행 중인 신청과 책솔이로 빌린 책을 함께 센다.
- 연장은 사이트에 반납연기 버튼이 있는 책만 된다. 책솔이와 연체 도서는 안 된다. 연장 식별자에는 반납일이 들어 있어,
  이미 연장된 책에 예전 명령을 다시 실행하면 보내지 않는다.
- 사이트의 회원 표시가 등록한 계정 이름이나 `expected_name`과 다르면 보내지 않는다.
- 재대출, 희망도서 신청, 전자책은 지원하지 않는다.

## 답변 요령

- 날짜는 `fetched_at` 기준이다. "오늘", "내일"을 말할 때 이 시각을 기준으로 한다.
- 급한 것부터: 연체·오늘 반납 → 찾아올 책(`ready_for_pickup`, 예약 도착) → 반납 임박 → 나머지.
- 계정 아이디는 답변에 쓰지 않고 `label`로 부른다.
