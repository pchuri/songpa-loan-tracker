import re
import unicodedata
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from songpa_core.config import LOAN_URL, INTERLIBRARY_LOAN_URL
from songpa_core.http_utils import AuthError


# 지역에서 통하는 이름이 정식 명칭과 다른 분관들.
LIBRARY_ALIASES = {
    "송파어린이영어도서관": "영어도서관",
    "송파스마트도서관(잠실나루역)": "스마트도서관",
    "송파어린이도서관": "엘스도서관",
}


def abbreviate_library_name(library_name):
    """도서관 이름을 카드에 들어갈 짧은 형태로 줄인다.

    대출·상호대차·예약이 각자 다르게 줄이면 같은 분관이 화면마다 다른 이름으로
    보이므로(송파어린이도서관 -> 어린이 / 엘스도서관 / 엘스) 이 함수 하나만 쓴다.
    """
    if not library_name:
        return library_name
    aliased = LIBRARY_ALIASES.get(library_name, library_name)
    shortened = aliased.replace('송파', '').replace('도서관', '').strip()
    # '송파도서관'처럼 접미사만으로 이루어진 이름은 통째로 사라지므로 원본을 남긴다.
    return shortened or aliased


# LIBRARY_ALIASES로 줄인 이름도 정식 이름과 같게 본다.
_KEY_ALIASES = {"엘스": "어린이", "영어": "어린이영어", "스마트": "스마트(잠실나루역)"}


def library_key(name) -> str:
    """화면마다 다른 도서관 표기를 맞춘다 (소나무언덕2호도서관 / 소나무2호, 송이골 작은도서관 / 송이골작은도서관)."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFC", str(name or "")))
    key = re.sub(r"송파|도서관|작은|언덕|소나무", "", text)
    return _KEY_ALIASES.get(key, key) or text


def title_key(title) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", str(title or ""))).casefold()


def parse_index_content(content):
    LOAN_PATH = urlparse(LOAN_URL).path
    INTERLIBRARY_PATH = urlparse(INTERLIBRARY_LOAN_URL).path

    soup = BeautifulSoup(content or "", 'html.parser')
    barcode_info_div = soup.find('div', {'class': 'barcodeInfo'})
    if not barcode_info_div or not barcode_info_div.contents:
        raise AuthError("로그인 세션이 유효하지 않습니다 (페이지에 사용자 정보 없음).")
    first = barcode_info_div.contents[0]
    # 첫 항목이 글자가 아니라 태그일 수도 있다(Tag에는 strip이 없다). 어느 쪽이든 글자만 읽는다.
    name = first.strip() if isinstance(first, str) else first.get_text(strip=True)
    if not name:
        # 빈 회원 표시를 이름으로 받아들이면 시작·끝 이름이 둘 다 ""로 "같다"고 판정된다.
        raise AuthError("로그인 세션이 유효하지 않습니다 (회원 표시가 비어 있음).")

    loan_status_link = soup.find('a', href=LOAN_PATH)
    interlibrary_status_link = soup.find('a', href=INTERLIBRARY_PATH)
    if not loan_status_link or not interlibrary_status_link:
        raise AuthError("로그인 세션이 유효하지 않습니다 (페이지에 대출 메뉴 없음).")

    loan_status_span = loan_status_link.find('span')
    interlibrary_status_span = interlibrary_status_link.find('span')
    num_loans = int(loan_status_span.text.strip()) if loan_status_span else 0
    num_interlibrary_loans = int(interlibrary_status_span.text.strip()) if interlibrary_status_span else 0

    return name, num_loans, num_interlibrary_loans
