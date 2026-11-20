"""Stargazing Planner 서버 — 대화 · 관측 계획 · 실행 로그 API, 로깅 서브 Agent 연결

실행 (star_planner 폴더에서, app 폴더 바깥):
    uvicorn app.main:app --reload

화면은 터미널을 하나 더 열어 띄운다:
    python -m http.server 5500      →  http://localhost:5500
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import tools
from agent.events import bus
from agent.logging_agent import LoggingAgent

from . import db
from .api import chat, logs, plans

def _diagnoser():
    """이상으로 판정한 실행에만 쓰는 LLM 진단기. 키가 없으면 진단 없이 판정만 남긴다"""
    from agent.llm import LLM
    llm = LLM()
    return llm.text if llm.available else None


logging_agent = LoggingAgent(save=db.append_event, save_check=db.save_check,
                             save_diagnosis=db.save_diagnosis, diagnose=_diagnoser())


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    if os.getenv("LOGGING_AGENT", "on") != "off":    # off 로 켜면 로깅 Agent 없이도 대화가 되는지 확인할 수 있다
        logging_agent.start(bus)
    yield
    logging_agent.stop()


app = FastAPI(title="Stargazing Planner", lifespan=lifespan)

app.add_middleware(               # 화면 주소만 허용
    CORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router)
app.include_router(plans.router)
app.include_router(logs.router)


@app.get("/api/health", tags=["health"], summary="키 설정 · 로깅 Agent 상태 (키 값은 보이지 않는다)")
def health():
    from agent import config
    return {"keys": {"DATA_GO_KR_API_KEY": bool(os.getenv("DATA_GO_KR_API_KEY")),
                     "KAKAO_REST_API_KEY": bool(os.getenv("KAKAO_REST_API_KEY")),
                     "GMS_API_KEY": bool(config.gms_key())},
            "logging_agent": logging_agent.running, "model": config.MODEL,
            "fault_injection": config.FAULT,
            "data_go_kr_usage": tools.datagokr_budget.usage()}   # 오늘 서비스별 호출 수 · 상한


@app.get("/api/events", tags=["health"], summary="그달의 천문현상과 그날 달의 위상 (홈 화면 캘린더)")
def events(month: str | None = None):
    """month=YYYY-MM (생략하면 이번 달, KST)"""
    today = tools.today_kst()
    try:
        y, m = (map(int, month.split("-")) if month else (today.year, today.month))
    except ValueError:
        return tools.fail("BAD_ARGUMENT", "month는 YYYY-MM 형식이어야 합니다.")
    return tools.month_events(y, m)


@app.get("/api/outlook", tags=["health"], summary="출발지 기준 앞으로 3일 밤의 어둡고 · 달 없고 · 맑은 시간")
def outlook(origin: str = "서울시청"):
    from datetime import timedelta

    from agent.judge import night_outlook
    o, err = tools._geocode(origin)
    if err:
        return err
    today = tools.today_kst()
    nights = []
    for i in range(3):
        night = (today + timedelta(days=i)).isoformat()
        dark = tools.run_tool("get_dark_window", lat=o["lat"], lon=o["lon"], night=night)
        sky = tools.run_tool("get_sky_forecast", lat=o["lat"], lon=o["lon"], night=night)
        n = night_outlook(today + timedelta(days=i), dark, sky)
        if n.get("moon_age") is not None:
            n["moon"] = tools.moon_phase(n["moon_age"])
        nights.append(n)
    best = max((n for n in nights if n.get("ok")), key=lambda n: n["observe_min"], default=None)
    return tools.ok({"origin": o, "nights": nights, "best": best["date"] if best and best["observe_min"] > 0 else None})


@app.get("/api/moon", tags=["health"], summary="오늘(KST) 달의 위상 — 천문연 월령으로 계산 (하루 한 번만 조회하고 재사용)")
def moon():
    today = tools.today_kst()
    age, err = tools._lunage(today)
    if err:
        return {"date": today.isoformat(), "ok": False, "error": err["error"]}
    return {"date": today.isoformat(), "ok": True, **tools.moon_phase(age)}
