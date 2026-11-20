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


def dark_free(night: date, d: dict) -> tuple:
    """천문박명 사이 어두운 시간과 그중 달이 진 구간. (window, free, moon_note, age)"""
    window = (_at(night, d["astro_dusk"]), _at(night + timedelta(days=1), d["astro_dawn_next"]))
    free, moon_note = moon_free(window, night, d["moon"])
    age = d["moon"].get("age")
    if age is not None and (age <= THIN_MOON_AGE or age >= 29.5 - THIN_MOON_AGE):
        free, moon_note = [window], f"가는 달(월령 {age:g})이라 떠 있어도 방해가 적음"   # 월령으로 달의 밝기를 반영
    return window, free, moon_note, age


# ── 추천 점수 (0~5) — 무엇을 얼마나 반영했는지 breakdown 으로 함께 돌려준다 ──
SCORE_WEIGHTS = {"length": 40, "clarity": 25, "humidity": 15, "travel": 20}   # 합 100 → 20으로 나눠 5점 만점
GOOD_LENGTH_MIN = 240                                                             # 4시간이면 길이 만점
FAR_TRAVEL_MIN = 120                                                              # 편도 2시간이면 이동 0점


def score_fit(observe_min: int, hours: list, best: tuple, travel_min: int, humidity_max) -> dict:
    s, e = best
    inside = [h for h in hours if s - timedelta(hours=1) < datetime.strptime(h["time"], "%Y-%m-%dT%H:%M") < e and h.get("sky")]
    parts = {"length": min(observe_min / GOOD_LENGTH_MIN, 1),
             "clarity": (sum(h["sky"] == "1" for h in inside) / len(inside)) if inside else .5,     # '맑음' 비율 (구름많음 허용 시 깎임)
             "humidity": .5 if humidity_max is None else 1 - min(max((humidity_max - 60) / 40, 0), 1),
             "travel": 1 - min(travel_min / FAR_TRAVEL_MIN, 1)}
    total = sum(SCORE_WEIGHTS[k] * v for k, v in parts.items()) / 20
    grade = "최고의 밤" if total >= 4.5 else "좋음" if total >= 3.5 else "보통" if total >= 2.5 else "아쉬움"
    return {"score": round(total, 1), "grade": grade,
            "score_parts": {k: round(SCORE_WEIGHTS[k] * v / 20, 1) for k, v in parts.items()}}


# ── 저장한 계획 다시 확인 · 앞으로 며칠 밤 미리 보기 (화면용) ──
def _span(night: date, start: str, end: str | None) -> tuple:
    s = _at(night, start)
    if s.hour < 12:
        s += timedelta(days=1)
    e = _at(night, end) if end else s + timedelta(hours=2)
    if e.hour < 12 or e <= s:
        e = _at(night + timedelta(days=1), end) if end else e
    return s, e


def recheck_plan(plan: dict, dark: dict | None, sky: dict | None) -> dict:
    """저장한 관측 시간(start~end) 안에서 지금 예보로 볼 수 있는 시간. 예보가 없으면 판단하지 않는다."""
    out = {"plan_id": plan["plan_id"], "plan_date": plan["plan_date"]}
    night = date.fromisoformat(plan["plan_date"])
    s, e = _span(night, plan["start_time"], plan.get("end_time"))
    saved = minutes([(s, e)])
    if not dark or not dark["ok"]:
        return {**out, "status": "unknown", "note": "천문 자료를 가져오지 못해 확인하지 못했습니다."}
    if not sky or not sky["ok"]:
        return {**out, "status": "unknown", "note": "아직 예보 범위(약 3일) 밖이거나 예보를 가져오지 못했습니다."}
    _, free, _, _ = dark_free(night, dark["data"])
    clear, _ = clear_hours(sky["data"]["hours"], allow_cloudy=False)
    good = intersect(intersect(free, clear), [(s, e)])
    now = minutes(good)
    bad_hours = [h for h in sky["data"]["hours"]
                 if s - timedelta(hours=1) < datetime.strptime(h["time"], "%Y-%m-%dT%H:%M") < e
                 and not (h.get("sky") == "1" and h.get("pty") in (None, "0") and (h.get("pop") or 0) <= POP_MAX)]
    status = "good" if now >= saved * .8 else "worse" if now >= saved * .3 else "bad"
    note = {"good": "여전히 볼 수 있습니다.",
            "worse": "볼 수 있는 시간이 줄었습니다.", "bad": "이 시간에는 보기 어렵습니다."}[status]
    dark_in = intersect(free, [(s, e)])                      # 원인을 나눠 밝힌다: 달 · 박명(바뀌지 않음) / 구름 · 비(예보)
    if minutes(dark_in) < saved:
        note += " 달이 떠 있거나 박명이라 어두운 시간은 " + (", ".join(f"{_fmt(a)}~{_fmt(b)}" for a, b in dark_in) or "없음") + "."
    if bad_hours:
        note += " 구름 · 비: " + ", ".join(f"{h['time'][11:13]}시 {h.get('sky_label') or '?'}" + (f"(강수 {h['pop']}%)" if h.get("pop") else "")
                                         for h in bad_hours[:4]) + "."
    return {**out, "status": status, "saved_min": saved, "now_min": now,
            "windows": [f"{_fmt(a)}~{_fmt(b)}" for a, b in good], "note": note}


def _minus(window: tuple, parts: list) -> list:
    """window 에서 parts 를 뺀 구간들"""
    out, cur = [], window[0]
    for s_, e_ in sorted(parts):
        if s_ > cur:
            out.append((cur, min(s_, window[1])))
        cur = max(cur, e_)
    if cur < window[1]:
        out.append((cur, window[1]))
    return [(x, y) for x, y in out if x < y]


def moon_tonight(night: date, d: dict) -> dict:
    """사실 조회용: 월출 · 월몰을 날짜와 함께 시간순으로, 그리고 이 밤(어두운 시간)에 달이 떠 있는 구간.
    rise · set · rise_next · set_next 만 주면 '전날 새벽 월몰'을 이 밤의 월몰로 읽기 쉽다."""
    events = []
    for day, rk, sk in ((night, "rise", "set"), (night + timedelta(days=1), "rise_next", "set_next")):
        for key, label in ((rk, "월출"), (sk, "월몰")):
            if (t := _at(day, d["moon"].get(key))):
                events.append((t, label))
    events.sort()
    window, free, _, _ = dark_free(night, d)
    up = _minus(window, free)
    return {"events": [f"{t:%m/%d %H:%M} {label}" for t, label in events],
            "dark": f"{_fmt(window[0])}~{_fmt(window[1])} (다음 날)",
            "moon_up_while_dark": [f"{_fmt(a)}~{_fmt(b)}" for a, b in up],
            "moon_free_while_dark": [f"{_fmt(a)}~{_fmt(b)}" for a, b in free]}


def night_outlook(night: date, dark: dict | None, sky: dict | None) -> dict:
    """한 밤의 어둡고 · 달 없고 · 맑은 시간 (머무는 시간 조건 없이) + 왜 그런지 한 문장."""
    out = {"date": night.isoformat()}
    if not dark or not dark["ok"]:
        return {**out, "ok": False, "note": "천문 자료 없음"}
    window, free, moon_note, age = dark_free(night, dark["data"])
    moon_up = _minus(window, free)                                   # 어두운 시간 중 달이 떠 있는 구간
    fmt = lambda iv: [f"{_fmt(a)}~{_fmt(b)}" for a, b in iv]          # noqa: E731
    out.update({"astro_dusk": dark["data"]["astro_dusk"], "astro_dawn": dark["data"]["astro_dawn_next"],
                "moon_age": age, "moon_note": moon_note or None, "moon_free_min": minutes(free),
                "dark": fmt([window]), "moon_up": fmt(moon_up)})
    if not sky or not sky["ok"]:
        return {**out, "ok": False, "note": "예보 범위 밖 (약 3일)"}
    clear, _ = clear_hours(sky["data"]["hours"], allow_cloudy=False)
    good = intersect(free, clear)
    bad = []                                                          # 예보가 맑지 않은 시간 (구름많음 · 흐림 · 비 · 강수확률 높음)
    for h in sky["data"]["hours"]:
        if h.get("sky") is None:
            continue
        t = datetime.strptime(h["time"], "%Y-%m-%dT%H:%M")
        if not intersect([(t, t + timedelta(hours=1))], clear):
            if bad and bad[-1][1] == t:
                bad[-1] = (bad[-1][0], t + timedelta(hours=1))
            else:
                bad.append((t, t + timedelta(hours=1)))
    out["clouds"] = fmt(intersect([window], bad))
    known = []                                                        # 예보가 있는 시간
    for h in sky["data"]["hours"]:
        if h.get("sky") is None:
            continue
        t = datetime.strptime(h["time"], "%Y-%m-%dT%H:%M")
        if known and known[-1][1] == t:
            known[-1] = (known[-1][0], t + timedelta(hours=1))
        else:
            known.append((t, t + timedelta(hours=1)))
    unknown = _minus(window, known)
    out["no_forecast"] = fmt(unknown)
    if not free:
        reason = "달이 밤새 떠 있어 하늘이 밝아요"
    elif not good:
        # 달이 진 시간을 못 쓰는 까닭: 구름 · 비 예보인지, 아직 예보가 없는지 나눠 말한다
        why = []
        if intersect(free, intersect([window], bad)):
            why.append("구름 · 비 예보가 있어요")
        if intersect(free, unknown):
            why.append("아직 예보가 없어 판단하지 않았어요 (예보는 약 3일 뒤까지)")
        cause = "그때 " + ", ".join(why) if why else "그때 맑은 시간이 없어요"
        reason = (f"달이 {_fmt(free[0][0])}에 지고 {_fmt(window[1])}부터 날이 밝아져, 어둡고 달 없는 시간은 "
                  f"{_fmt(free[0][0])}~{_fmt(free[-1][1])} {minutes(free)}분뿐인데 {cause}"
                  if moon_up else cause.replace("그때 ", "", 1))
    else:
        parts = []
        if moon_up and moon_up[0][0] == window[0]:
            parts.append(f"달이 {_fmt(moon_up[0][1])}에 진 뒤부터")
        if moon_up and moon_up[-1][1] == window[1] and moon_up[-1][0] > window[0]:
            parts.append(f"달이 {_fmt(moon_up[-1][0])}에 뜨기 전까지")
        if not moon_up:
            parts.append(moon_note or "밤새 달이 없어요")
        lost_cloud = minutes(intersect(free, intersect([window], bad)))
        lost_unknown = minutes(intersect(free, unknown))
        if lost_cloud > 0:
            parts.append(f"구름 · 비로 {lost_cloud}분 빠짐")
        if lost_unknown > 0:
            parts.append(f"예보 없는 {lost_unknown}분은 빼고 셈")
        reason = " · ".join(parts)
    return {**out, "ok": True, "observe_min": minutes(good), "windows": fmt(good), "reason": reason,
            "sky_summary": ", ".join(f"{h['time'][11:13]}시 {h['sky_label'] or '?'}" for h in sky["data"]["hours"][:12:2])}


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
            "distance_km": site["distance_km"], "address": site.get("address"), "url": site.get("url"),
            "lat": site.get("lat"), "lon": site.get("lon")}
    travel = travel_minutes(site["distance_km"])
    base["travel_min_est"] = travel
    if cond.get("max_travel_min") and travel > cond["max_travel_min"]:
        return {**base, "fit": False, "reason": f"이동 추정 {travel}분 > 허용 {cond['max_travel_min']}분"}
    if dark is None or not dark["ok"]:
        code = (dark or {}).get("error", {}).get("code", "NO_DATA")
        return {**base, "fit": False, "reason": {"NO_TIME": "천문박명 시각이 없어 판단하지 않음"}.get(code, f"천문 자료 없음({code})")}
    d = dark["data"]
    window, free, moon_note, age = dark_free(night, d)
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
        prep = prep_info(sky["data"]["hours"], best)
        return {**base, **info, "fit": True, "start_time": _fmt(best[0]), "end_time": _fmt(best[1]),
                "latest_depart": _fmt(best[0] - timedelta(minutes=travel)),
                "ultra": any(h.get("source") == "초단기" for h in sky["data"]["hours"]), **prep,
                **score_fit(total, sky["data"]["hours"], best, travel, prep["weather"]["humidity_max"])}
    if not clear:
        reason = "그날 밤 맑은 시간이 없음" + ("" if known else " (예보 없음)")
    elif not stay:
        reason = "머물 수 있는 시간이 없음 (출발 · 마침 시각 확인)"
    elif not intersect(free, stay):
        reason = f"달이 진 뒤({_fmt(free[0][0])}부터)에는 머물 수 있는 시간이 아님"
    else:
        reason = f"관측 가능 {total}분 < 원하는 {need}분"
        # 달이 진 시간 중 예보가 없는 시간이 있으면 그 사실을 밝힌다 ('구름'과 '예보 없음'을 섞지 않는다)
        known_iv = [(datetime.strptime(h["time"], "%Y-%m-%dT%H:%M"),
                     datetime.strptime(h["time"], "%Y-%m-%dT%H:%M") + timedelta(hours=1))
                    for h in sky["data"]["hours"] if h.get("sky") is not None]
        no_fc = minutes(intersect(intersect(free, stay), _minus(window, known_iv)))
        if no_fc:
            reason += f" — 달이 진 뒤 {no_fc}분은 아직 예보가 없어 판단하지 않음"
    return {**base, **info, "fit": False, "reason": reason}
