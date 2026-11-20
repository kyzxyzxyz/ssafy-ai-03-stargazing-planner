"""Stargazing Planner — 외부 API Tool (F3001 ~ F3004)

Tool 세 개 (모두 외부 API 툴, 필수):
    search_sites        F3002  후보 조회      카카오 로컬 — 출발지 위치, 주변 천문대 · 별 관측지
    get_dark_window     F3003  상세정보 조회  한국천문연구원 출몰시각 — 일몰 · 천문박명 · 월출 · 월몰
    get_sky_forecast    F3004  보조 정보 검색 기상청 단기예보 — 시간대별 하늘 상태 · 강수확률
    get_astro_events    (추가) 보조 정보   한국천문연구원 천문현상 — 그날 밤 볼거리 (판단에는 안 씀)
    · get_dark_window 는 천문연 월령도 함께 조회한다 (달이 얼마나 밝은지)

지킬 약속
    · 성공도 실패도 ok() · fail() 로 돌려준다. 예외를 밖으로 던지지 않는다
    · 응답 원본을 통째로 넘기지 않는다. 판단에 쓸 값만 뽑는다
    · 비어 있는 값은 "" 나 0 으로 채우지 않는다 (None 으로 두거나 실패 코드로 구분)
    · API 키는 .env 에서 읽는다. 코드에 적지 않는다 (NF3001)
    · 외부 API 를 몰아 부르지 않는다: 호출 간격을 두고, 같은 조회 결과는 다시 쓴다

실행:
    python tools.py      → Tool 목록과 정상 · 실패 결과를 찍는다
"""
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

KST = timezone(timedelta(hours=9))
TIMEOUT = 10


# ── ① 약속: 성공도 실패도 같은 모양 ──────────────────────────
def ok(data):
    return {"ok": True, "data": data}


def fail(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


# 실패 코드
#   BAD_ARGUMENT    입력이 규격과 다르다 (빈 값 · 형식 틀림 · 모르는 인자)
#   INVALID_KEY     키가 없거나 틀렸다 · 아직 등록되지 않았다   → 재시도 · 재계획 무의미, 바로 안내
#   NOT_FOUND       출발지 위치를 찾지 못했다
#   NO_RESULT       반경 안에 관측지가 없다                      → 재계획 대상 (반경 넓히기)
#   NO_DATA         그 날짜의 천문 · 예보 자료가 없다 (예보 범위 밖 등)
#   NO_TIME         천문박명 시각이 비어 있어 어두운 시간을 정할 수 없다 → 판단하지 않고 제외
#   UPSTREAM_ERROR  외부 API 가 응답하지 않았다 (시간 초과 · 서버 오류 · 호출 제한)
FAIL_CODES = ["BAD_ARGUMENT", "INVALID_KEY", "NOT_FOUND", "NO_RESULT", "NO_DATA", "NO_TIME", "UPSTREAM_ERROR"]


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
def now_kst() -> datetime:
    return datetime.now(KST).replace(tzinfo=None)


def today_kst() -> date:
    return now_kst().date()


def parse_date(value) -> date | None:
    """'2026-11-21' / '20261121' / '2026.11.21' 만 받는다. 그 밖은 None"""
    if isinstance(value, date):
        return value
    value = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def parse_hhmm(value) -> str | None:
    """'1752' · '17:52' · ' 0601 ' → 'HH:MM'. '----', '', '--:--' 처럼 사건이 없으면 None"""
    s = str(value or "").strip().replace(":", "")
    if len(s) == 4 and s.isdigit() and int(s[:2]) < 24 and int(s[2:]) < 60:
        return f"{s[:2]}:{s[2:]}"
    return None


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class Throttle:
    """외부 API 별 호출 간격. 동시에 불러도 간격 계산은 한 번에 하나씩 한다"""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            gap = self._last + self.min_interval - time.monotonic()
            if gap > 0:
                time.sleep(gap)
            self._last = time.monotonic()


class TTLCache:
    def __init__(self, ttl: float):
        self.ttl, self._d = ttl, {}

    def get(self, key):
        hit = self._d.get(key)
        return hit[1] if hit and time.monotonic() - hit[0] < self.ttl else None

    def put(self, key, value):
        self._d[key] = (time.monotonic(), value)
        return value

    def clear(self):
        self._d.clear()


# ── ③-1 F3002 후보 조회: 카카오 로컬 — 출발지와 주변 관측지 ───
KAKAO_BASE = "https://dapi.kakao.com/v2/local/search"
kakao_throttle = Throttle(0.15)
# 관측지 후보: 카카오맵이 업종을 '천문대'로 분류한 곳 (여행 > 관광,명소 > 천문대).
# '천문대'로 키워드 검색하면 이름에 천문대가 없어도 그렇게 분류된 곳(예: 아이우주교실)이 함께 나오고,
# 이름만 같은 곳('천문대유통' 마트, '천문대식당')은 분류가 달라 빠진다. 이름 · 업종 목록을 따로 두지 않는다.
SITE_QUERY = "천문대"
SITE_CATEGORY = "천문대"                       # 카카오 분류(category_name)의 마지막 단계
DEFAULT_MAX_KM = 100                          # 반경을 말하지 않았을 때 (약 2시간 거리)
_site_cache = TTLCache(3600)


def _kakao_get(path: str, params: dict):
    key = os.getenv("KAKAO_REST_API_KEY")
    if not key:
        return None, fail("INVALID_KEY", "KAKAO_REST_API_KEY가 없습니다. .env 를 확인하세요.")
    try:
        kakao_throttle.wait()
        res = requests.get(f"{KAKAO_BASE}/{path}", headers={"Authorization": f"KakaoAK {key}"},
                           params=params, timeout=TIMEOUT)
        if res.status_code in (401, 403):
            if "disabled" in res.text and "MAP" in res.text:
                return None, fail("INVALID_KEY", "카카오 앱에서 카카오맵 사용 설정이 꺼져 있습니다. 콘솔에서 ON 으로 바꾸세요.")
            return None, fail("INVALID_KEY", "KAKAO_REST_API_KEY가 유효하지 않거나 권한이 없습니다.")
        if res.status_code == 429:
            return None, fail("UPSTREAM_ERROR", "카카오 로컬 API 호출 한도를 넘었습니다. 잠시 후 다시 시도하세요.")
        res.raise_for_status()
        return res.json(), None
    except (requests.RequestException, ValueError):
        return None, fail("UPSTREAM_ERROR", "카카오 로컬 API를 부르지 못했습니다.")


def _geocode(origin: str):
    body, err = _kakao_get("keyword.json", {"query": origin, "size": 1})
    if err:
        return None, err
    docs = body.get("documents") or []
    if not docs:
        return None, fail("NOT_FOUND", f"'{origin}' 위치를 찾지 못했습니다. 역 이름이나 동 이름으로 말씀해 주세요.")
    d = docs[0]
    return {"query": origin, "name": d.get("place_name"), "address": d.get("road_address_name") or d.get("address_name") or None,
            "lat": float(d["y"]), "lon": float(d["x"])}, None


def search_sites(origin: str, max_km: float | None = None, rows: int = 8):
    """출발지에서 반경 max_km 안의 천문대 · 별 관측지를 가까운 순으로 찾는다.
    반경을 말하지 않으면 DEFAULT_MAX_KM. 출발지를 다른 이름으로 찾았으면 그 사실을 notes 에 밝힌다."""
    origin = (origin or "").strip()
    if not origin:
        return fail("BAD_ARGUMENT", "origin(출발지)은 필수입니다.")
    notes = []
    if max_km is None:
        max_km = DEFAULT_MAX_KM
        notes.append(f"반경을 말하지 않아 출발지에서 직선 {DEFAULT_MAX_KM}km 안을 찾았습니다.")
    if not isinstance(max_km, (int, float)) or not 1 <= max_km <= 400:
        return fail("BAD_ARGUMENT", "max_km는 1~400 사이 숫자여야 합니다.")
    if not isinstance(rows, int) or not 1 <= rows <= 15:
        return fail("BAD_ARGUMENT", "rows는 1~15 사이 정수여야 합니다.")
    key = (origin, max_km, rows)
    if (hit := _site_cache.get(key)) is not None:
        return hit
    o, err = _geocode(origin)
    if err:
        return err
    if o["name"] and origin.replace(" ", "") not in o["name"].replace(" ", ""):
        notes.append(f"'{origin}'을(를) '{o['name']}' 위치로 보고 거리를 계산했습니다.")
    sites, err = _sites_near(o["lat"], o["lon"], max_km)
    if err:
        return err
    if not sites:
        return fail("NO_RESULT", f"'{origin}'에서 {max_km:g}km 안에 천문대 · 별 관측지를 찾지 못했습니다.")
    return _site_cache.put(key, ok({"origin": o, "max_km": max_km, "notes": notes, "sites": sites[:rows],
                                    "note": "직선거리입니다. 실제 이동 거리 · 시간은 더 깁니다.",
                                    "source": "카카오맵 업종 분류 '천문대'"}))


def _sites_near(lat: float, lon: float, max_km: float):
    """좌표에서 max_km 안에서 카카오가 '천문대'로 분류한 곳 (가까운 순).
    기준 좌표를 주고 거리순으로 받으며, 반경 밖이 나오면 다음 쪽은 더 멀어 부르지 않는다 (쪽당 15건, 최대 3쪽)."""
    sites, seen = [], set()
    for page in (1, 2, 3):
        body, err = _kakao_get("keyword.json", {"query": SITE_QUERY, "page": page, "size": 15,
                                                "x": lon, "y": lat, "sort": "distance"})
        if err:
            return None, err
        far = False
        for d in body.get("documents") or []:
            if not d.get("x"):
                continue
            slat, slon = float(d["y"]), float(d["x"])
            km = haversine_km(lat, lon, slat, slon)
            if km > max_km:
                far = True
                continue
            category = d.get("category_name") or ""
            if d.get("id") in seen or category.split(" > ")[-1].strip() != SITE_CATEGORY:
                continue                                   # 카카오 분류가 천문대가 아닌 곳 (마트 · 식당 · 주차장 등)
            seen.add(d.get("id"))
            sites.append({"site_id": d.get("id"), "name": d.get("place_name"),
                          "address": d.get("road_address_name") or d.get("address_name") or None,
                          "lat": slat, "lon": slon, "distance_km": round(km, 1),
                          "category": category, "url": d.get("place_url") or None})
        if far or (body.get("meta") or {}).get("is_end", True):
            break
    sites.sort(key=lambda x: x["distance_km"])
    return sites, None


def sites_near(lat: float, lon: float, max_km: float = DEFAULT_MAX_KM, rows: int = 12):
    """홈 지도용: 좌표(현재 위치 등) 주변 관측지. 결과는 1시간 재사용"""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    if not 1 <= max_km <= 400 or not 1 <= rows <= 30:
        return fail("BAD_ARGUMENT", "max_km는 1~400, rows는 1~30 이어야 합니다.")
    key = ("near", round(lat, 3), round(lon, 3), max_km, rows)
    if (hit := _site_cache.get(key)) is not None:
        return hit
    sites, err = _sites_near(lat, lon, max_km)
    if err:
        return err
    return _site_cache.put(key, ok({"center": {"lat": lat, "lon": lon}, "max_km": max_km, "sites": sites[:rows]}))


# ── 공공데이터포털 공통 (천문연 · 기상청) ────────────────────────
DATA_GO_KR = "http://apis.data.go.kr"
datagokr_throttle = Throttle(0.22)          # 초당 한도는 공시되지 않음. 약관상 '성능 저하를 주는 이용'은 제한될 수 있어 초당 5회 이하로 둔다 (타이머 오차 여유 0.02초)
DAILY_LIMIT_DEFAULT = 1000                  # 서비스별 하루 호출 상한. 실제 트래픽은 마이페이지 > 개발계정에서 보고 .env 로 맞춘다


class DailyBudget:
    """서비스별 하루(KST) 호출 수를 파일에 남겨, 서버를 다시 켜도 이어서 센다.
    상한에 닿거나 포털이 한도 초과(22)를 돌려주면 그날은 더 부르지 않는다 — 한도 초과 상태에서 계속 두드리지 않기 위해."""

    def __init__(self, path: Path, limit: int):
        self.path, self.limit = Path(path), limit
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if d.get("date") == today_kst().isoformat() else {"date": today_kst().isoformat(), "calls": {}}

    def _save(self, d: dict):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def take(self, service: str) -> bool:
        """한 번 부를 몫을 가져간다. 상한이면 False"""
        with self._lock:
            d = self._load()
            n = d["calls"].get(service, 0)
            if n >= self.limit:
                return False
            d["calls"][service] = n + 1
            self._save(d)
            return True

    def exhaust(self, service: str):
        with self._lock:
            d = self._load()
            d["calls"][service] = max(self.limit, d["calls"].get(service, 0))
            self._save(d)

    def usage(self) -> dict:
        with self._lock:
            d = self._load()
        return {"date": d["date"], "limit": self.limit, "calls": d["calls"]}


datagokr_budget = DailyBudget(Path(__file__).parent / "data" / "api_usage.json",
                              int(os.getenv("DATA_GO_KR_DAILY_LIMIT") or DAILY_LIMIT_DEFAULT))


DATAGOKR_RETRY = (1.0, 2.0)                   # 일시 오류일 때 쉬고 다시 부르는 간격(초) → 최대 2번 더
DATAGOKR_TRANSIENT = ("01", "04", "05")       # 01 어플리케이션 에러 · 04 HTTP 에러 · 05 서비스 시간 초과 (포털 쪽 일시 장애)


def _portal_error(text: str):
    """포털 공통 오류(OpenAPI_ServiceResponse)면 (코드, 이름). XML 로도 JSON 으로도 온다. 아니면 None"""
    if "returnReasonCode" not in text and "OpenAPI_ServiceResponse" not in text:
        return None
    code = re.search(r'returnReasonCode"?\s*[:>]\s*"?(\d+)', text)
    name = re.search(r'errMsg"?\s*[:>]\s*"?([A-Z_]+)', text)
    return (code.group(1) if code else ""), (name.group(1) if name else "")


def _datagokr_get(url: str, params: dict):
    """공공데이터포털 호출. (JSON body, None) 또는 (None, fail(...))
    키 오류 · 한도 초과 · 포털 장애는 OpenAPI_ServiceResponse 로 온다 (XML, 때로는 JSON · HTTP 500).
    일시 장애(01 · 04 · 05)와 연결 오류는 1초 · 2초 쉬고 다시 부른다. 키 오류 · 한도 초과는 다시 부르지 않는다."""
    key = (os.getenv("DATA_GO_KR_API_KEY") or "").strip()
    if not key:
        return None, fail("INVALID_KEY", "DATA_GO_KR_API_KEY가 없습니다. 공공데이터포털 인증키를 .env 에 넣으세요.")
    if "%" in key:                  # 이미 인코딩된(Encoding) 키면 되돌린다. requests 가 다시 인코딩한다
        key = unquote(key)
    service = url.rstrip("/").split("/")[-2]
    last = fail("UPSTREAM_ERROR", "공공데이터포털 API를 부르지 못했습니다.")
    for attempt in range(len(DATAGOKR_RETRY) + 1):
        if attempt:
            time.sleep(DATAGOKR_RETRY[attempt - 1])
        if not datagokr_budget.take(service):
            return None, fail("QUOTA_EXCEEDED", f"오늘 {service} 호출이 상한({datagokr_budget.limit}회)에 닿아 더 부르지 않습니다. "
                                                "내일 다시 시도하세요.")
        try:
            datagokr_throttle.wait()
            res = requests.get(url, params={"serviceKey": key, **params}, timeout=TIMEOUT)
        except requests.RequestException:
            continue                                        # 연결 오류 · 시간 초과 → 다시
        err = _portal_error(res.text)
        if err:
            code, name = err
            if code in ("30", "31", "20", "32"):            # 등록되지 않은 키 · 기한 만료 · 접근 거부 · 미등록 IP
                return None, fail("INVALID_KEY", "공공데이터포털 인증키가 아직 등록되지 않았거나 이 서비스에 활용 신청되지 않았습니다."
                                                 " (승인 직후라면 1~2시간 뒤 다시 시도하세요)")
            if code == "22":                                # 일일 호출 한도 초과 → 오늘은 이 서비스를 더 부르지 않는다
                datagokr_budget.exhaust(service)
                return None, fail("QUOTA_EXCEEDED", "공공데이터포털 일일 호출 한도를 넘었습니다. 내일 다시 시도하세요.")
            last = fail("UPSTREAM_ERROR", f"공공데이터포털이 오류를 돌려주었습니다 (코드 {code or '알 수 없음'}{' ' + name if name else ''}).")
            if code in DATAGOKR_TRANSIENT or not code:
                continue                                    # 포털 쪽 일시 장애 → 다시
            return None, last
        try:
            res.raise_for_status()
            return res.json(), None
        except (requests.RequestException, ValueError):
            continue
    return None, last


def _items(body: dict) -> list:
    """공공데이터포털 JSON 의 response.body.items.item 을 늘 list 로"""
    items = (((body or {}).get("response") or {}).get("body") or {}).get("items") or {}
    if isinstance(items, str):          # 결과가 없으면 "" 로 오기도 한다
        return []
    item = items.get("item") if isinstance(items, dict) else None
    if item is None:
        return []
    return item if isinstance(item, list) else [item]


def _result_code(body: dict) -> str | None:
    return (((body or {}).get("response") or {}).get("header") or {}).get("resultCode")


# ── ③-2 F3003 상세정보: 천문연 출몰시각 — 어두운 시간의 재료 ───
RISESET_URL = f"{DATA_GO_KR}/B090041/openapi/service/RiseSetInfoService/getLCRiseSetInfo"
_riseset_cache = TTLCache(24 * 3600)
COORD_ROUND = 0.25          # 가까운 관측지끼리는 같은 천문 계산 결과를 쓴다 (약 25km, 시각 차이 1분 안팎)

# 응답 필드 이름 → 우리 이름 (실제 응답으로 확인 후 고정. 다르면 여기만 고친다)
RISESET_FIELDS = {"sunset": "sunset", "astro_dusk": "aste", "astro_dawn": "astm",
                  "moonrise": "moonrise", "moonset": "moonset"}


def _riseset_one(lat: float, lon: float, d: date):
    key = (round(lat / COORD_ROUND) * COORD_ROUND, round(lon / COORD_ROUND) * COORD_ROUND, d.isoformat())
    if (hit := _riseset_cache.get(key)) is not None:
        return hit, None
    body, err = _datagokr_get(RISESET_URL, {"locdate": d.strftime("%Y%m%d"), "longitude": f"{key[1]:.2f}",
                                            "latitude": f"{key[0]:.2f}", "dnYn": "Y", "_type": "json"})
    if err:
        return None, err
    items = _items(body)
    if not items:
        return None, fail("NO_DATA", f"{d.isoformat()} 출몰시각 자료가 없습니다.")
    it = items[0]
    out = {ours: parse_hhmm(it.get(theirs)) for ours, theirs in RISESET_FIELDS.items()}
    out["basis"] = (str(it.get("location") or "").strip() or None)   # 천문연은 가장 가까운 기준 지점 값으로 계산해 준다
    return _riseset_cache.put(key, out), None


LUNPH_URL = f"{DATA_GO_KR}/B090041/openapi/service/LunPhInfoService/getLunPhInfo"
_lunage_cache = TTLCache(24 * 3600)


def _lunage(d: date):
    """그날의 월령(0 삭 ~ 약 15 보름 ~ 29.5). 실패하면 (None, fail)"""
    if (hit := _lunage_cache.get(d.isoformat())) is not None:
        return hit, None
    body, err = _datagokr_get(LUNPH_URL, {"solYear": d.year, "solMonth": f"{d.month:02d}", "solDay": f"{d.day:02d}", "_type": "json"})
    if err:
        return None, err
    items = _items(body)
    try:
        age = float(items[0]["lunAge"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None, fail("NO_DATA", f"{d.isoformat()} 월령 자료가 없습니다.")
    return _lunage_cache.put(d.isoformat(), age), None


SYNODIC = 29.530589          # 삭망월(일)


def moon_phase(age: float) -> dict:
    """월령 → 위상 이름 · 밝은 부분 비율 · 차오르는지. 비율은 (1 − cos(2π·월령/삭망월)) / 2"""
    a = age % SYNODIC
    lit = (1 - math.cos(2 * math.pi * a / SYNODIC)) / 2
    q = SYNODIC / 4
    for upto, name in ((1.5, "삭(신월)"), (q - 1, "초승달"), (q + 1, "상현달"), (2 * q - 1, "차오르는 달"),
                       (2 * q + 1, "보름달"), (3 * q - 1, "기우는 달"), (3 * q + 1, "하현달"), (SYNODIC - 1.5, "그믐달"),
                       (SYNODIC + 1, "삭(신월)")):
        if a < upto:
            break
    return {"age": round(a, 1), "name": name, "illumination": round(lit, 2), "waxing": a < SYNODIC / 2}


def get_dark_window(lat: float, lon: float, night: str):
    """관측 위치 · 날짜의 일몰, 저녁 천문박명 끝, 다음 날 새벽 천문박명 시작, 월출 · 월몰을 조회한다.
    천문박명 시각이 비어 있으면 값을 지어내지 않고 NO_TIME."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    d = parse_date(night)
    if d is None:
        return fail("BAD_ARGUMENT", "night는 YYYY-MM-DD 형식이어야 합니다.")
    today, nxt = _riseset_one(lat, lon, d)
    if nxt is not None:
        return nxt
    tomorrow, err = _riseset_one(lat, lon, d + timedelta(days=1))
    if err:
        return err
    if not today["astro_dusk"] or not tomorrow["astro_dawn"]:
        return fail("NO_TIME", f"{d.isoformat()} 천문박명 시각이 비어 있어 어두운 시간을 정할 수 없습니다.")
    age, age_err = _lunage(d)                    # 월령은 달이 얼마나 밝은지 — 못 받으면 None (판단은 보수적으로)
    notes = [] if age is not None else ["월령을 확인하지 못해 달이 떠 있는 시간은 모두 관측에 방해된다고 봅니다."]
    return ok({"date": d.isoformat(), "basis": today.get("basis"), "sunset": today["sunset"],
               "astro_dusk": today["astro_dusk"], "astro_dawn_next": tomorrow["astro_dawn"],
               "moon": {"rise": today["moonrise"], "set": today["moonset"],
                        "rise_next": tomorrow["moonrise"], "set_next": tomorrow["moonset"], "age": age},
               "notes": notes,
               "note": "천문박명: 해가 지평선 아래 18° — 이때부터 하늘이 완전히 어둡다. 천문연은 가장 가까운 기준 지점(basis) 값으로 계산한다."})


# ── ③-3 F3004 보조 정보: 기상청 단기예보 — 시간대별 하늘 상태 ──
VILAGE_URL = f"{DATA_GO_KR}/1360000/VilageFcstInfoService_2.0/getVilageFcst"
_fcst_cache = TTLCache(3 * 3600)      # 키에 발표 시각이 들어 있어 새 발표가 나오면 자연히 새로 부른다
SKY_LABEL = {"1": "맑음", "3": "구름많음", "4": "흐림"}
BASE_HOURS = (2, 5, 8, 11, 14, 17, 20, 23)      # 단기예보 발표 시각 (발표 뒤 약 10분부터 조회 가능)


def latlon_to_grid(lat: float, lon: float) -> tuple[int, int]:
    """위경도 → 기상청 격자 (Lambert Conformal Conic, 기상청 공개 변환식)"""
    re_, grid = 6371.00877, 5.0
    slat1, slat2, olon, olat, xo, yo = 30.0, 60.0, 126.0, 38.0, 43, 136
    deg = math.pi / 180.0
    re = re_ / grid
    s1, s2, ol, oa = slat1 * deg, slat2 * deg, olon * deg, olat * deg
    sn = math.log(math.cos(s1) / math.cos(s2)) / math.log(math.tan(math.pi * 0.25 + s2 * 0.5) / math.tan(math.pi * 0.25 + s1 * 0.5))
    sf = math.tan(math.pi * 0.25 + s1 * 0.5) ** sn * math.cos(s1) / sn
    ro = re * sf / math.tan(math.pi * 0.25 + oa * 0.5) ** sn
    ra = re * sf / math.tan(math.pi * 0.25 + lat * deg * 0.5) ** sn
    theta = lon * deg - ol
    theta = (theta + 2 * math.pi) % (2 * math.pi)
    if theta > math.pi:
        theta -= 2 * math.pi
    theta *= sn
    return int(ra * math.sin(theta) + xo + 0.5), int(ro - ra * math.cos(theta) + yo + 0.5)


def latest_base(now: datetime) -> tuple[str, str]:
    """지금 조회할 수 있는 가장 최근 발표의 base_date, base_time"""
    t = now - timedelta(minutes=10)
    for h in reversed(BASE_HOURS):
        if t.hour >= h:
            return t.strftime("%Y%m%d"), f"{h:02d}00"
    y = t - timedelta(days=1)
    return y.strftime("%Y%m%d"), "2300"


ULTRA_URL = f"{DATA_GO_KR}/1360000/VilageFcstInfoService_2.0/getUltraSrtFcst"
_ultra_cache = TTLCache(30 * 60)      # 초단기예보는 매시 30분 발표 → 30분 재사용
ULTRA_HOURS = 6                        # 초단기예보는 발표 뒤 6시간까지
FCST_KEYS = ("SKY", "PTY", "POP", "TMP", "WSD", "REH")


def ultra_base(now: datetime) -> tuple[str, str]:
    """지금 조회할 수 있는 가장 최근 초단기예보 발표 (매시 30분 발표, 약 45분부터 조회 가능)"""
    t = now - timedelta(minutes=45)
    return t.strftime("%Y%m%d"), t.strftime("%H30")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ultra_rows(nx: int, ny: int):
    """초단기예보 행 (실패하면 None — 단기예보로 충분하므로 실패로 돌리지 않는다)"""
    base_date, base_time = ultra_base(now_kst())
    key = (nx, ny, base_date, base_time)
    rows = _ultra_cache.get(key)
    if rows is None:
        body, err = _datagokr_get(ULTRA_URL, {"pageNo": 1, "numOfRows": 200, "dataType": "JSON",
                                              "base_date": base_date, "base_time": base_time, "nx": nx, "ny": ny})
        if err or _result_code(body) not in (None, "00"):
            return None
        rows = _ultra_cache.put(key, _items(body))
    return rows


def get_sky_forecast(lat: float, lon: float, night: str):
    """관측 날짜 저녁 18시부터 다음 날 06시까지 시간대별 하늘 상태(SKY) · 강수형태(PTY) · 강수확률(POP)과
    기온(TMP) · 풍속(WSD) · 습도(REH). 6시간 안의 시간은 더 정확한 초단기예보로 바꾼다.
    단기예보 범위(발표 뒤 약 3일)를 벗어나면 지어내지 않고 NO_DATA."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    d = parse_date(night)
    if d is None:
        return fail("BAD_ARGUMENT", "night는 YYYY-MM-DD 형식이어야 합니다.")
    nx, ny = latlon_to_grid(lat, lon)
    now = now_kst()
    base_date, base_time = latest_base(now)
    key = (nx, ny, base_date, base_time)
    rows = _fcst_cache.get(key)
    if rows is None:
        body, err = _datagokr_get(VILAGE_URL, {"pageNo": 1, "numOfRows": 1500, "dataType": "JSON",
                                               "base_date": base_date, "base_time": base_time, "nx": nx, "ny": ny})
        if err:
            return err
        if _result_code(body) not in (None, "00"):
            return fail("NO_DATA" if _result_code(body) == "03" else "UPSTREAM_ERROR",
                        f"기상청 단기예보 결과 코드 {_result_code(body)}")
        rows = _fcst_cache.put(key, _items(body))
    start = datetime.combine(d, datetime.min.time()) + timedelta(hours=18)
    end = start + timedelta(hours=12)

    def collect(src, into, rename=None):
        for it in src:
            cat = (rename or {}).get(it.get("category"), it.get("category"))
            if cat not in FCST_KEYS:
                continue
            try:
                t = datetime.strptime(f"{it['fcstDate']}{it['fcstTime']}", "%Y%m%d%H%M")
            except (KeyError, ValueError):
                continue
            if start <= t < end:
                into.setdefault(t, {})[cat] = str(it.get("fcstValue"))

    hours = {}
    collect(rows, hours)
    notes, ultra_times = [], []
    if start < now.replace(tzinfo=None) + timedelta(hours=ULTRA_HOURS) and now.replace(tzinfo=None) < end:
        ultra = _ultra_rows(nx, ny)                      # 오늘 밤이 6시간 안에 들어오면 초단기예보로 덮어쓴다
        if ultra:
            fresh = {}
            collect(ultra, fresh, rename={"T1H": "TMP"})
            for t, v in fresh.items():
                hours.setdefault(t, {}).update(v)
                ultra_times.append(t)
        else:
            notes.append("초단기예보를 가져오지 못해 단기예보로 판단합니다.")
    if not hours:
        return fail("NO_DATA", f"{d.isoformat()} 밤은 단기예보 범위(발표 뒤 약 3일) 밖이라 하늘 상태를 알 수 없습니다.")
    out = []
    for t in sorted(hours):
        h = hours[t]
        pop = int(h["POP"]) if str(h.get("POP", "")).isdigit() else None
        reh = _num(h.get("REH"))
        out.append({"time": t.strftime("%Y-%m-%dT%H:00"), "sky": h.get("SKY"), "sky_label": SKY_LABEL.get(h.get("SKY")),
                    "pty": h.get("PTY"), "pop": pop, "temp": _num(h.get("TMP")), "wind": _num(h.get("WSD")),
                    "humidity": int(reh) if reh is not None else None, "source": "초단기" if t in ultra_times else "단기"})
    if ultra_times:
        notes.append(f"{min(ultra_times):%H}~{max(ultra_times):%H}시는 초단기예보(1시간 단위, 6시간 앞)로 바꿨습니다.")
    missing = 12 - len(out)
    if missing > 0:
        notes.append(f"예보가 없는 시간 {missing}개는 판단하지 않습니다.")
    return ok({"date": d.isoformat(), "grid": {"nx": nx, "ny": ny}, "base": f"{base_date} {base_time}", "hours": out,
               "ultra_hours": len(ultra_times), "notes": notes})


# ── ③-4 보조 정보: 천문연 천문현상 — 그날 밤의 유성우 · 근접 · 월식 등 ──
ASTRO_URL = f"{DATA_GO_KR}/B090041/openapi/service/AstroEventInfoService/getAstroEventInfo"
_astro_cache = TTLCache(24 * 3600)


def get_astro_events(night: str):
    """관측하는 밤(그날 저녁 ~ 다음 날 새벽 06시)에 있는 천문현상(유성우 극대, 행성 · 달 근접, 월식 등)."""
    d = parse_date(night)
    if d is None:
        return fail("BAD_ARGUMENT", "night는 YYYY-MM-DD 형식이어야 합니다.")
    events = []
    for day in (d, d + timedelta(days=1)):
        ym = (day.year, day.month)
        rows = _astro_cache.get(ym)
        if rows is None:
            body, err = _datagokr_get(ASTRO_URL, {"solYear": day.year, "solMonth": f"{day.month:02d}",
                                                  "numOfRows": 100, "_type": "json"})
            if err:
                return err
            rows = _astro_cache.put(ym, _items(body))
        for it in rows:
            loc = str(it.get("locdate") or "").strip()
            if len(loc) != 8 or loc != day.strftime("%Y%m%d"):
                continue                                  # 'YYYYMM' 은 그달의 별자리 소개 — 그날 사건이 아니다
            t = parse_hhmm(it.get("astroTime"))
            evening = day == d and (t is None or t >= "12:00")
            dawn = day != d and t is not None and t < "06:00"
            if evening or dawn:
                events.append({"date": day.isoformat(), "time": t, "event": str(it.get("astroEvent") or "").strip()})
    return ok({"night": d.isoformat(), "events": events})


# ── ③-5 보조 정보: Visible Planets API — 그 시각 하늘에 떠 있는 행성 · 달 ──
PLANETS_URL = "https://api.visibleplanets.dev/v3"
planets_throttle = Throttle(1.0)       # 개인이 운영하는 무료 API 라 공시된 한도가 없다 → 초당 1회로 아껴 부른다
_planet_cache = TTLCache(24 * 3600)    # 같은 곳 · 같은 시각의 천체 위치는 바뀌지 않는다
PLANET_KO = {"Moon": "달", "Mercury": "수성", "Venus": "금성", "Mars": "화성", "Jupiter": "목성",
             "Saturn": "토성", "Uranus": "천왕성", "Neptune": "해왕성", "Pluto": "명왕성"}
CONSTELLATION_KO = {"Aries": "양자리", "Taurus": "황소자리", "Gemini": "쌍둥이자리", "Cancer": "게자리", "Leo": "사자자리",
                    "Virgo": "처녀자리", "Libra": "천칭자리", "Scorpius": "전갈자리", "Ophiuchus": "뱀주인자리",
                    "Sagittarius": "궁수자리", "Capricornus": "염소자리", "Aquarius": "물병자리", "Pisces": "물고기자리",
                    "Cetus": "고래자리", "Orion": "오리온자리", "Sextans": "육분의자리", "Pegasus": "페가수스자리",
                    "Aquila": "독수리자리", "Scutum": "방패자리", "Serpens": "뱀자리", "Crater": "컵자리",
                    "Corvus": "까마귀자리", "Hydra": "바다뱀자리", "Auriga": "마차부자리", "Eridanus": "에리다누스자리"}
DIRECTIONS = ("북", "북동", "동", "남동", "남", "남서", "서", "북서")
MIN_ALT = 5                            # 이보다 낮으면 막 떴거나 곧 지는 중이라 사실상 안 보여 뺀다
LOW_ALT = 10                           # 이보다 낮으면 건물 · 산에 가리기 쉽다
MAX_MAG = 9                            # 이보다 어두우면(명왕성 등) 아마추어 망원경으로도 어려워 뺀다


def get_visible_planets(lat: float, lon: float, night: str, at: str = "22:00"):
    """관측하는 밤의 그 시각(at, 12시 전이면 다음 날 새벽)에 지평선 위에 있는 행성 · 달.
    시각은 10분 단위로 내려서 조회한다 (같은 결과를 다시 쓰기 위해, 10분 동안 고도 변화는 2° 안팎)."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    d = parse_date(night)
    if d is None:
        return fail("BAD_ARGUMENT", "night는 YYYY-MM-DD 형식이어야 합니다.")
    hm = parse_hhmm(at)
    if hm is None:
        return fail("BAD_ARGUMENT", "at은 HH:MM 형식이어야 합니다.")
    h, m = map(int, hm.split(":"))
    local = datetime.combine(d + timedelta(days=1 if h < 12 else 0), datetime.min.time()) + timedelta(hours=h, minutes=m - m % 10)
    key = (round(lat * 2) / 2, round(lon * 2) / 2, local.isoformat())
    data = _planet_cache.get(key)
    if data is None:
        utc = local.replace(tzinfo=KST).astimezone(timezone.utc)
        try:
            planets_throttle.wait()
            res = requests.get(PLANETS_URL, params={"latitude": key[0], "longitude": key[1],
                                                    "time": utc.strftime("%Y-%m-%dT%H:%M:%SZ")}, timeout=TIMEOUT)
            res.raise_for_status()
            data = res.json().get("data")
        except (requests.RequestException, ValueError, AttributeError):
            return fail("UPSTREAM_ERROR", "Visible Planets API를 부르지 못했습니다.")
        if not isinstance(data, list):
            return fail("UPSTREAM_ERROR", "Visible Planets API 응답 형식이 예상과 다릅니다.")
        _planet_cache.put(key, data)
    objects, sun_up = [], False
    for o in data:
        if not isinstance(o, dict) or not o.get("aboveHorizon"):
            continue
        if o.get("name") == "Sun":
            sun_up = True
            continue
        try:
            alt, az, mag = float(o["altitude"]), float(o["azimuth"]), o.get("magnitude")
        except (KeyError, TypeError, ValueError):
            continue
        if alt < MIN_ALT or (isinstance(mag, (int, float)) and mag > MAX_MAG):
            continue
        objects.append({"name": PLANET_KO.get(o.get("name"), o.get("name")),
                        "constellation": CONSTELLATION_KO.get(o.get("constellation"), o.get("constellation")),
                        "altitude": round(alt), "direction": DIRECTIONS[round(az / 45) % 8],
                        "magnitude": round(mag, 1) if isinstance(mag, (int, float)) else None,
                        "naked_eye": bool(o.get("nakedEyeObject")), "low": alt < LOW_ALT})
    objects.sort(key=lambda x: (not x["naked_eye"], x["low"], x["magnitude"] if x["magnitude"] is not None else 99))
    notes = ["해가 떠 있는 시각입니다."] if sun_up else []
    if any(x["low"] for x in objects):
        notes.append(f"고도 {LOW_ALT}° 아래는 건물 · 산에 가릴 수 있습니다.")
    return ok({"night": d.isoformat(), "at": local.strftime("%H:%M"), "objects": objects, "notes": notes})


# ── ③-6 보조 정보: 밝은 별 · 대표 별자리 — 외부 API 없이 코드로 계산 ──
# 별은 하늘에서의 자리(적경 · 적위)가 사실상 고정이라, 장소 · 시각만 있으면 고도 · 방향을 계산할 수 있다.
# 계산식은 Visible Planets API 가 돌려준 행성의 적경 · 적위 → 고도 · 방위와 0.01° 안에서 맞는 것을 확인했다.
# 좌표는 J2000 기준 (2026년까지의 세차 차이 0.4° 안팎 — 맨눈 안내에는 영향 없음).
BRIGHT_STARS = [   # (이름, 별자리, 적경(시), 적위(°), 등급, 종류)
    ("시리우스", "큰개자리", 6.7525, -16.716, -1.46, "별"),
    ("카노푸스", "용골자리", 6.3992, -52.696, -0.74, "별"),
    ("아르크투루스", "목동자리", 14.2611, 19.182, -0.05, "별"),
    ("베가(직녀성)", "거문고자리", 18.6156, 38.784, 0.03, "별"),
    ("카펠라", "마차부자리", 5.2782, 45.998, 0.08, "별"),
    ("리겔", "오리온자리", 5.2423, -8.202, 0.13, "별"),
    ("프로키온", "작은개자리", 7.6550, 5.225, 0.34, "별"),
    ("베텔게우스", "오리온자리", 5.9195, 7.407, 0.50, "별"),
    ("알타이르(견우성)", "독수리자리", 19.8464, 8.868, 0.77, "별"),
    ("알데바란", "황소자리", 4.5987, 16.509, 0.85, "별"),
    ("안타레스", "전갈자리", 16.4901, -26.432, 0.96, "별"),
    ("스피카", "처녀자리", 13.4199, -11.161, 0.97, "별"),
    ("폴룩스", "쌍둥이자리", 7.7553, 28.026, 1.14, "별"),
    ("포말하우트", "남쪽물고기자리", 22.9608, -29.622, 1.16, "별"),
    ("데네브", "백조자리", 20.6905, 45.280, 1.25, "별"),
    ("레굴루스", "사자자리", 10.1395, 11.967, 1.35, "별"),
    ("카스토르", "쌍둥이자리", 7.5767, 31.888, 1.58, "별"),
    ("북극성", "작은곰자리", 2.5303, 89.264, 1.98, "별"),
    ("플레이아데스(좀생이별)", "황소자리", 3.7830, 24.117, 1.6, "성단"),
    ("안드로메다은하", "안드로메다자리", 0.7123, 41.269, 3.4, "은하"),
]
STAR_MIN_ALT = 15            # 지평선 가까운 별은 빛이 흐려 맨눈 안내에서 뺀다
DEEP_MIN_ALT = 30            # 성단 · 은하는 높이 떠야 잘 보인다
STAR_LIMIT = 7                # 밝은 순으로 이만큼 (성단 · 은하는 따로)


def alt_az(ra_hours: float, dec_deg: float, lat: float, lon: float, utc: datetime) -> tuple[float, float]:
    """적경 · 적위 → 고도 · 방위(북에서 동쪽으로, °)"""
    jd = utc.timestamp() / 86400 + 2440587.5
    gmst = (18.697374558 + 24.06570982441908 * (jd - 2451545.0)) % 24
    ha = math.radians(((gmst + lon / 15 - ra_hours) % 24) * 15)
    phi, dec = math.radians(lat), math.radians(dec_deg)
    alt = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(ha))
    az = math.atan2(-math.cos(dec) * math.sin(ha),
                    math.sin(dec) * math.cos(phi) - math.cos(dec) * math.cos(ha) * math.sin(phi))
    return math.degrees(alt), math.degrees(az) % 360


def get_bright_stars(lat: float, lon: float, night: str, at: str = "22:00"):
    """관측하는 밤의 그 시각(at, 12시 전이면 다음 날 새벽)에 높이 떠 있는 밝은 별 · 성단 · 은하와 대표 별자리.
    외부 API 를 부르지 않고 고정된 별 목록과 계산식으로 구한다."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    d = parse_date(night)
    if d is None:
        return fail("BAD_ARGUMENT", "night는 YYYY-MM-DD 형식이어야 합니다.")
    hm = parse_hhmm(at)
    if hm is None:
        return fail("BAD_ARGUMENT", "at은 HH:MM 형식이어야 합니다.")
    h, m = map(int, hm.split(":"))
    local = datetime.combine(d + timedelta(days=1 if h < 12 else 0), datetime.min.time()) + timedelta(hours=h, minutes=m)
    utc = local.replace(tzinfo=KST).astimezone(timezone.utc)
    stars = []
    for name, const, ra, dec, mag, kind in BRIGHT_STARS:
        alt, az = alt_az(ra, dec, lat, lon, utc)
        if alt < (STAR_MIN_ALT if kind == "별" else DEEP_MIN_ALT):
            continue
        stars.append({"name": name, "constellation": const, "kind": kind, "altitude": round(alt),
                      "direction": DIRECTIONS[round(az / 45) % 8], "magnitude": mag})
    stars.sort(key=lambda x: x["magnitude"])
    milky = milky_way(lat, lon, local)
    stars = [x for x in stars if x["kind"] == "별"][:STAR_LIMIT] + [x for x in stars if x["kind"] != "별"]   # 성단 · 은하는 따로
    constellations = list(dict.fromkeys(x["constellation"] for x in stars if x["kind"] == "별"))
    notes = ["성단 · 은하는 불빛이 적은 곳에서 잘 보입니다."] if any(x["kind"] != "별" for x in stars) else []
    return ok({"night": d.isoformat(), "at": local.strftime("%H:%M"), "stars": stars,
               "constellations": constellations, "milky_way": milky, "notes": notes})


GALACTIC_CENTER = (17.7611, -29.0078)   # 은하수 중심(궁수자리 방향) 적경(시) · 적위(°)
MILKY_MIN_ALT = 10


def milky_way(lat: float, lon: float, start: datetime) -> dict:
    """관측 시작(start, 한국 시각)부터 새벽 06시까지 은하수 중심이 가장 높이 뜨는 시각과 고도. 30분 간격으로 계산
    (관측 시작은 하늘이 어둡고 달이 진 뒤라, 그 전의 밝은 하늘에서 '보인다'고 하지 않는다)"""
    dawn = datetime.combine(start.date() + timedelta(days=0 if start.hour < 12 else 1), datetime.min.time()) + timedelta(hours=6)
    best, local = None, start
    while local <= dawn:
        alt, az = alt_az(*GALACTIC_CENTER, lat, lon, local.replace(tzinfo=KST).astimezone(timezone.utc))
        if best is None or alt > best[0]:
            best = (alt, az, local)
        local += timedelta(minutes=30)
    alt, az, when = best
    visible = alt >= MILKY_MIN_ALT
    return {"visible": visible, "best_time": when.strftime("%H:%M"), "altitude": round(alt),
            "direction": DIRECTIONS[round(az / 45) % 8],
            "note": (f"{when:%H:%M} 무렵 {DIRECTIONS[round(az / 45) % 8]}쪽 고도 {round(alt)}° — 어두운 곳에서 은하수 중심을 볼 수 있어요"
                     if visible else "관측 시간에는 은하수 중심이 거의 떠오르지 않아요 (한국은 4~9월이 제철)")}


# ── ③-7 보조 정보: 카카오 카테고리 검색 — 관측지 주변 주차장 · 편의점 ──
AMENITY_CODES = {"parking": ("PK6", "주차장"), "store": ("CS2", "편의점")}
AMENITY_RADIUS = 3000                   # m. 밤에 걸어서 · 잠깐 차로 갈 만한 거리
_amenity_cache = TTLCache(24 * 3600)


def get_site_amenities(lat: float, lon: float):
    """관측지에서 가장 가까운 주차장 · 편의점 (반경 3km). 없으면 null — 지어내지 않는다."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not (32 <= lat <= 39 and 124 <= lon <= 132):
        return fail("BAD_ARGUMENT", "lat · lon은 대한민국 범위의 위도 · 경도 숫자여야 합니다.")
    key = (round(lat, 3), round(lon, 3))
    if (hit := _amenity_cache.get(key)) is not None:
        return hit
    out = {}
    for name, (code, label) in AMENITY_CODES.items():
        data, err = _kakao_get("category.json", {"category_group_code": code, "x": lon, "y": lat,
                                                 "radius": AMENITY_RADIUS, "sort": "distance", "size": 1})
        if err:
            return err
        docs = (data or {}).get("documents") or []
        if docs:
            dd = docs[0]
            try:
                dist = int(dd.get("distance") or 0)
            except ValueError:
                dist = None
            try:
                where = {"lat": float(dd["y"]), "lon": float(dd["x"])}          # 지도에 찍을 좌표
            except (KeyError, TypeError, ValueError):
                where = {"lat": None, "lon": None}
            out[name] = {"name": dd.get("place_name"), "distance_m": dist, "url": dd.get("place_url"), "kind": label, **where}
        else:
            out[name] = None
    notes = [f"반경 {AMENITY_RADIUS // 1000}km 안에 {AMENITY_CODES[k][1]}이 없습니다." for k, v in out.items() if v is None]
    return _amenity_cache.put(key, ok({**out, "radius_m": AMENITY_RADIUS, "notes": notes}))


# ── 이번 달 천문현상 캘린더 (홈 화면 · 대화의 천문현상 질문) ──
def month_events(year: int, month: int):
    """그달의 천문현상과 그날 달의 위상. 천문현상은 한 달 치를 한 번, 월령은 날짜별로 한 번 부르고 재사용한다."""
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        return fail("BAD_ARGUMENT", "month는 YYYY-MM 형식이어야 합니다.")
    ym = (year, month)
    rows = _astro_cache.get(ym)
    if rows is None:
        body, err = _datagokr_get(ASTRO_URL, {"solYear": year, "solMonth": f"{month:02d}", "numOfRows": 100, "_type": "json"})
        if err:
            return err
        rows = _astro_cache.put(ym, _items(body))
    events = []
    for it in rows:
        loc = str(it.get("locdate") or "").strip()
        if len(loc) != 8:
            continue                                      # 'YYYYMM' 은 그달의 별자리 소개
        try:
            day = date(int(loc[:4]), int(loc[4:6]), int(loc[6:]))
        except ValueError:
            continue
        age, err = _lunage(day)
        events.append({"date": day.isoformat(), "time": parse_hhmm(it.get("astroTime")),
                       "event": str(it.get("astroEvent") or "").strip(),
                       "moon": moon_phase(age) if age is not None else None})
    events.sort(key=lambda e: (e["date"], e["time"] or ""))
    return ok({"month": f"{year}-{month:02d}", "events": events})


def get_month_events(month: str):
    """그달(YYYY-MM)의 천문현상과 그날 달의 위상 — '이번 유성우 언제 보면 좋아?' 같은 질문용"""
    try:
        y, m = map(int, str(month).split("-"))
    except ValueError:
        return fail("BAD_ARGUMENT", "month는 YYYY-MM 형식이어야 합니다.")
    return month_events(y, m)


# ── ④ 등록: 이름으로 찾는 Tool 목록 (F3001) ──────────────────
_LATLON = {"lat": {"type": "number", "description": "위도 (search_sites 의 sites[].lat)"},
           "lon": {"type": "number", "description": "경도 (search_sites 의 sites[].lon)"},
           "night": {"type": "string", "description": "관측하는 밤의 날짜 YYYY-MM-DD"}}
TOOLS = {t.name: t for t in [
    Tool(name="search_sites",
         description=("별을 보러 갈 곳이 정해지지 않았을 때, 출발지에서 갈 만한 거리 안의 천문대 · 별 관측지 후보"
                      "(이름 · 주소 · 좌표 · 직선거리)를 얻으려고 부른다. 출발지 이름과 반경(km)을 넣는다."),
         parameters={"type": "object",
                     "properties": {"origin": {"type": "string", "description": "출발지 (예: 강남역, 수원시청)"},
                                    "max_km": {"type": "number", "description": "직선 반경 km (기본 100)"},
                                    "rows": {"type": "integer", "minimum": 1, "maximum": 15, "description": "후보 수 (기본 8)"}},
                     "required": ["origin"]},
         func=search_sites, source="카카오 로컬 API (키워드로 장소 검색)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NOT_FOUND", "NO_RESULT", "UPSTREAM_ERROR"]),
    Tool(name="get_dark_window",
         description=("그 장소 · 날짜에 하늘이 완전히 어두운 시간(저녁 천문박명 끝 ~ 새벽 천문박명 시작)과 "
                      "달이 뜨고 지는 시각을 알아야 할 때 부른다. 별이 잘 보이는 시간을 계산하는 재료다."),
         parameters={"type": "object", "properties": _LATLON, "required": ["lat", "lon", "night"]},
         func=get_dark_window, source="한국천문연구원 출몰시각 정보 (공공데이터포털)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NO_DATA", "NO_TIME", "UPSTREAM_ERROR"]),
    Tool(name="get_sky_forecast",
         description=("그날 밤 그 장소에 구름이 끼는지, 비가 오는지 시간대별로 알아야 할 때 부른다. "
                      "예보는 약 3일 뒤까지만 있다."),
         parameters={"type": "object", "properties": _LATLON, "required": ["lat", "lon", "night"]},
         func=get_sky_forecast, source="기상청 단기예보 조회서비스 (공공데이터포털)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "NO_DATA", "UPSTREAM_ERROR"]),
    Tool(name="get_astro_events",
         description=("그날 밤에 유성우 극대 · 행성과 달의 근접 · 월식 같은 볼거리가 있는지 함께 알려 줄 때 부른다. "
                      "관측 가능 여부 판단에는 쓰지 않는다."),
         parameters={"type": "object", "properties": {"night": _LATLON["night"]}, "required": ["night"]},
         func=get_astro_events, source="한국천문연구원 천문현상 정보 (공공데이터포털)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "UPSTREAM_ERROR"]),
    Tool(name="get_visible_planets",
         description=("관측을 시작하는 시각에 하늘에 떠 있는 행성 · 달(별자리 · 방향 · 고도 · 밝기)을 함께 알려 줄 때 부른다. "
                      "관측 가능 여부 판단에는 쓰지 않는다."),
         parameters={"type": "object",
                     "properties": {**_LATLON, "at": {"type": "string", "description": "시각 HH:MM (12시 전이면 다음 날 새벽, 기본 22:00)"}},
                     "required": ["lat", "lon", "night"]},
         func=get_visible_planets, source="Visible Planets API (api.visibleplanets.dev, 키 없음)",
         fail_codes=["BAD_ARGUMENT", "UPSTREAM_ERROR"]),
    Tool(name="get_bright_stars",
         description=("관측을 시작하는 시각에 높이 떠 있는 밝은 별 · 성단 · 은하와 대표 별자리(방향 · 고도)를 함께 알려 줄 때 부른다. "
                      "관측 가능 여부 판단에는 쓰지 않는다."),
         parameters={"type": "object",
                     "properties": {**_LATLON, "at": {"type": "string", "description": "시각 HH:MM (12시 전이면 다음 날 새벽, 기본 22:00)"}},
                     "required": ["lat", "lon", "night"]},
         func=get_bright_stars, source="코드 계산 (밝은 별 20개의 고정 좌표 + 항성시 계산, 외부 API 없음)",
         fail_codes=["BAD_ARGUMENT"]),
    Tool(name="get_site_amenities",
         description=("추천한 관측지 가까이에 주차장 · 편의점이 있는지 함께 알려 줄 때 부른다. "
                      "관측 가능 여부 판단에는 쓰지 않는다."),
         parameters={"type": "object", "properties": {"lat": _LATLON["lat"], "lon": _LATLON["lon"]}, "required": ["lat", "lon"]},
         func=get_site_amenities, source="카카오 로컬 API (카테고리로 장소 검색: 주차장 PK6 · 편의점 CS2)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "UPSTREAM_ERROR"]),
    Tool(name="get_month_events",
         description=("유성우 · 월식 · 행성 근접 같은 천문현상이 그달 언제 있는지, 그날 달이 얼마나 밝은지 물을 때 부른다. "
                      "출발지가 필요 없다."),
         parameters={"type": "object", "properties": {"month": {"type": "string", "description": "YYYY-MM"}}, "required": ["month"]},
         func=get_month_events, source="한국천문연구원 천문현상 · 월령 정보 (공공데이터포털)",
         fail_codes=["BAD_ARGUMENT", "INVALID_KEY", "QUOTA_EXCEEDED", "UPSTREAM_ERROR"]),
]}


def catalog():
    """Agent 에게 넘기는 것은 이름 · 설명 · 입력 규격뿐"""
    return [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in TOOLS.values()]


def run_tool(name: str, **kwargs):
    tool = TOOLS.get(name)
    if tool is None:
        return fail("BAD_ARGUMENT", f"등록되지 않은 Tool입니다: {name}")
    return tool.run(**kwargs)


def clear_caches():
    for c in (_site_cache, _riseset_cache, _fcst_cache, _ultra_cache, _lunage_cache, _astro_cache, _planet_cache, _amenity_cache):
        c.clear()


if __name__ == "__main__":
    for c in catalog():
        print("[Tool]", c["name"], "—", c["description"])
        print("       입력:", json.dumps(c["parameters"]["properties"], ensure_ascii=False))

    def trial(label, name, **args):
        r = run_tool(name, **args)
        shown = r["data"] if r["ok"] else r["error"]
        print(f"  {r['ok']!s:<5} {label:<12} →", json.dumps(shown, ensure_ascii=False)[:300])
        return r

    def no_key(label, name, key_name, **args):
        clear_caches()                            # 저장해 둔 결과가 있으면 키 확인 전에 돌려주므로 비우고 시험한다
        saved = os.environ.pop(key_name, None)
        try:
            return trial(label, name, **args)
        finally:
            if saved is not None:
                os.environ[key_name] = saved

    print("\n[F3002] search_sites")
    r = trial("정상(강남역)", "search_sites", origin="강남역", max_km=100, rows=3)
    trial("빈 입력", "search_sites", origin="")
    no_key("키 없음", "search_sites", "KAKAO_REST_API_KEY", origin="강남역")
    site = r["data"]["sites"][0] if r["ok"] else {"lat": 37.5, "lon": 127.0}
    day = (today_kst() + timedelta(days=1)).isoformat()

    print("\n[F3003] get_dark_window")
    trial("정상(1번 후보)", "get_dark_window", lat=site["lat"], lon=site["lon"], night=day)
    trial("빈 입력", "get_dark_window", lat=site["lat"], lon=site["lon"], night="")
    no_key("키 없음", "get_dark_window", "DATA_GO_KR_API_KEY", lat=site["lat"], lon=site["lon"], night=day)

    print("\n[F3004] get_sky_forecast")
    trial("정상(1번 후보)", "get_sky_forecast", lat=site["lat"], lon=site["lon"], night=day)
    trial("빈 입력", "get_sky_forecast", lat=site["lat"], lon=site["lon"], night="")
    no_key("키 없음", "get_sky_forecast", "DATA_GO_KR_API_KEY", lat=site["lat"], lon=site["lon"], night=day)
    trial("예보 범위 밖", "get_sky_forecast", lat=site["lat"], lon=site["lon"],
          night=(today_kst() + timedelta(days=9)).isoformat())

    print("\n[보조] get_astro_events")
    trial("정상", "get_astro_events", night=day)
    trial("빈 입력", "get_astro_events", night="")
    no_key("키 없음", "get_astro_events", "DATA_GO_KR_API_KEY", night=day)

    print("\n[보조] get_visible_planets (키 없음)")
    trial("정상(새벽 4시)", "get_visible_planets", lat=site["lat"], lon=site["lon"], night=day, at="04:00")
    trial("잘못된 시각", "get_visible_planets", lat=site["lat"], lon=site["lon"], night=day, at="25:00")

    print("\n[보조] get_bright_stars (코드 계산)")
    trial("정상(새벽 4시)", "get_bright_stars", lat=site["lat"], lon=site["lon"], night=day, at="04:00")
    trial("범위 밖 좌표", "get_bright_stars", lat=10, lon=10, night=day)

    print("\n[보조] get_site_amenities")
    trial("정상(1번 후보)", "get_site_amenities", lat=site["lat"], lon=site["lon"])
    no_key("키 없음", "get_site_amenities", "KAKAO_REST_API_KEY", lat=site["lat"], lon=site["lon"])

    print("\n[보조] get_month_events")
    trial("정상(이번 달)", "get_month_events", month=today_kst().strftime("%Y-%m"))
    trial("잘못된 달", "get_month_events", month="11월")
