"""Concert Planner — 외부 API Tool (F3001 ~ F3004)

Tool 세 개 (모두 외부 API 툴, 필수):
    search_performances      F3002  후보 조회      KOPIS 공연목록
    get_performance_detail   F3003  상세정보 조회  KOPIS 공연상세 (러닝타임 · 가격 · 공연 시각)
    search_venue             F3004  보조 정보 검색 카카오 로컬 (공연장 위치 · 가까운 지하철역)

지킬 약속
    · 성공도 실패도 ok() · fail() 로 돌려준다. 예외를 밖으로 던지지 않는다
    · 응답 원본을 통째로 넘기지 않는다. 판단에 쓸 값만 뽑는다
    · 비어 있는 값은 "" 나 0 으로 채우지 않는다 (None 으로 두거나 실패 코드로 구분)
    · API 키는 .env 에서 읽는다. 코드에 적지 않는다 (NF3001)

실행:
    python tools.py      → Tool 목록과 정상 · 실패 결과를 찍는다
"""
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import requests
from dotenv import load_dotenv

load_dotenv()

KST = timezone(timedelta(hours=9))
TIMEOUT = 10


# ── ① 약속: 성공도 실패도 같은 모양 ──────────────────────────
def ok(data):
    return {"ok": True, "data": data}


def fail(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


# 실패 코드
#   BAD_ARGUMENT    입력이 규격과 다르다 (빈 값 · 형식 틀림 · 모르는 인자)
#   INVALID_KEY     키가 없거나 틀렸다              → 재시도·재계획 무의미, 바로 안내
#   NOT_FOUND       찾는 대상이 없다 (없는 공연 ID)
#   NO_DATA         조회는 됐지만 결과가 비었다 (조건에 맞는 공연 없음)  → 재계획 대상
#   NO_RESULT       검색 결과가 없다 (공연장 위치 검색)
#   NO_RUNTIME      공연은 있으나 러닝타임이 비어 있다 → 판단하지 않고 제외
#   UPSTREAM_ERROR  외부 API 가 응답하지 않았다 (시간 초과 · 서버 오류)
FAIL_CODES = ["BAD_ARGUMENT", "INVALID_KEY", "NOT_FOUND", "NO_DATA",
              "NO_RESULT", "NO_RUNTIME", "UPSTREAM_ERROR"]


# ── ② Tool 명함: 이름 · 설명 · 입력 규격 · 함수 ──────────────
@dataclass
class Tool:
    name: str             # 이름표
    description: str      # 언제 쓰는지 (모델이 읽는다)
    parameters: dict      # 입력 규격 (JSON Schema)
    func: Callable        # 실제로 일하는 함수
    kind: str = "external"            # external: 외부 API 툴 / local: 로컬 서버 API 툴
    source: str = ""                  # 출처 (NF3007)
    fail_codes: list = field(default_factory=list)

    def run(self, **kwargs):
        try:
            return self.func(**kwargs)
        except TypeError:
            return fail("BAD_ARGUMENT", "입력값이 규약과 다릅니다.")
        except Exception:
            return fail("UPSTREAM_ERROR", "Tool 실행 중 오류입니다.")


# ── 공통 도우미 ─────────────────────────────────────────────
def today_kst() -> date:
    return datetime.now(KST).date()


def parse_date(value: str) -> date | None:
    """'2026-11-21' / '20261121' / '2026.11.21' 만 받는다. 그 밖은 None"""
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def _iso(value: str | None) -> str | None:
    d = parse_date(value or "")
    return d.isoformat() if d else None


# ── KOPIS 공통 ──────────────────────────────────────────────
KOPIS_BASE = "http://www.kopis.or.kr/openApi/restful"   # https 는 301 로 돌려보낸다
KOPIS_RETRY = 2                                          # 동시 호출이 많으면 일시적으로 응답하지 않는다 (실측: 8개 동시면 절반 실패)
KOPIS_MIN_INTERVAL = 0.35                                # 호출 사이 최소 간격(초). 몰아 부르면 'Request Blocked'로 한동안 막힌다
DETAIL_TTL = 600                                         # 공연 상세 · 목록 결과를 다시 쓰는 시간(초)
KOPIS_COOLDOWN = 120                                     # 'Request Blocked'를 확인하면 이 시간 동안 KOPIS를 부르지 않는다(초)
BLOCKED_MSG = "KOPIS가 짧은 시간에 요청이 많아 잠시 막았습니다. 몇 분 뒤 다시 시도하세요."
_kopis_gate = threading.Semaphore(2)
_rate_lock = threading.Lock()
_kopis_last = 0.0
_blocked_until = 0.0                                     # 막혀 있는 동안 계속 두드리면 차단이 길어진다 → 잠시 멈춘다
_detail_cache: dict[str, tuple[float, dict]] = {}
_list_cache: dict[str, tuple[float, dict]] = {}
MAX_RANGE_DAYS = 31                                      # KOPIS 공연목록 조회 기간 상한

# 장르 → KOPIS shcate
GENRES = {"대중음악": "CCCD", "뮤지컬": "GGGA", "연극": "AAAA", "클래식": "CCCA",
          "국악": "CCCC", "무용": "BBBC", "대중무용": "BBBE", "서커스/마술": "EEEA", "복합": "EEEB"}

# 시도 → signgucode
SIDO = {"서울": "11", "부산": "26", "대구": "27", "인천": "28", "광주": "29", "대전": "30",
        "울산": "31", "세종": "36", "경기": "41", "강원": "51", "충북": "43", "충남": "44",
        "전북": "52", "전남": "46", "경북": "47", "경남": "48", "제주": "50"}

# 동네 · 구 → (signgucode, signgucodesub). 공연이 몰린 곳 위주, 필요하면 더한다
DISTRICTS = {
    "홍대": ("11", "1144"), "합정": ("11", "1144"), "마포": ("11", "1144"), "마포구": ("11", "1144"),
    "대학로": ("11", "1111"), "혜화": ("11", "1111"), "종로": ("11", "1111"), "종로구": ("11", "1111"),
    "강남": ("11", "1168"), "강남구": ("11", "1168"), "삼성": ("11", "1168"),
    "서초": ("11", "1165"), "서초구": ("11", "1165"), "예술의전당": ("11", "1165"),
    "잠실": ("11", "1171"), "송파": ("11", "1171"), "송파구": ("11", "1171"), "올림픽공원": ("11", "1171"),
    "성수": ("11", "1120"), "성동구": ("11", "1120"),
    "이태원": ("11", "1117"), "한남": ("11", "1117"), "용산": ("11", "1117"), "용산구": ("11", "1117"),
    "건대": ("11", "1121"), "광진구": ("11", "1121"),
    "여의도": ("11", "1156"), "영등포": ("11", "1156"), "영등포구": ("11", "1156"),
    "광화문": ("11", "1111"), "신촌": ("11", "1141"), "서대문구": ("11", "1141"),
    "고척": ("11", "1153"), "구로구": ("11", "1153"),
}


def _kopis_get(path: str, params: dict | None = None):
    """KOPIS 호출. (XML 루트, None) 또는 (None, fail(...)) 를 돌려준다"""
    key = os.getenv("KOPIS_API_KEY")
    if not key:
        return None, fail("INVALID_KEY", "KOPIS_API_KEY가 없습니다. .env 를 확인하세요.")
    global _blocked_until
    if time.monotonic() < _blocked_until:                # 막힌 것을 확인했으면 잠시 부르지 않는다
        return None, fail("UPSTREAM_ERROR", BLOCKED_MSG)
    for attempt in range(KOPIS_RETRY + 1):               # 일시 장애는 잠깐 쉬고 한 번 더 부른다
        try:
            with _kopis_gate:                            # 동시에 2개까지, 최소 간격을 두고 부른다
                global _kopis_last
                with _rate_lock:                         # 간격 계산은 한 번에 하나씩 (두 요청이 같은 순간에 나가지 않게)
                    wait = _kopis_last + KOPIS_MIN_INTERVAL - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    _kopis_last = time.monotonic()
                res = requests.get(f"{KOPIS_BASE}/{path}", params={"service": key, **(params or {})},
                                   timeout=TIMEOUT)
            if res.status_code == 400 and b"Request Blocked" in res.content:
                # 몰아 부르면 순간적으로 거절한다 → 조금 더 길게 쉬고 다시 (계속 막히면 실패로 돌려준다)
                if attempt == KOPIS_RETRY:
                    _blocked_until = time.monotonic() + KOPIS_COOLDOWN
                    return None, fail("UPSTREAM_ERROR", BLOCKED_MSG)
                time.sleep(1.5 * (attempt + 1))
                if time.monotonic() < _blocked_until:    # 다른 요청이 이미 막힘을 확인했으면 기다리지 않는다
                    return None, fail("UPSTREAM_ERROR", BLOCKED_MSG)
                continue
            res.raise_for_status()
            root = ET.fromstring(res.content)
            break
        except (requests.RequestException, ET.ParseError):  # 오류 원문에는 키가 든 주소가 섞인다
            if attempt == KOPIS_RETRY:
                return None, fail("UPSTREAM_ERROR", "KOPIS API를 부르지 못했습니다.")
            time.sleep(0.5 * (attempt + 1))
    code = root.findtext("db/returncode")
    if code:                                            # KOPIS 는 오류도 200 + XML 로 준다
        msg = (root.findtext("db/errmsg") or "").upper()
        if code == "02" or "KEY" in msg:
            return None, fail("INVALID_KEY", "KOPIS_API_KEY가 등록되지 않았거나 유효하지 않습니다.")
        if code == "04" or "NODATA" in msg:              # 결과 없음 — 호출한 쪽이 NO_DATA/NOT_FOUND 로 바꾼다
            return None, fail("NO_DATA", "KOPIS 조회 결과가 없습니다.")
        return None, fail("UPSTREAM_ERROR", "KOPIS API가 오류를 돌려주었습니다.")
    return root, None


def _text(node, tag):
    """빈 문자열은 None 으로"""
    value = (node.findtext(tag) or "").strip()
    return value or None


# ── ③-1 F3002 후보 조회: KOPIS 공연목록 ──────────────────────
def search_performances(start_date: str | None = None, end_date: str | None = None,
                        genre: str = "대중음악", region: str | None = None,
                        keyword: str | None = None, rows: int = 20):
    """같은 조건의 목록은 DETAIL_TTL 동안 결과를 다시 쓴다 (KOPIS 호출 수를 줄여 차단을 피한다)."""
    key = repr((start_date or today_kst().isoformat(), end_date, genre, region, keyword, rows))
    hit = _list_cache.get(key)
    if hit and time.monotonic() - hit[0] < DETAIL_TTL:
        return hit[1]
    result = _search_performances(start_date, end_date, genre, region, keyword, rows)
    if result["ok"] or result["error"]["code"] == "NO_DATA":      # 다시 불러도 같은 결과만 저장
        _list_cache[key] = (time.monotonic(), result)
    return result


def _search_performances(start_date: str | None = None, end_date: str | None = None,
                         genre: str = "대중음악", region: str | None = None,
                         keyword: str | None = None, rows: int = 20):
    """관람 기간 · 장르 · 지역으로 후보 공연 목록을 얻는다.

    기본값: 시작일을 주지 않으면 오늘, 종료일을 주지 않으면 시작일 + 6일(1주).
    KOPIS 조회 기간 상한(31일)을 넘거나, 지역을 코드로 바꾸지 못해 넓게 조회했으면
    estimated=True 와 notes 로 요청과 실제 조회 기준이 다르다는 사실을 밝힌다.
    """
    notes, widened = [], False          # widened: 요청보다 넓게/다르게 조회했다
    start = parse_date(start_date) if start_date else today_kst()
    if start is None:
        return fail("BAD_ARGUMENT", "start_date는 YYYY-MM-DD 형식이어야 합니다.")
    if end_date:
        end = parse_date(end_date)
        if end is None:
            return fail("BAD_ARGUMENT", "end_date는 YYYY-MM-DD 형식이어야 합니다.")
    else:
        end = start + timedelta(days=6)
        notes.append(f"종료일을 지정하지 않아 {start.isoformat()} ~ {end.isoformat()} (1주)로 조회했습니다.")
    if end < start:
        return fail("BAD_ARGUMENT", "end_date가 start_date보다 빠릅니다.")
    if (end - start).days >= MAX_RANGE_DAYS:
        requested_end = end
        end = start + timedelta(days=MAX_RANGE_DAYS - 1)
        widened = True
        notes.append(f"조회 기간은 최대 {MAX_RANGE_DAYS}일이라 {requested_end.isoformat()} 대신 "
                     f"{end.isoformat()}까지만 조회했습니다.")
    if genre not in GENRES:
        return fail("BAD_ARGUMENT", f"genre는 {', '.join(GENRES)} 중 하나여야 합니다.")
    if not isinstance(rows, int) or not 1 <= rows <= 50:
        return fail("BAD_ARGUMENT", "rows는 1~50 사이 정수여야 합니다.")

    params = {"stdate": start.strftime("%Y%m%d"), "eddate": end.strftime("%Y%m%d"),
              "cpage": 1, "rows": rows, "shcate": GENRES[genre]}
    region = (region or "").strip() or None
    region_applied = None
    if region:
        if region in DISTRICTS:
            params["signgucode"], params["signgucodesub"] = DISTRICTS[region]
            region_applied = region
        elif region in SIDO:
            params["signgucode"] = SIDO[region]
            region_applied = region
        else:
            sido = next((s for s in SIDO if region.startswith(s)), None)
            if sido:
                params["signgucode"] = SIDO[sido]
                region_applied = sido
                widened = True
                notes.append(f"'{region}'을(를) 세부 지역 코드로 바꾸지 못해 '{sido}' 전체로 넓혀 조회했습니다.")
            else:
                widened = True
                notes.append(f"'{region}'을(를) 지역 코드로 바꾸지 못해 지역 조건 없이 조회했습니다.")
    if keyword:
        params["shprfnm"] = keyword.strip()

    root, err = _kopis_get("pblprfr", params)
    if err and err["error"]["code"] != "NO_DATA":
        return err
    if err:
        root = ET.fromstring("<dbs/>")
    items = []
    for db in root.findall("db"):
        if _text(db, "prfstate") == "공연완료":
            continue
        items.append({
            "perf_id": _text(db, "mt20id"),          # → get_performance_detail 의 입력
            "name": _text(db, "prfnm"),
            "period_from": _iso(_text(db, "prfpdfrom")),
            "period_to": _iso(_text(db, "prfpdto")),
            "venue_name": _text(db, "fcltynm"),       # → search_venue 의 입력
            "area": _text(db, "area"),
            "genre": _text(db, "genrenm"),
            "state": _text(db, "prfstate"),
            "poster": _text(db, "poster"),           # 화면에 보여 줄 포스터 이미지 주소
        })
    if not items:
        cond = f"{start.isoformat()}~{end.isoformat()} {region_applied or ''} {genre}".replace("  ", " ")
        return fail("NO_DATA", f"{cond} 조건에 맞는 공연이 없습니다.")
    return ok({
        "requested": {"start_date": start_date, "end_date": end_date, "genre": genre,
                      "region": region, "keyword": keyword},
        "queried": {"start_date": start.isoformat(), "end_date": end.isoformat(),
                    "genre": genre, "region": region_applied},
        "estimated": widened,
        "notes": notes,
        "performances": items,
    })


# ── ③-2 F3003 상세정보 조회: 러닝타임 · 가격 · 공연 시각 ──────
WEEKDAYS = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]


def parse_runtime(text: str | None) -> int | None:
    """'1시간 30분', '90분', '2시간 (인터미션 15분 포함)' → 분. 못 읽으면 None"""
    if not text:
        return None
    head = text.split("(")[0]
    h = re.search(r"(\d+)\s*시간", head)
    m = re.search(r"(\d+)\s*분", head)
    if not h and not m:
        return None
    total = (int(h.group(1)) * 60 if h else 0) + (int(m.group(1)) if m else 0)
    return total or None


def parse_prices(text: str | None) -> list[int] | None:
    """'R석 99,000원, S석 77,000원' → [77000, 99000], '무료' → [0]. 못 읽으면 None"""
    if not text:
        return None
    found = sorted({int(p.replace(",", "")) for p in re.findall(r"(\d[\d,]*)\s*원", text)})
    if found:
        return found
    return [0] if "무료" in text else None


def parse_schedule(text: str | None) -> dict | None:
    """'화요일 ~ 금요일(20:00), 토요일(15:00,19:00), HOL(15:00)'
       → {'화요일': ['20:00'], ..., '토요일': ['15:00', '19:00'], 'HOL': ['15:00']}
    한 덩어리라도 못 읽으면 지어내지 않고 None (원문은 따로 돌려준다)"""
    if not text:
        return None
    result: dict[str, list[str]] = {}
    for spec, times in re.findall(r"([^()]+?)\s*\(([^)]*)\)", text):
        spec = spec.strip(" ,")
        slots = re.findall(r"\d{1,2}:\d{2}", times)
        if not slots:
            return None
        slots = [s.zfill(5) for s in slots]
        if "~" in spec:
            a, b = (s.strip() for s in spec.split("~", 1))
            if a not in WEEKDAYS or b not in WEEKDAYS:
                return None
            i, j = WEEKDAYS.index(a), WEEKDAYS.index(b)
            days = [WEEKDAYS[k % 7] for k in range(i, i + (j - i) % 7 + 1)]
        elif spec in WEEKDAYS or spec == "HOL":
            days = [spec]
        else:
            return None
        for d in days:
            result.setdefault(d, [])
            result[d] = sorted(set(result[d]) | set(slots))
    return result or None


def get_performance_detail(perf_id: str):
    """공연 ID로 제약 판단에 필요한 러닝타임 · 가격 · 요일별 공연 시각을 조회한다.
    러닝타임이 비어 있으면 값을 지어내지 않고 NO_RUNTIME 으로 돌려준다.
    가격 · 공연 시각을 읽지 못하면 None 으로 두고 원문(raw)을 함께 준다.
    같은 공연은 DETAIL_TTL 동안 결과를 다시 쓴다 (KOPIS 호출 수를 줄여 차단을 피한다)."""
    perf_id = str(perf_id or "").strip()
    if not re.fullmatch(r"PF\d+", perf_id):
        return fail("BAD_ARGUMENT", "perf_id는 'PF'로 시작하는 KOPIS 공연 ID여야 합니다.")
    hit = _detail_cache.get(perf_id)
    if hit and time.monotonic() - hit[0] < DETAIL_TTL:
        return hit[1]
    result = _fetch_performance_detail(perf_id)
    if result["ok"] or result["error"]["code"] in ("NOT_FOUND", "NO_RUNTIME"):   # 다시 불러도 같은 결과만 저장
        _detail_cache[perf_id] = (time.monotonic(), result)
    return result


def _fetch_performance_detail(perf_id: str):
    root, err = _kopis_get(f"pblprfr/{perf_id}")
    if err and err["error"]["code"] == "NO_DATA":
        return fail("NOT_FOUND", f"공연 ID {perf_id}에 해당하는 공연이 없습니다.")
    if err:
        return err
    db = root.find("db")
    if db is None or not _text(db, "mt20id"):
        return fail("NOT_FOUND", f"공연 ID {perf_id}에 해당하는 공연이 없습니다.")
    name = _text(db, "prfnm")
    runtime = parse_runtime(_text(db, "prfruntime"))
    if runtime is None:
        return fail("NO_RUNTIME", f"'{name}'({perf_id})의 러닝타임 정보가 없어 판단에서 제외합니다.")
    price_raw, sched_raw = _text(db, "pcseguidance"), _text(db, "dtguidance")
    prices = parse_prices(price_raw)
    links = [{"name": _text(r, "relatenm"), "url": _text(r, "relateurl")}
             for r in db.findall("relates/relate") if _text(r, "relateurl")]
    return ok({
        "perf_id": perf_id,
        "name": name,
        "runtime_min": runtime,
        "min_price": prices[0] if prices else None,
        "max_price": prices[-1] if prices else None,
        "price_raw": price_raw,
        "schedule": parse_schedule(sched_raw),     # 요일별 시작 시각. 못 읽으면 None
        "schedule_raw": sched_raw,
        "period_from": _iso(_text(db, "prfpdfrom")),
        "period_to": _iso(_text(db, "prfpdto")),
        "venue_name": _text(db, "fcltynm"),
        "cast": _text(db, "prfcast"),
        "age": _text(db, "prfage"),
        "genre": _text(db, "genrenm"),
        "state": _text(db, "prfstate"),
        "poster": _text(db, "poster"),
        "booking_links": links,
    })


# ── ③-3 F3004 보조 정보 검색: 카카오 로컬 공연장 위치 ────────
KAKAO_BASE = "https://dapi.kakao.com/v2/local/search"


def _kakao_get(path: str, params: dict):
    key = os.getenv("KAKAO_REST_API_KEY")
    if not key:
        return None, fail("INVALID_KEY", "KAKAO_REST_API_KEY가 없습니다. .env 를 확인하세요.")
    try:
        res = requests.get(f"{KAKAO_BASE}/{path}", headers={"Authorization": f"KakaoAK {key}"},
                           params=params, timeout=TIMEOUT)
        if res.status_code in (401, 403):
            detail = res.text if res.status_code == 403 else ""
            if "disabled" in detail and "MAP" in detail:   # 키는 맞지만 앱에서 카카오맵을 켜지 않았다
                return None, fail("INVALID_KEY", "카카오 앱에서 카카오맵 사용 설정이 꺼져 있습니다. 콘솔에서 ON 으로 바꾸세요.")
            return None, fail("INVALID_KEY", "KAKAO_REST_API_KEY가 유효하지 않거나 권한이 없습니다.")
        res.raise_for_status()
        return res.json(), None
    except (requests.RequestException, ValueError):
        return None, fail("UPSTREAM_ERROR", "카카오 로컬 API를 부르지 못했습니다.")


def _norm(name) -> str:
    return re.sub(r"[\s\W_]", "", (name or "")).lower()


def search_venue(venue_name: str):
    """공연장 이름으로 주소 · 지도 링크 · 가장 가까운 지하철역을 찾는다.
    막차 시각은 이 API 로 알 수 없으므로 지어내지 않는다."""
    venue_name = (venue_name or "").strip()
    if not venue_name:
        return fail("BAD_ARGUMENT", "venue_name은 필수입니다.")
    query = re.sub(r"\s*[\(\[].*?[\)\]]", "", venue_name).strip() or venue_name  # '(구. 악스코리아)' 같은 꼬리 제거
    body, err = _kakao_get("keyword.json", {"query": query, "size": 5})
    if err:
        return err
    docs = body.get("documents") or []
    if not docs:
        return fail("NO_RESULT", f"'{venue_name}' 위치를 찾지 못했습니다.")
    place = docs[0]
    station = None
    if place.get("x") and place.get("y"):
        sub, err = _kakao_get("category.json", {"category_group_code": "SW8", "x": place["x"],
                                                "y": place["y"], "radius": 2000, "sort": "distance",
                                                "size": 1})
        if not err and (sub.get("documents") or []):
            s = sub["documents"][0]
            dist = int(s["distance"]) if str(s.get("distance", "")).isdigit() else None
            station = {"name": s.get("place_name"), "distance_m": dist,
                       "walk_min": round(dist / 67) if dist is not None else None}  # 도보 분속 67m 가정
    return ok({
        "query": query,
        "venue": {
            "name": place.get("place_name"),
            "address": place.get("road_address_name") or place.get("address_name") or None,
            "phone": place.get("phone") or None,
            "url": place.get("place_url") or None,
        },
        # 검색 1순위가 다른 이름이면(예: 아스트라홀 → 아스트라 라이브스튜디오) 같은 곳인지 확신할 수 없다
        "name_matches": _norm(query) in _norm(place.get("place_name")) or _norm(place.get("place_name")) in _norm(query),
        "nearest_station": station,          # 반경 2km 안에 없거나 조회 실패면 None
        "note": "막차 시각은 이 API로 확인할 수 없습니다.",
    })


# ── ④ 등록: 이름으로 찾는 Tool 목록 (F3001) ──────────────────
TOOLS = {t.name: t for t in [
    Tool(name="search_performances",
         description=("사용자가 볼 공연을 아직 정하지 않았을 때, 관람 기간·장르·지역에 맞는 후보 공연 "
                      "목록(공연 ID·공연명·기간·공연장)을 얻으려고 부른다. 기간을 모르면 비워 두면 오늘부터 1주로 조회한다."),
         parameters={"type": "object",
                     "properties": {
                         "start_date": {"type": "string", "description": "관람 기간 시작 YYYY-MM-DD. 생략하면 오늘"},
                         "end_date": {"type": "string", "description": "관람 기간 끝 YYYY-MM-DD. 생략하면 시작일+6일, 최대 31일"},
                         "genre": {"type": "string", "enum": list(GENRES), "description": "장르 (기본 대중음악)"},
                         "region": {"type": "string", "description": "지역 (예: 홍대, 대학로, 서울, 부산)"},
                         "keyword": {"type": "string", "description": "공연명에 들어갈 단어 (예: 아티스트 이름)"},
                         "rows": {"type": "integer", "minimum": 1, "maximum": 50, "description": "가져올 후보 수 (기본 20)"}},
                     "required": []},
         func=search_performances,
         source="KOPIS 공연예술통합전산망 오픈API (공연목록)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NO_DATA", "UPSTREAM_ERROR"]),
    Tool(name="get_performance_detail",
         description=("시간 제약(몇 시 전에 끝나야 함)이나 예산을 따지려고 공연의 러닝타임·가격·요일별 시작 시각이 "
                      "필요하거나, 출연진·관람 연령·예매처를 알려 줘야 할 때 부른다. search_performances 가 준 perf_id 를 넣는다."),
         parameters={"type": "object",
                     "properties": {"perf_id": {"type": "string", "description": "KOPIS 공연 ID (예: PF132236)"}},
                     "required": ["perf_id"]},
         func=get_performance_detail,
         source="KOPIS 공연예술통합전산망 오픈API (공연상세)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NOT_FOUND", "NO_RUNTIME", "UPSTREAM_ERROR"]),
    Tool(name="search_venue",
         description=("추천할 공연의 공연장 주소·지도 링크와 가장 가까운 지하철역(거리·도보 시간)을 함께 알려 줘야 할 때 부른다. "
                      "공연 정보나 막차 시각은 알 수 없다."),
         parameters={"type": "object",
                     "properties": {"venue_name": {"type": "string", "description": "공연장 이름 (공연 목록·상세의 venue_name)"}},
                     "required": ["venue_name"]},
         func=search_venue,
         source="카카오 로컬 API (키워드 검색 · 카테고리 검색)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NO_RESULT", "UPSTREAM_ERROR"]),
]}


def catalog():
    """Agent 에게 넘기는 것은 이름 · 설명 · 입력 규격뿐"""
    return [{"name": t.name, "description": t.description,
             "parameters": t.parameters} for t in TOOLS.values()]


def run_tool(name: str, **kwargs):
    """이름으로 Tool 을 실행한다. 없는 이름도 실패 응답으로 돌려준다"""
    tool = TOOLS.get(name)
    if tool is None:
        return fail("BAD_ARGUMENT", f"등록되지 않은 Tool입니다: {name}")
    return tool.run(**kwargs)


if __name__ == "__main__":
    import json

    for c in catalog():                           # 등록한 목록 — Tool 정의서와 대조한다
        print("[Tool]", c["name"], "—", c["description"])
        print("       입력:", json.dumps(c["parameters"]["properties"], ensure_ascii=False))

    def trial(label, name, **args):
        r = run_tool(name, **args)
        shown = r["data"] if r["ok"] else r["error"]
        print(f"  {r['ok']!s:<5} {label:<14} →", json.dumps(shown, ensure_ascii=False)[:300])
        return r

    def no_key(label, name, key_name, **args):    # 키 없음: 잠깐 비우고 부른다
        saved = os.environ.pop(key_name, None)
        try:
            return trial(label, name, **args)
        finally:
            if saved is not None:
                os.environ[key_name] = saved

    # ── F3002 후보 조회 ──
    print("\n[F3002] search_performances")
    r = trial("정상(홍대)", "search_performances", region="홍대", rows=3)
    trial("빈 입력→기본값", "search_performances", start_date="", rows=3)   # 입력이 모두 선택이라 비면 기본값(오늘부터 1주)
    no_key("키 없음", "search_performances", "KOPIS_API_KEY", region="홍대")
    trial("기준 다름(지역)", "search_performances", region="서울 어딘가", rows=3)
    trial("기준 다름(기간)", "search_performances", start_date=today_kst().isoformat(),
          end_date=(today_kst() + timedelta(days=60)).isoformat(), rows=3)
    trial("형식 틀림", "search_performances", start_date="이번주")

    first = r["data"]["performances"][0] if r["ok"] else {}
    # ── F3003 상세정보 조회 — 목록이 준 perf_id 를 그대로 넘긴다 ──
    print("\n[F3003] get_performance_detail")
    if first:
        trial("정상(목록 1번)", "get_performance_detail", perf_id=first["perf_id"])
    trial("빈 입력", "get_performance_detail", perf_id="")
    no_key("키 없음", "get_performance_detail", "KOPIS_API_KEY", perf_id=first.get("perf_id", "PF000000"))
    trial("없는 공연 ID", "get_performance_detail", perf_id="PF999999999")

    # ── F3004 보조 정보 검색 — 목록이 준 공연장 이름을 그대로 넘긴다 ──
    print("\n[F3004] search_venue")
    trial("정상(목록 1번)", "search_venue", venue_name=first.get("venue_name") or "롤링홀")
    trial("빈 입력", "search_venue", venue_name="")
    no_key("키 없음", "search_venue", "KAKAO_REST_API_KEY", venue_name="롤링홀")
    trial("결과 없음", "search_venue", venue_name="zzqxwv없는공연장")
