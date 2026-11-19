"""제약 적합성 판단 (F3008) — 계산은 모델이 아니라 코드가 한다

    종료 시각 = 시작 시각 + 러닝타임
    시간 충족 = 종료 시각 + 역까지 도보 시간 ≤ 귀가 기한
    예산 충족 = 최저가 ≤ 예산
외부 API 로 확인할 수 없는 값(시작 시각, 가격)은 지어내지 않는다.
시작 시각을 모르면 '늦어도 몇 시에 시작해야 하는지'를 역산해 제시한다.
"""
import re
from datetime import date, datetime, timedelta

WEEKDAYS = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]


def clean_venue(name: str | None) -> str | None:
    """'롤링홀 (롤링홀)' → '롤링홀'"""
    if not name:
        return None
    return re.sub(r"\s*\(.*?\)\s*$", "", name).strip() or name


def _t(hhmm: str) -> datetime:
    return datetime.strptime(hhmm, "%H:%M")


def _fmt(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def judge(candidates: list[dict], details: dict, venues: dict, cond: dict) -> tuple[list, list]:
    """candidates: search_performances 의 performances
    details: perf_id → get_performance_detail 결과(ok/fail) 또는 없음(상한으로 못 봄)
    venues: venue_name → search_venue 결과
    cond: date_from, date_to, start_after, deadline, budget
    → (fits, excluded)"""
    d_from = date.fromisoformat(cond["date_from"])
    d_to = date.fromisoformat(cond.get("date_to") or cond["date_from"])
    deadline, budget, after = cond.get("deadline"), cond.get("budget"), cond.get("start_after")
    fits, excluded = [], []

    for p in candidates:
        name, pid = p.get("name"), p.get("perf_id")
        p_from = date.fromisoformat(p["period_from"]) if p.get("period_from") else d_from
        p_to = date.fromisoformat(p["period_to"]) if p.get("period_to") else d_to
        days = [d for d in days_between(d_from, d_to) if p_from <= d <= p_to]
        if not days:
            excluded.append({"perf_id": pid, "name": name, "reason": "요청한 날짜에 공연하지 않음"})
            continue
        res = details.get(pid)
        if res is None:
            excluded.append({"perf_id": pid, "name": name, "reason": "상세 조회 상한으로 이번 단계에서 확인하지 않음"})
            continue
        if not res["ok"]:
            reason = {"NO_RUNTIME": "러닝타임 정보가 없어 판단하지 않음"}.get(
                res["error"]["code"], f"상세 조회 실패({res['error']['code']})")
            excluded.append({"perf_id": pid, "name": name, "reason": reason})
            continue
        d = res["data"]
        runtime, price = d["runtime_min"], d["min_price"]
        notes = []
        if budget is not None:
            if price is None:
                notes.append(f"가격을 확인할 수 없어 예산 판단을 하지 않았습니다 (원문: {d.get('price_raw') or '없음'})")
            elif price > budget:
                excluded.append({"perf_id": pid, "name": d["name"],
                                 "reason": f"최저가 {price:,}원 > 예산 {budget:,}원"})
                continue
        venue = clean_venue(d.get("venue_name") or p.get("venue_name"))
        v = venues.get(d.get("venue_name") or p.get("venue_name"))
        station = v["data"]["nearest_station"] if v and v["ok"] else None
        walk = station["walk_min"] if station and station.get("walk_min") is not None else None
        if deadline and walk is None:
            notes.append("가까운 역까지 도보 시간을 확인하지 못해 반영하지 않았습니다")

        chosen, why_not = None, []
        for day in days:
            slots = (d["schedule"] or {}).get(WEEKDAYS[day.weekday()])
            if not slots:
                why_not.append(day)
                continue
            for s in slots:
                if after and _t(s) < _t(after):
                    continue
                end = _t(s) + timedelta(minutes=runtime)
                if deadline and end + timedelta(minutes=walk or 0) > _t(deadline):
                    continue
                chosen = (day, s, end)
                break
            if chosen:
                break

        if chosen:
            day, s, end = chosen
            latest = (_fmt(_t(deadline) - timedelta(minutes=runtime + (walk or 0))) if deadline else None)
            fits.append({
                "perf_id": pid, "name": d["name"], "date": day.isoformat(), "start_time": s,
                "end_time": _fmt(end), "runtime_min": runtime, "min_price": price,
                "venue_name": venue, "station": station["name"] if station else None, "walk_min": walk,
                "latest_start": latest, "age": d.get("age"), "poster": d.get("poster") or p.get("poster"),
                "booking_url": (d.get("booking_links") or [{}])[0].get("url"),
                "notes": notes,
            })
            continue

        if d["schedule"] is None or len(why_not) == len(days):
            msg = "요일별 시작 시각을 확인할 수 없음"
            if deadline:
                latest = _fmt(_t(deadline) - timedelta(minutes=runtime + (walk or 0)))
                msg += f" → 러닝타임 {runtime}분이라 늦어도 {latest}에는 시작해야 함 (예매처에서 시작 시각 확인)"
            excluded.append({"perf_id": pid, "name": d["name"], "reason": msg})
            continue
        slots = sorted({s for day in days for s in (d["schedule"] or {}).get(WEEKDAYS[day.weekday()], [])})
        if after and all(_t(s) < _t(after) for s in slots):
            reason = f"시작 시각 {', '.join(slots)}가 희망 시각 {after}보다 이름"
        else:
            s0 = next((s for s in slots if not after or _t(s) >= _t(after)), slots[0])
            end = _fmt(_t(s0) + timedelta(minutes=runtime))
            reason = (f"{s0} 시작 + {runtime}분 = {end} 종료"
                      + (f" + 도보 {walk}분" if walk else "") + f" → 기한 {deadline} 초과")
        excluded.append({"perf_id": pid, "name": d["name"], "reason": reason})

    fits.sort(key=lambda f: (f["date"], f["start_time"]))
    return fits, excluded


def prefilter(candidates: list[dict], cond: dict) -> list[dict]:
    """상세 조회 순서: 요청 날짜에 공연하는 후보를 먼저 본다 (설계 변경 2)"""
    d_from = cond["date_from"]
    d_to = cond.get("date_to") or d_from

    def covers(p):
        return (p.get("period_from") or d_from) <= d_to and (p.get("period_to") or d_to) >= d_from
    return [p for p in candidates if covers(p)] + [p for p in candidates if not covers(p)]
