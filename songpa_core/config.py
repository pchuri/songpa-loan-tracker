from enum import Enum


LOGIN_URL = "https://splib.or.kr/intro/program/memberLoginProc.do"
INDEX_URL = "https://splib.or.kr/intro/index.do"
LOAN_URL = "https://splib.or.kr/intro/program/mypage/loanStatusList.do"
INTERLIBRARY_LOAN_URL = "https://splib.or.kr/intro/program/mypage/dooraeLillStatusList.do"
RESERVATION_URL = "https://splib.or.kr/intro/program/mypage/reservationStatusList.do"
CT = "application/x-www-form-urlencoded"


class DOORAE_STATUS(Enum):
    SENDING = "발송"
    OBTAINED = "입수"
    RETURNING = "복귀중"
    REQUESTED = "요청중"
    APPLIED = "신청중"

# 아래 주소와 인자는 2026-12-20에 사이트의 JS·폼에서 확인했다 (kolaseek.js, 목록 화면의 인라인 스크립트, 책솔이 팝업).
SEARCH_URL = "https://splib.or.kr/intro/program/plusSearchResultList.do"
COLLECTION_URL = "https://splib.or.kr/intro/search/include/plusCollectionBookList.do"
RESERVE_URL = "https://splib.or.kr/loanReservationApply/ajaxLoanReservationApplyProc.do"
RESERVE_CANCEL_URL = "https://splib.or.kr/loanReservationApply/ajaxLoanReservationCancelProc.do"
BOOKSOLE_FORM_URL = "https://splib.or.kr/dooraeApply/dooraeLillApplyPop.do"
BOOKSOLE_APPLY_URL = "https://splib.or.kr/dooraeApply/dooraeLillApplyPopProc.do"
BOOKSOLE_CANCEL_URL = "https://splib.or.kr/mylibrary/doorae/ajaxDooraeLillCancelProc.do"
RENEW_URL = "https://splib.or.kr/intro/mypage/ajaxLoanReturnDelayProc.do"
