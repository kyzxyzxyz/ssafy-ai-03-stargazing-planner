"""모델이 뽑은 조건이 사용자의 말에 실제로 있는지 코드로 확인한다 (지어낸 값 차단)

모델은 '밤새 있어도 돼' 같은 말에서 '18:00 출발'처럼 말하지 않은 값을 채우기도 한다.
시각 · 시간 · 거리처럼 판단을 바꾸는 값은 메시지에 그 숫자가 보일 때만 받는다.
날짜('내일 밤', '이번 토요일')와 출발지는 말로 표현되는 경우가 많아 여기서 거르지 않는다.
"""
import re

KO_NUM = {1: "한", 2: "두", 3: "세", 4: "네", 5: "다섯", 6: "여섯", 7: "일곱", 8: "여덟", 9: "아홉",
          10: "열", 11: "열한", 12: "열두"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def said_clock(text: str, hhmm: str | None) -> bool:
    """HH:MM 의 시각이 메시지에 있는가 ('새벽 1시', '01:00', '한 시', '18시', '저녁 6시', '자정')"""
    if not hhmm:
        return True
    try:
        h, m = map(int, hhmm.split(":"))
    except ValueError:
        return False
    t = _norm(text)
    if re.search(rf"(?<!\d)0?{h}:{m:02d}(?!\d)", t):
        return True
    h12 = h % 12 or 12
    hours = {str(h), f"{h:02d}", str(h12), KO_NUM[h12]}
    if any(re.search(rf"(?<!\d){re.escape(x)}시(?!간)", t) for x in hours):
        return True
    return (h == 0 and "자정" in t) or (h == 12 and "정오" in t)


def said_minutes(text: str, minutes: int | None) -> bool:
    """분 단위 길이가 메시지에 있는가 ('2시간', '두 시간', '90분', '1시간 반', '한 시간 30분')"""
    if not minutes:
        return True
    t = _norm(text)
    hrs, rest = divmod(int(minutes), 60)
    cands = [f"{minutes}분"]
    if hrs:
        for hw in {str(hrs), KO_NUM.get(hrs, str(hrs))}:
            if rest == 0:
                cands.append(f"{hw}시간")
            elif rest == 30:
                cands += [f"{hw}시간반", f"{hw}시간30분"]
            else:
                cands.append(f"{hw}시간{rest}분")
    elif rest == 30:
        cands.append("30분")
    return any(c in t for c in cands)


def said_km(text: str, km: float | None) -> bool:
    if not km:
        return True
    t = _norm(text).lower()
    n = int(km) if float(km).is_integer() else km
    return bool(re.search(rf"(?<!\d){re.escape(str(n))}(km|킬로)", t))


CHECKS = {"depart_after": said_clock, "end_by": said_clock, "min_minutes": said_minutes,
          "max_travel_min": said_minutes, "max_km": said_km}


TRAVEL_WORDS = ("안에", "이내", "거리", "이동", "걸리", "걸려", "운전", "가는", "갈수", "까지가")
WATCH_WORDS = ("보고", "보기", "볼", "관측", "머물", "있고", "이상")


def _duration_uses(text: str, minutes: int) -> list[str]:
    """그 길이가 나온 자리마다 뒤따르는 말로 '이동'인지 '관측'인지 가른다"""
    t = _norm(text)
    hrs, rest = divmod(int(minutes), 60)
    pats = [f"{minutes}분"]
    if hrs and rest == 0:
        pats += [f"{hrs}시간", f"{KO_NUM.get(hrs, hrs)}시간"]
    uses = []
    for pat in set(pats):
        for m in re.finditer(re.escape(pat), t):
            tail = t[m.end():m.end() + 8]
            uses.append("travel" if any(w in tail for w in TRAVEL_WORDS)
                        else "watch" if any(w in tail for w in WATCH_WORDS) else "?")
    return uses


def drop_unsaid(text: str, cond: dict) -> tuple[dict, list[str]]:
    """메시지에 근거가 없는 시각 · 시간 · 거리 값을 비운다. (정리된 조건, 비운 키 목록)"""
    out, dropped = dict(cond), []
    for k, check in CHECKS.items():
        if out.get(k) is not None and not check(text, out[k]):
            out[k] = None
            dropped.append(k)
    # '2시간 안에 갈 수 있는' 한 번을 이동 시간과 관측 시간 둘 다로 쓰지 않는다
    if out.get("min_minutes") and out.get("min_minutes") == out.get("max_travel_min"):
        uses = _duration_uses(text, out["min_minutes"])
        if "watch" not in uses:
            out["min_minutes"] = None
            dropped.append("min_minutes")
        elif "travel" not in uses:
            out["max_travel_min"] = None
            dropped.append("max_travel_min")
    return out, dropped
