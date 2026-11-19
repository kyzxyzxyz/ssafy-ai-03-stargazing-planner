"""제약 적합성 판단 (F3008) — 별 관측 가능 시간은 모델이 아니라 코드가 계산한다

    어두운 시간   = 저녁 천문박명 끝 ~ 다음 날 새벽 천문박명 시작          (천문연)
    달 없는 시간 = 어두운 시간 중 달이 지평선 아래인 구간                   (천문연 월출 · 월몰)
                   단, 월령 3 이하 · 26.5 이상인 가는 달은 떠 있어도 방해가 적다고 본다 (천문연 월령)
    맑은 시간   = 하늘 상태 '맑음'(완화 시 '구름많음'까지) · 비 없음 · 강수확률 ≤ 기준 (기상청)
    머무는 시간 = 도착(출발 가능 시각 + 이동 추정) ~ 관측을 마쳐야 하는 시각
    관측 가능 시간 = 위 네 구간의 교집합.  충족 = 관측 가능 시간 ≥ 원하는 시간

외부 API 로 확인할 수 없는 값은 지어내지 않는다.
    · 예보가 없는 시간은 맑다고 치지 않는다 (판단하지 않음)
    · 이동 시간은 길찾기 API 가 없어 직선거리로 추정하고, 추정이라고 밝힌다
"""
from datetime import date, datetime, timedelta

ROAD_FACTOR = 1.3          # 직선거리 → 도로 거리 추정 배수
AVG_SPEED_KMH = 60         # 추정 평균 속도
POP_MAX = 30               # 강수확률 기준(%)
THIN_MOON_AGE = 3          # 월령이 이 값 이하(또는 29.5−이 값 이상)인 가는 달은 떠 있어도 관측에 큰 방해가 안 된다고 본다


def travel_minutes(distance_km: float) -> int:
    return round(distance_km * ROAD_FACTOR / AVG_SPEED_KMH * 60)


def _at(day: date, hhmm: str | None) -> datetime | None:
    if not hhmm:
        return None
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=h, minutes=m)


def _fmt(t: datetime) -> str:
    return t.strftime("%H:%M")


def intersect(a: list, b: list) -> list:
    out = []
    for s1, e1 in a:
        for s2, e2 in b:
            s, e = max(s1, s2), min(e1, e2)
            if s < e:
                out.append((s, e))
    return sorted(out)


def minutes(iv: list) -> int:
    return int(sum((e - s).total_seconds() for s, e in iv) // 60)


def moon_free(window: tuple, night: date, moon: dict) -> tuple[list, str]:
    """어두운 시간 window 안에서 달이 진 구간들. 월출 · 월몰 사건으로 달의 상태를 따라간다"""
    ws, we = window
    events = []
    for day, rk, sk in ((night, "rise", "set"), (night + timedelta(days=1), "rise_next", "set_next")):
        if (t := _at(day, moon.get(rk))):
            events.append((t, "rise"))
        if (t := _at(day, moon.get(sk))):
            events.append((t, "set"))
    events.sort()
    if not events:
        return [], "월출 · 월몰 시각이 없어 달의 위치를 판단하지 않음"
    before = [k for t, k in events if t <= ws]
    if before:
        up = before[-1] == "rise"
    else:                                   # 창 이전 사건이 없으면 창 뒤 첫 사건으로 거꾸로 추론
        up = events[0][1] == "set"
    free, cur = [], ws
    for t, kind in events:
        if not (ws < t < we):
            continue
        if kind == "rise" and not up:
            free.append((cur, t)); up = True
        elif kind == "set" and up:
            cur, up = t, False
    if not up:
        free.append((cur, we))
    note = "달이 밤새 떠 있음" if not free else ""
    return [(s, e) for s, e in free if s < e], note


def clear_hours(hours: list, allow_cloudy: bool) -> tuple[list, int]:
    ok_sky = {"1", "3"} if allow_cloudy else {"1"}
    iv, known = [], 0
    for h in hours:
        if h.get("sky") is None:
            continue
        known += 1
        t = datetime.strptime(h["time"], "%Y-%m-%dT%H:%M")
        if h["sky"] in ok_sky and (h.get("pty") in (None, "0")) and (h.get("pop") is None or h["pop"] <= POP_MAX):
            iv.append((t, t + timedelta(hours=1)))
    merged = []
    for s, e in iv:                          # 이어지는 시간은 하나로 합친다
        if merged and merged[-1][1] == s:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged, known


COLD_C, FREEZE_C = 5, 0       # 이하면 방한 · 핫팩 안내
WINDY_MS = 7                  # 이상이면 망원경 흔들림 안내
DEW_REH = 85                  # 이상이면 렌즈 김서림 · 이슬 안내


def prep_info(hours: list, window: tuple) -> dict:
    """관측 시간대의 기온 · 바람 · 습도 요약과 준비물 안내. 판단(충족 여부)에는 쓰지 않는다. 값이 없으면 안내하지 않는다."""
    s, e = window
    inside = [h for h in hours if s - timedelta(hours=1) < datetime.strptime(h["time"], "%Y-%m-%dT%H:%M") < e]
    temps = [h["temp"] for h in inside if h.get("temp") is not None]
    winds = [h["wind"] for h in inside if h.get("wind") is not None]
    hums = [h["humidity"] for h in inside if h.get("humidity") is not None]
    w = {"temp_min": min(temps) if temps else None, "temp_max": max(temps) if temps else None,
         "wind_max": max(winds) if winds else None, "humidity_max": max(hums) if hums else None}
    prep = []
    if w["temp_min"] is not None and w["temp_min"] <= FREEZE_C:
        prep.append(f"영하 {abs(w['temp_min']):g}°C까지 내려가요 — 두꺼운 외투 · 장갑 · 핫팩")
    elif w["temp_min"] is not None and w["temp_min"] <= COLD_C:
        prep.append(f"{w['temp_min']:g}°C까지 내려가요 — 겉옷을 챙기세요")
    if w["wind_max"] is not None and w["wind_max"] >= WINDY_MS:
        prep.append(f"바람 최대 {w['wind_max']:g}m/s — 망원경 · 삼각대가 흔들릴 수 있어요")
    if w["humidity_max"] is not None and w["humidity_max"] >= DEW_REH:
        prep.append(f"습도 {w['humidity_max']}% — 렌즈 김서림 · 이슬 주의 (렌즈 히터 · 천)")
    return {"weather": w, "prep": prep}


def judge_site(site: dict, night: date, dark: dict | None, sky: dict | None, cond: dict, allow_cloudy: bool) -> dict:
    """한 관측지 · 한 밤의 판단. {"fit": bool, ...} — fit 이 False 면 reason 으로 제외 사유"""
    base = {"site_id": site["site_id"], "name": site["name"], "date": night.isoformat(),
            "distance_km": site["distance_km"], "address": site.get("address"), "url": site.get("url")}
    travel = travel_minutes(site["distance_km"])
    base["travel_min_est"] = travel
    if cond.get("max_travel_min") and travel > cond["max_travel_min"]:
        return {**base, "fit": False, "reason": f"이동 추정 {travel}분 > 허용 {cond['max_travel_min']}분"}
    if dark is None or not dark["ok"]:
        code = (dark or {}).get("error", {}).get("code", "NO_DATA")
        return {**base, "fit": False, "reason": {"NO_TIME": "천문박명 시각이 없어 판단하지 않음"}.get(code, f"천문 자료 없음({code})")}
    d = dark["data"]
    window = (_at(night, d["astro_dusk"]), _at(night + timedelta(days=1), d["astro_dawn_next"]))
    free, moon_note = moon_free(window, night, d["moon"])
    age = d["moon"].get("age")
    if age is not None and (age <= THIN_MOON_AGE or age >= 29.5 - THIN_MOON_AGE):
        free, moon_note = [window], f"가는 달(월령 {age:g})이라 떠 있어도 방해가 적음"   # 월령으로 달의 밝기를 반영
    base["moon_age"], base["moon_note"] = age, moon_note or None
    if not free:
        return {**base, "fit": False, "reason": moon_note or "어두운 시간 내내 달이 떠 있음",
                "astro_dusk": d["astro_dusk"], "astro_dawn": d["astro_dawn_next"]}
    if sky is None or not sky["ok"]:
        return {**base, "fit": False, "reason": "하늘 상태 예보가 없어 판단하지 않음 (단기예보는 약 3일 뒤까지)",
                "astro_dusk": d["astro_dusk"], "moon_free_min": minutes(free)}
    clear, known = clear_hours(sky["data"]["hours"], allow_cloudy)
    stay_s = datetime.combine(night, datetime.min.time())
    if cond.get("depart_after"):
        stay_s = _at(night, cond["depart_after"]) + timedelta(minutes=travel)
    stay_e = window[1]
    if cond.get("end_by"):
        end = _at(night, cond["end_by"])
        if end.hour < 12:                                    # '새벽 1시까지' 처럼 오전 시각이면 다음 날 새벽
            end += timedelta(days=1)
        stay_e = min(stay_e, end)
    stay = [(stay_s, stay_e)] if stay_s < stay_e else []
    good = intersect(intersect(free, clear), stay)
    total = minutes(good)
    need = cond.get("min_minutes") or 60
    info = {"astro_dusk": d["astro_dusk"], "astro_dawn": d["astro_dawn_next"], "sunset": d.get("sunset"),
            "moon_free_min": minutes(free), "clear_min": minutes(clear),
            "observe_min": total, "windows": [f"{_fmt(s)}~{_fmt(e)}" for s, e in good],
            "sky_summary": ", ".join(f"{h['time'][11:13]}시 {h['sky_label'] or '?'}" for h in sky["data"]["hours"][:12:2])}
    if total >= need:
        best = max(good, key=lambda iv: iv[1] - iv[0])
        return {**base, **info, "fit": True, "start_time": _fmt(best[0]), "end_time": _fmt(best[1]),
                "latest_depart": _fmt(best[0] - timedelta(minutes=travel)),
                "ultra": any(h.get("source") == "초단기" for h in sky["data"]["hours"]),
                **prep_info(sky["data"]["hours"], best)}
    if not clear:
        reason = "그날 밤 맑은 시간이 없음" + ("" if known else " (예보 없음)")
    elif not stay:
        reason = "머물 수 있는 시간이 없음 (출발 · 마침 시각 확인)"
    elif not intersect(free, stay):
        reason = f"달이 진 뒤({_fmt(free[0][0])}부터)에는 머물 수 있는 시간이 아님"
    else:
        reason = f"관측 가능 {total}분 < 원하는 {need}분"
    return {**base, **info, "fit": False, "reason": reason}
