"""관측 계획 라우터 (F3015 · F3016) — 같은 밤에 시간이 겹치면 저장은 하되 overlaps 로 알린다"""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Response

import tools
from agent import config
from agent.judge import _span, recheck_plan

from .. import db
from ..schemas import PlanIn, PlanOut, PlanSaved

router = APIRouter(prefix="/api/plans", tags=["plans"])
NOT_FOUND = "그런 관측 계획이 없습니다."


@router.post("", response_model=PlanSaved, status_code=201, summary="관측 계획 저장")
def create_plan(plan: PlanIn):
    return db.create_plan(plan.model_dump())


@router.get("", response_model=list[PlanOut], summary="관측 계획 목록")
def list_plans():
    return db.list_plans()


def _coords(plan: dict):
    """저장한 좌표, 없으면(직접 추가한 계획) 관측지 이름 · 주소로 찾는다"""
    if plan.get("lat") is not None and plan.get("lon") is not None:
        return plan["lat"], plan["lon"], None
    for q in (plan.get("title"), plan.get("place")):
        if q:
            o, err = tools._geocode(q)
            if o:
                return o["lat"], o["lon"], f"좌표가 없어 '{o['name']}' 위치로 확인했습니다."
    return None, None, "관측지 위치를 찾지 못했습니다."


@router.get("/recheck", summary="다가오는 관측 계획의 예보 다시 확인 (예보 범위 안 · 시작 시각이 있는 계획)")
def recheck():
    today = tools.today_kst()
    last = today + timedelta(days=config.FORECAST_DAYS)
    out = []
    for p in db.list_plans():
        night = date.fromisoformat(p["plan_date"])
        if not p.get("start_time") or not today <= night <= last:
            continue
        lat, lon, where = _coords(p)
        if lat is None:
            out.append({"plan_id": p["plan_id"], "plan_date": p["plan_date"], "status": "unknown", "note": where})
            continue
        dark = tools.run_tool("get_dark_window", lat=lat, lon=lon, night=p["plan_date"])
        sky = tools.run_tool("get_sky_forecast", lat=lat, lon=lon, night=p["plan_date"])
        r = recheck_plan(p, dark, sky)
        if where:
            r["note"] = where + " " + r["note"]
        out.append(r)
    return {"checked_at": datetime.now(tools.KST).isoformat(timespec="minutes"), "results": out}


def _ics_text(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


@router.get("/export.ics", summary="관측 계획을 캘린더 파일(.ics)로 (plan_id 를 주면 그 계획만)")
def export_ics(plan_id: int | None = None):
    plans = [p for p in db.list_plans() if plan_id is None or p["plan_id"] == plan_id]
    if plan_id is not None and not plans:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    stamp = datetime.now(tools.KST).strftime("%Y%m%dT%H%M%S")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Stargazing Planner//KO", "CALSCALE:GREGORIAN"]
    for p in plans:
        night = date.fromisoformat(p["plan_date"])
        lines += ["BEGIN:VEVENT", f"UID:star-plan-{p['plan_id']}@stargazing-planner", f"DTSTAMP:{stamp}"]
        if p.get("start_time"):
            s, e = _span(night, p["start_time"], p.get("end_time"))
            lines += [f"DTSTART;TZID=Asia/Seoul:{s:%Y%m%dT%H%M%S}", f"DTEND;TZID=Asia/Seoul:{e:%Y%m%dT%H%M%S}"]
        else:                                          # 시각이 없으면 그 날 하루 일정
            lines += [f"DTSTART;VALUE=DATE:{night:%Y%m%d}", f"DTEND;VALUE=DATE:{night + timedelta(days=1):%Y%m%d}"]
        lines += [f"SUMMARY:{_ics_text('별 관측 · ' + p['title'])}"]
        if p.get("place"):
            lines.append(f"LOCATION:{_ics_text(p['place'])}")
        if p.get("note"):
            lines.append(f"DESCRIPTION:{_ics_text(p['note'])}")
        if p.get("start_time"):                        # 시작 1시간 전 알림
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT60M", f"DESCRIPTION:{_ics_text(p['title'] + ' 관측 1시간 전')}", "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    name = f"stargazing-plan-{plan_id}.ics" if plan_id is not None else "stargazing-plans.ics"
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{plan_id}", response_model=PlanOut, summary="관측 계획 상세")
def get_plan(plan_id: int):
    plan = db.get_plan(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return plan


@router.put("/{plan_id}", response_model=PlanSaved, summary="관측 계획 수정")
def update_plan(plan_id: int, plan: PlanIn):
    saved = db.update_plan(plan_id, plan.model_dump())
    if saved is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return saved


@router.delete("/{plan_id}", status_code=204, summary="관측 계획 삭제")
def delete_plan(plan_id: int):
    if not db.delete_plan(plan_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
