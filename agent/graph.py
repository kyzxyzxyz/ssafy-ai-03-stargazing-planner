"""메인 Agent 실행 흐름 (F3005 ~ F3011) — LangGraph

    analyze ─▶ plan ─▶ execute ─▶ judge ─▶ respond
       │         │                  │  ▲
       │         └──(Tool 없음)──▶  │  └ replan ◀┘  (충족 0건, 상한 3회)
       └────(인사·저장·되묻기)────▶ respond

모델(LLM)은 분석 · 계획 · 응답 문장에만 쓰고, 조회 · 계산 · 판단 · 재계획은 코드가 한다.
각 단계의 진입 · 종료, Tool 호출, LLM 판단은 이벤트로 발행한다 (구독자를 모른다).
"""
import json
from collections import Counter
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

import tools

from . import config
from .events import EventBus, bus as default_bus
from .judge import moon_tonight, judge_site
from .grounding import drop_unsaid
from .llm import LLM
from .memory import MemoryStore, memory as default_memory, merge_conditions
from .prompts import CHAT_SYSTEM, EVENT_SYSTEM, FACT_SYSTEM, RESPOND_SYSTEM, Analysis, Plan, analyze_system, plan_system

WEEKDAY_KO = "월화수목금토일"
FATAL = ("INVALID_KEY", "QUOTA_EXCEEDED")                    # 다시 해도 같다 → 재계획하지 않는다
SAVE_WORDS = ("저장", "확정", "담아", "이걸로", "그걸로", "번으로", "예약", "등록", "남겨")
COND_KEYS = ("date_from", "date_to", "origin", "max_km", "max_travel_min", "depart_after", "end_by", "min_minutes")
ORDER = {"search_sites": 0, "get_dark_window": 1, "get_sky_forecast": 2, "get_astro_events": 3, "get_visible_planets": 4, "get_bright_stars": 5, "get_site_amenities": 6, "get_month_events": 7}
TOP_RECS = 5                                # 화면 · 답변에 내놓는 추천 수


class State(TypedDict, total=False):
    session_id: str
    run_id: str
    message: str
    intent: str
    intent_reason: str
    conditions: dict
    choice: int | None
    plan: list
    search: dict                # 실제로 조회할 조건 (재계획으로 넓어진다)
    relax_options: list
    relaxed: list
    replans: int
    origin: dict | None
    sites: list
    site_results: dict          # (origin, max_km) → search_sites 결과 (재사용)
    darks: dict                 # "site_id|night" → get_dark_window 결과 (재사용)
    skies: dict                 # "site_id|night" → get_sky_forecast 결과 (재사용)
    astros: dict                # night → get_astro_events 결과 (재사용, 판단에는 안 씀)
    fits: list
    excluded: list
    facts: list
    tool_calls: list
    steps: list
    notices: list
    status: str                 # ok · need_info · no_key · error · tool_error · replan_limit · no_fit
    answer: str
    saved: dict | None


def nights(search: dict) -> list[date]:
    d0 = date.fromisoformat(search["date_from"])
    d1 = date.fromisoformat(search.get("date_to") or search["date_from"])
    return [d0 + timedelta(days=i) for i in range(min((d1 - d0).days + 1, config.MAX_NIGHTS))]


class StarAgent:
    def __init__(self, llm: LLM | None = None, bus: EventBus | None = None,
                 memory: MemoryStore | None = None, run_tool=None, plan_saver=None, check_lookup=None):
        self.llm = llm or LLM()
        self.bus = bus or default_bus
        self.memory = memory or default_memory
        self.run_tool = run_tool or tools.run_tool
        self.plan_saver = plan_saver            # 관측 계획 저장 함수 (서버가 주입)
        self.check_lookup = check_lookup        # session_id → 로깅 Agent 의 직전 실행 판정 (F3020)
        self.graph = self._build()

    # ── 공통 도우미 ─────────────────────────────────────────
    def _emit(self, s: State, type: str, **payload):
        self.bus.publish(s["session_id"], s["run_id"], type, **payload)

    def _enter(self, s: State, step: str):
        self._emit(s, "step_start", step=step, round=s.get("replans", 0))

    def _leave(self, s: State, step: str, status: str = "done", **info) -> list:
        self._emit(s, "step_end", step=step, status=status, round=s.get("replans", 0), **info)
        return s.get("steps", []) + [{"step": step, "status": status, "round": s.get("replans", 0), "info": info}]

    def _call(self, s: State, calls: list, tool: str, **args) -> dict:
        self._emit(s, "tool_call", tool=tool, args=args, round=s.get("replans", 0))
        t = time.perf_counter()
        r = self.run_tool(tool, **args)
        ms = round((time.perf_counter() - t) * 1000)
        code = None if r["ok"] else r["error"]["code"]
        self._emit(s, "tool_result", tool=tool, ok=r["ok"], code=code, elapsed_ms=ms, round=s.get("replans", 0),
                   message=None if r["ok"] else r["error"]["message"])     # 실패 사유 (키는 들어가지 않는다)
        calls.append({"tool": tool, "args": args, "ok": r["ok"], "code": code, "elapsed_ms": ms,
                      "round": s.get("replans", 0)})
        return r

    # ── ① 요청 분석 (F3005) ─────────────────────────────────
    def analyze(self, s: State) -> dict:
        self._enter(s, "analyze")
        if not self.llm.available:
            return {"status": "no_key", "steps": self._leave(s, "analyze", "error", reason="GMS_API_KEY 없음")}
        mem = self.memory.get(s["session_id"])
        today = tools.today_kst()
        try:
            a: Analysis = self.llm.structured(
                Analysis, analyze_system(today.isoformat(), WEEKDAY_KO[today.weekday()] + "요일",
                                         mem.get("conditions"), mem.get("recommendations")), s["message"])
        except Exception as e:
            quota = "429" in str(e) or "quota" in str(e).lower() or "limit" in type(e).__name__.lower()
            reason = "LLM 사용 한도 초과" if quota else "LLM 호출 실패"
            return {"status": "error", "notices": [reason], "steps": self._leave(s, "analyze", "error", reason=reason)}

        if a.intent == "save" and not any(w in s["message"] for w in SAVE_WORDS):
            # 저장은 되돌리기 어려운 동작이라, 저장을 뜻하는 말이 없으면 조건 변경(후속 요청)으로 본다
            self._emit(s, "decision", what="intent_corrected", value="plan", reason="저장을 뜻하는 말이 없음")
            a = a.model_copy(update={"intent": "plan", "is_followup": True,
                                     "reason": a.reason + " (저장을 뜻하는 말이 없어 조건 변경으로 처리)"})
        new = {k: getattr(a, k) for k in COND_KEYS}
        new, dropped = drop_unsaid(s["message"], new)          # 말하지 않은 시각 · 시간 · 거리는 받지 않는다
        if dropped:
            self._emit(s, "decision", what="conditions_dropped", value=dropped,
                       reason="메시지에 그 값이 없어 모델이 지어낸 것으로 보고 비움")
        if new.get("date_from") and not new.get("date_to"):
            new["date_to"] = new["date_from"]                   # '하루 뒤로'처럼 시작 날짜만 바꾸면 끝 날짜도 따라간다
        cond = merge_conditions(mem.get("conditions"), new, a.is_followup) if a.intent in ("plan", "fact") else new
        for k in ("date_from", "date_to"):                     # 형식이 틀린 날짜는 버린다 (지어내지 않음)
            if cond.get(k) and not tools.parse_date(cond[k]):
                cond[k] = None
        if cond.get("date_from") and not cond.get("date_to"):
            cond["date_to"] = cond["date_from"]
        if cond.get("date_from") and cond["date_to"] < cond["date_from"]:
            cond["date_from"], cond["date_to"] = cond["date_to"], cond["date_from"]
        if cond.get("max_travel_min") and not cond.get("max_km"):
            # 시간으로 말한 거리는 이동 추정식을 거꾸로 써서 직선 반경으로 바꾼다 (판단은 이동 시간으로 다시 한다)
            cond["max_km"] = round(cond["max_travel_min"] / 60 * 60 / 1.3)

        self._emit(s, "decision", what="intent", value=a.intent, reason=a.reason, followup=a.is_followup)
        missing = []
        if a.intent in ("plan", "fact") and not cond.get("origin"):
            missing.append("origin")
        if a.intent == "plan" and not cond.get("date_from"):
            missing.append("date")
        out = {"intent": a.intent, "intent_reason": a.reason, "conditions": cond, "choice": a.choice,
               "steps": self._leave(s, "analyze", intent=a.intent, reason=a.reason,
                                    conditions={k: v for k, v in cond.items() if v not in (None, False)})}
        if missing:
            out["status"] = "need_info"
            out["notices"] = list(s.get("notices", [])) + [",".join(missing)]
        return out

    # ── ② 작업 계획 (F3006) ─────────────────────────────────
    def plan(self, s: State) -> dict:
        self._enter(s, "plan")
        cond, notices = s["conditions"], list(s.get("notices", []))
        req = {"intent": s["intent"], "message": s["message"],
               "conditions": {k: v for k, v in cond.items() if v not in (None, False)}}
        try:
            p: Plan = self.llm.structured(Plan, plan_system(tools.catalog()), json.dumps(req, ensure_ascii=False))
            steps, seen = [], set()
            for st in p.steps:
                if st.tool in tools.TOOLS and st.tool not in seen:
                    steps.append({"tool": st.tool, "reason": st.reason}); seen.add(st.tool)
        except Exception:
            steps = []
            notices.append("계획 수립 중 모델 호출이 실패해 기본 계획으로 진행했습니다.")
        names = [x["tool"] for x in steps]
        adjusted = []
        # 판단 계산식에 꼭 필요한 Tool 이 빠졌으면 코드가 보충한다 (모델이 지어낸 Tool 은 위에서 버렸다)
        need = ["search_sites", "get_dark_window"] + (["get_sky_forecast"] if s["intent"] == "plan" else [])
        for t in need:
            if t not in names:
                steps.append({"tool": t, "reason": {"search_sites": "관측지와 출발지 좌표가 있어야 계산할 수 있음",
                                                    "get_dark_window": "어두운 시간 · 달 시각이 판단의 기준",
                                                    "get_sky_forecast": "구름 · 비가 관측 가능 여부를 정함"}[t]})
                adjusted.append(t)
        steps.sort(key=lambda x: ORDER[x["tool"]])              # 앞선 Tool 의 출력(좌표)이 다음 Tool 의 입력
        self._emit(s, "decision", what="plan", value=[x["tool"] for x in steps],
                   reason="; ".join(x["reason"] for x in steps), adjusted_by_code=adjusted)

        search = {"date_from": cond.get("date_from") or tools.today_kst().isoformat(),
                  "date_to": cond.get("date_to") or cond.get("date_from") or tools.today_kst().isoformat(),
                  "origin": cond["origin"], "max_km": cond.get("max_km"), "allow_cloudy": False}
        relax = []
        if s["intent"] == "plan":
            last = tools.today_kst() + timedelta(days=config.FORECAST_DAYS)
            if date.fromisoformat(search["date_to"]) < last:
                relax.append({"kind": "dates", "label": "관측 날짜를 다음 날까지 넓힘"})
            relax.append({"kind": "radius", "label": "반경을 1.5배로 넓힘"})
            relax.append({"kind": "cloudy", "label": "'구름많음'인 시간도 허용"})
        return {"plan": steps, "search": search, "relax_options": relax, "relaxed": [], "replans": 0,
                "site_results": {}, "darks": {}, "skies": {}, "astros": {}, "notices": notices,
                "steps": self._leave(s, "plan", plan=[x["tool"] for x in steps], adjusted_by_code=adjusted)}

    # ── ③ Tool 호출과 결과 통합 (F3007) ──────────────────────
    def execute(self, s: State) -> dict:
        self._enter(s, "execute")
        plan, search = [x["tool"] for x in s["plan"]], s["search"]
        calls = list(s.get("tool_calls", []))
        site_results = dict(s.get("site_results", {}))
        darks, skies = dict(s.get("darks", {})), dict(s.get("skies", {}))
        astros = dict(s.get("astros", {}))
        notices = list(s.get("notices", []))
        fatal = None

        widened = bool(search.get("widened"))                  # 반경을 넓힌 재계획: 가까운 6곳은 이미 봤으니 그다음 곳들을 본다
        args = {"origin": search["origin"], "rows": 15 if widened else config.MAX_SITES}
        if search.get("max_km"):
            args["max_km"] = search["max_km"]
        key = json.dumps(args, sort_keys=True, ensure_ascii=False)
        if key in site_results:
            r = site_results[key]                               # 재계획에서 같은 조건은 다시 부르지 않는다
        else:
            r = site_results[key] = self._call(s, calls, "search_sites", **args)
        if config.FAULT == "repeat":
            self._call(s, calls, "search_sites", **args)        # 검증용: 같은 입력으로 다시 부른다
        origin, sites = None, []
        if r["ok"]:
            origin, sites = r["data"]["origin"], r["data"]["sites"]
            notices += [n for n in r["data"]["notes"] if n not in notices]
            if widened:
                prev = list(s.get("sites") or [])
                seen = {x["site_id"] for x in prev}
                new = [x for x in sites if x["site_id"] not in seen][:config.MAX_SITES]
                sites = prev + new                              # 이미 본 곳(조회는 재사용) + 넓힌 반경에서 새로 찾은 곳
                if not new:
                    note = "반경을 넓혀도 새 관측지가 없어 같은 후보로 다시 판단했습니다."
                    notices += [note] if note not in notices else []
        elif r["error"]["code"] in FATAL or r["error"]["code"] in ("NOT_FOUND", "UPSTREAM_ERROR"):
            fatal = r["error"]

        if s["intent"] == "fact" and origin:
            # 사실 조회는 출발지 자체의 하늘을 본다
            sites = [{"site_id": "origin", "name": origin["name"], "lat": origin["lat"], "lon": origin["lon"],
                      "distance_km": 0.0, "address": origin.get("address")}]

        jobs = []
        if not fatal:
            for site in sites:
                for night in nights(search):
                    k = f"{site['site_id']}|{night.isoformat()}"
                    if "get_dark_window" in plan and k not in darks:
                        jobs.append(("get_dark_window", k, site, night))
                    if "get_sky_forecast" in plan and k not in skies:
                        jobs.append(("get_sky_forecast", k, site, night))
        # 서로 독립인 조회는 둘씩 동시에 (호출 간격은 tools.py 가 지킨다)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda j: self._call(s, calls, j[0], lat=j[2]["lat"], lon=j[2]["lon"],
                                                         night=j[3].isoformat()), jobs))
        for (tool, k, _, _), res in zip(jobs, results):
            (darks if tool == "get_dark_window" else skies)[k] = res      # 실패도 사유와 함께 남긴다
            if not res["ok"] and res["error"]["code"] in FATAL and fatal is None:
                fatal = res["error"]
        if "get_astro_events" in plan and not fatal:            # 그날 밤 볼거리 (판단에는 안 쓰고 추천에 곁들인다)
            for night in nights(search):
                if night.isoformat() not in astros:
                    astros[night.isoformat()] = self._call(s, calls, "get_astro_events", night=night.isoformat())
        if config.FAULT == "unplanned" and "get_sky_forecast" not in plan and sites:
            self._call(s, calls, "get_sky_forecast", lat=sites[0]["lat"], lon=sites[0]["lon"],
                       night=search["date_from"])               # 검증용: 계획에 없던 호출

        out = {"origin": origin, "sites": sites, "site_results": site_results, "darks": darks, "skies": skies, "astros": astros,
               "tool_calls": calls, "notices": notices,
               "steps": self._leave(s, "execute", "error" if fatal else "done", sites=len(sites),
                                    nights=len(nights(search)),
                                    failed=[c["code"] for c in calls if not c["ok"] and c["round"] == s.get("replans", 0)])}
        if not r["ok"] and r["error"]["code"] == "NO_RESULT":
            out["notices"] = notices + [r["error"]["message"]]
        if fatal:
            out["status"] = "tool_error"
            out["notices"] = notices + [fatal["message"]]
        return out

    # ── ④ 제약 판단 (F3008) ─────────────────────────────────
    def judge(self, s: State) -> dict:
        self._enter(s, "judge")
        if s.get("status") == "tool_error":
            return {"steps": self._leave(s, "judge", "skipped")}
        search, cond = s["search"], s["conditions"]
        if s["intent"] == "fact":
            facts = []
            for site in s["sites"]:
                for night in nights(search):
                    k = f"{site['site_id']}|{night.isoformat()}"
                    d, sk = s["darks"].get(k), s["skies"].get(k)
                    fact = {"place": site["name"], "night": night.isoformat(),
                            "dark": d["data"] if d and d["ok"] else (d or {}).get("error"),
                            "sky": sk["data"]["hours"] if sk and sk["ok"] else (sk or {}).get("error")}
                    if d and d["ok"]:
                        fact["moon_tonight"] = moon_tonight(night, d["data"])   # 날짜가 붙은 달 사건 · 이 밤에 달이 뜬 시간
                    facts.append(fact)
            return {"facts": facts, "steps": self._leave(s, "judge", facts=len(facts))}
        fits, excluded = [], []
        for site in s["sites"]:
            for night in nights(search):
                k = f"{site['site_id']}|{night.isoformat()}"
                r = judge_site(site, night, s["darks"].get(k), s["skies"].get(k), cond, search.get("allow_cloudy", False))
                (fits if r["fit"] else excluded).append(r)
        fits.sort(key=lambda f: (-f["score"], -f["observe_min"], f["distance_km"]))     # 점수 → 관측 시간 → 거리
        for f in fits:
            a = s.get("astros", {}).get(f["date"])
            f["events"] = a["data"]["events"] if a and a["ok"] else []
        calls = list(s.get("tool_calls", []))
        planned = [x["tool"] for x in s["plan"]]
        # 보이는 행성 · 별은 관측 시작 시각이 정해져야 물을 수 있어 판단 뒤에 부른다 (판단에는 쓰지 않고 추천에 곁들인다)
        where = {x["site_id"]: x for x in s["sites"]}
        for f in (fits[:TOP_RECS] if fits else []):
            site = where[f["site_id"]]
            if "get_visible_planets" in planned:
                r = self._call(s, calls, "get_visible_planets", lat=site["lat"], lon=site["lon"],
                               night=f["date"], at=f["start_time"])
                f["planets"] = r["data"]["objects"] if r["ok"] else []
            if "get_bright_stars" in planned:
                r = self._call(s, calls, "get_bright_stars", lat=site["lat"], lon=site["lon"],
                               night=f["date"], at=f["start_time"])
                f["stars"] = r["data"]["stars"] if r["ok"] else []
                f["constellations"] = r["data"]["constellations"] if r["ok"] else []
                f["milky_way"] = r["data"].get("milky_way") if r["ok"] else None
            if "get_site_amenities" in planned:
                r = self._call(s, calls, "get_site_amenities", lat=site["lat"], lon=site["lon"])
                f["amenities"] = {k: r["data"][k] for k in ("parking", "store")} if r["ok"] else None
        return {"fits": fits, "excluded": excluded, "tool_calls": calls,
                "steps": self._leave(s, "judge", fits=len(fits), excluded=len(excluded),
                                     reasons=Counter(x["reason"].split(" — ")[0] for x in excluded).most_common(3),   # 대표 제외 사유
                                     criteria={k: cond.get(k) for k in ("end_by", "depart_after", "min_minutes", "max_travel_min")})}

    # ── 천문현상 질문: 이번 달 · 다음 달 천문현상을 조회 (출발지 불필요) ──
    def lookup(self, s: State) -> dict:
        self._enter(s, "lookup")
        today = tools.today_kst()
        d0 = date.fromisoformat(s["conditions"]["date_from"]) if (s.get("conditions") or {}).get("date_from") else today
        nxt = (d0.replace(day=28) + timedelta(days=4)).replace(day=1)
        months = [f"{d0:%Y-%m}", f"{nxt:%Y-%m}"]
        plan = [{"tool": "get_month_events", "reason": "천문현상 날짜와 그날 달 밝기를 확인"}]
        self._emit(s, "decision", what="plan", value=["get_month_events"], reason=plan[0]["reason"], adjusted_by_code=[])
        calls, events, notices = list(s.get("tool_calls", [])), [], list(s.get("notices", []))
        status = None
        for mo in months:
            r = self._call(s, calls, "get_month_events", month=mo)
            if r["ok"]:
                events += r["data"]["events"]
            elif r["error"]["code"] in FATAL:
                status = "tool_error"
                notices.append(r["error"]["message"])
                break
        out = {"plan": plan, "facts": events, "tool_calls": calls, "notices": notices,
               "steps": self._leave(s, "lookup", "error" if status else "done", events=len(events), months=months)}
        if status:
            out["status"] = status
        return out

    def after_judge(self, s: State) -> str:
        if s.get("status") == "tool_error" or s["intent"] != "plan" or s.get("fits"):
            return "respond"
        if s.get("replans", 0) >= config.MAX_REPLAN or not s.get("relax_options"):
            return "respond"
        return "replan"

    # ── ⑤ 재계획 (F3009) ────────────────────────────────────
    def replan(self, s: State) -> dict:
        opts = list(s["relax_options"])
        opt = opts.pop(0)
        search = dict(s["search"])
        if opt["kind"] == "dates":
            search["date_to"] = (date.fromisoformat(search["date_to"]) + timedelta(days=1)).isoformat()
        elif opt["kind"] == "radius":
            search["max_km"] = round((search.get("max_km") or tools.DEFAULT_MAX_KM) * 1.5)
            search["widened"] = True
        elif opt["kind"] == "cloudy":
            search["allow_cloudy"] = True
        n = s.get("replans", 0) + 1
        reused = len(s.get("darks", {})) + len(s.get("skies", {}))
        self._emit(s, "replan", count=n, relaxed=opt["label"], reason="조건을 충족하는 관측 계획이 0건",
                   reused_details=reused)
        steps = s.get("steps", []) + [{"step": "replan", "status": "done", "round": n,
                                        "info": {"relaxed": opt["label"], "reused_details": reused}}]
        return {"search": search, "relax_options": opts, "relaxed": s.get("relaxed", []) + [opt["label"]],
                "replans": n, "steps": steps}

    # ── ⑥ 최종 응답 (F3011) ─────────────────────────────────
    def respond(self, s: State) -> dict:
        self._enter(s, "respond")
        status = s.get("status") or "ok"
        intent, cond = s.get("intent"), s.get("conditions") or {}
        notices = [n for n in s.get("notices", []) if n not in ("origin", "date", "origin,date")]
        saved = None

        if status == "no_key":
            answer = "LLM 키(GMS_API_KEY)가 설정되지 않았습니다. .env 에 키를 넣고 서버를 다시 켜 주세요."
        elif status == "error":
            answer = ("LLM(GMS) 사용 한도를 넘어 요청을 처리하지 못했습니다. 한도가 풀리거나 다른 키를 넣은 뒤 다시 시도해 주세요."
                      if "LLM 사용 한도 초과" in notices else "요청을 처리하는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
        elif status == "need_info":
            miss = (s.get("notices") or [""])[-1]
            ask = []
            if "origin" in miss:
                ask.append("어디에서 출발하시나요? (예: 강남역)")
            if "date" in miss:
                ask.append("어느 날 밤에 보실 건가요? (예보는 약 3일 뒤까지 있습니다)")
            answer = " ".join(ask) or "출발지와 날짜를 알려 주세요."
        elif status == "tool_error":
            code = next((c["code"] for c in reversed(s.get("tool_calls", [])) if not c["ok"]), None)
            answer = ("외부 API 키가 없거나 아직 등록되지 않아 정보를 가져오지 못했습니다. " + (notices[-1] if notices else "")
                      if code == "INVALID_KEY" else (notices[-1] if notices else "외부 서비스가 응답하지 않습니다. 잠시 후 다시 시도해 주세요."))
        elif intent == "chat":
            answer = self._say(CHAT_SYSTEM, s["message"]) or "출발지, 날짜, 몇 시까지 볼 수 있는지 말씀해 주세요."
        elif intent == "save":
            answer, saved = self._save(s)
        elif intent == "event":
            payload = {"question": s["message"], "today": tools.today_kst().isoformat(), "events": s.get("facts", [])}
            answer = self._say(EVENT_SYSTEM, json.dumps(payload, ensure_ascii=False)) or "\n".join(
                f"{e['date']} {e['time'] or ''} {e['event']}" for e in s.get("facts", [])[:10]) or "천문현상을 찾지 못했습니다."
        elif intent == "fact":
            payload = {"question": s["message"], "facts": s.get("facts", []), "notices": notices}
            answer = self._say(FACT_SYSTEM, json.dumps(payload, ensure_ascii=False)) or json.dumps(s.get("facts", []), ensure_ascii=False)[:500]
        else:
            fits = s.get("fits", [])
            if not fits:
                status = "replan_limit" if s.get("replans", 0) >= config.MAX_REPLAN else "no_fit"
                notices.append("조건을 모두 만족하는 밤을 찾지 못했습니다. 관측 시간을 줄이거나 더 멀리, 다른 날도 괜찮은지 알려 주세요.")
            else:
                notices.append(config.TRAVEL_NOTE)
            payload = {"conditions": {k: v for k, v in cond.items() if v not in (None, False)},
                       "criteria": ", ".join(c for c in (
                           "천문박명이 끝난 뒤 어두운 시간", "달이 진 시간",
                           "하늘 상태 맑음" + (" 또는 구름많음" if s["search"].get("allow_cloudy") else "") + f" · 강수확률 {30}% 이하",
                           f"{cond['end_by']}까지" if cond.get("end_by") else None,
                           f"{cond['depart_after']} 출발 + 이동 추정 뒤부터" if cond.get("depart_after") else None,
                           f"관측 {cond.get('min_minutes') or 60}분 이상") if c),
                       "recommendations": [{k: f.get(k) for k in ("name", "date", "start_time", "end_time", "observe_min",
                                                                  "distance_km", "travel_min_est", "moon_note", "events", "planets", "stars", "constellations", "weather", "prep", "amenities",
                                                                  "score", "grade", "milky_way")} for f in fits[:TOP_RECS]],
                       "excluded": [{k: x.get(k) for k in ("name", "date", "reason")} for x in s.get("excluded", [])[:6]],
                       "replans": s.get("replans", 0), "relaxed": s.get("relaxed", []), "notices": notices}
            answer = self._say(RESPOND_SYSTEM, json.dumps(payload, ensure_ascii=False)) or self._template(payload)

        recs = s.get("fits", [])[:TOP_RECS]
        mem = {"last_message": s["message"], "last_answer": answer[:300]}
        if intent in ("plan", "fact") and status not in ("no_key", "error"):
            mem["conditions"] = cond
        if intent == "plan" and status == "ok":
            mem["recommendations"] = [{k: f.get(k) for k in ("site_id", "name", "address", "date", "start_time",
                                                            "end_time", "latest_depart", "lat", "lon")} for f in recs]
        self.memory.update(s["session_id"], **mem)
        return {"status": status, "answer": answer, "notices": notices, "saved": saved,
                "steps": self._leave(s, "respond", status=status)}

    def _say(self, system: str, user: str) -> str | None:
        try:
            return self.llm.text(system, user)
        except Exception:
            return None

    @staticmethod
    def _template(p: dict) -> str:
        lines = [f"{i}. {f['name']} · {f['date']} · {f['start_time']}~{f['end_time']} ({f['observe_min']}분)"
                 for i, f in enumerate(p["recommendations"], 1)]
        lines += [f"제외: {x['name']} {x['date']} — {x['reason']}" for x in p["excluded"][:3]]
        return "\n".join(lines + p["notices"]) or "조건에 맞는 관측 계획을 찾지 못했습니다."

    def _save(self, s: State):
        recs = self.memory.get(s["session_id"]).get("recommendations") or []
        idx = (s.get("choice") or 1) - 1
        if not recs:
            return "저장할 추천이 없습니다. 먼저 출발지와 날짜를 말씀해 주세요.", None
        if not 0 <= idx < len(recs):
            return f"추천은 1~{len(recs)}번까지 있습니다. 몇 번을 저장할까요?", None
        if self.plan_saver is None:
            return "저장소가 연결되어 있지 않아 저장하지 못했습니다.", None
        r = recs[idx]
        end = r["end_time"]
        saved = self.plan_saver({"place_id": r["site_id"], "title": r["name"], "place": r.get("address"),
                                 "plan_date": r["date"], "start_time": r["start_time"],
                                 "end_time": end if end > r["start_time"] else None,
                                 "note": f"늦어도 {r['latest_depart']} 출발 (이동 추정)" if r.get("latest_depart") else None,
                                 "lat": r.get("lat"), "lon": r.get("lon")})
        plan, overlaps = saved["plan"], saved["overlaps"]
        msg = f"관측 계획 #{plan['plan_id']}로 저장했습니다: {plan['title']}, {plan['plan_date']} 밤 {r['start_time']}~{r['end_time']}."
        if overlaps:
            msg += " 같은 날 시간이 겹치는 계획이 있습니다: " + ", ".join(
                f"#{o['plan_id']} {o['title']} {o['start_time']}~{o['end_time'] or '?'}" for o in overlaps)
        self._emit(s, "decision", what="save_plan", value=plan["plan_id"], overlaps=[o["plan_id"] for o in overlaps])
        return msg, saved

    # ── 그래프 ──────────────────────────────────────────────
    def _build(self):
        g = StateGraph(State)
        for name in ("analyze", "plan", "execute", "judge", "replan", "lookup", "respond"):
            g.add_node(name, getattr(self, name))
        g.set_entry_point("analyze")
        g.add_conditional_edges("analyze", lambda s: "respond" if s.get("status") or s["intent"] in ("chat", "save")
                                else "lookup" if s["intent"] == "event" else "plan",
                                {"plan": "plan", "lookup": "lookup", "respond": "respond"})
        g.add_edge("lookup", "respond")
        g.add_conditional_edges("plan", lambda s: "execute" if s["plan"] else "respond",
                                {"execute": "execute", "respond": "respond"})
        g.add_edge("execute", "judge")
        g.add_conditional_edges("judge", self.after_judge, {"replan": "replan", "respond": "respond"})
        g.add_edge("replan", "execute")
        g.add_edge("respond", END)
        return g.compile()

    def run(self, session_id: str, message: str) -> dict[str, Any]:
        run_id = uuid.uuid4().hex[:12]
        s0: State = {"session_id": session_id, "run_id": run_id, "message": message,
                     "steps": [], "tool_calls": [], "notices": []}
        self.bus.publish(session_id, run_id, "run_start", message=message)
        t, calls0 = time.perf_counter(), self.llm.calls
        previous = None
        if self.check_lookup:                   # 로깅 Agent 의 판정을 참조한다 (판정은 로깅 Agent 가, 참조는 메인 Agent 가)
            try:
                prev = self.check_lookup(session_id)
            except Exception:
                prev = None
            if prev:
                previous = {"run_id": prev["run_id"], "verdict": prev["verdict"], "warnings": prev["warnings"],
                            "rules": [k for k, v in prev["rules"].items() if v["status"] == "warn"]}
                self.bus.publish(session_id, run_id, "decision", what="previous_check", value=previous["verdict"],
                                 reason=", ".join(previous["rules"]) or "경고 없음")
                if previous["verdict"] == "anomaly" and "repeated_call" in previous["rules"]:
                    tools.clear_caches()        # 직전 실행에서 반복 호출이 있었으면 결과 재사용 캐시를 비우고 새로 시작
        try:
            s = self.graph.invoke(s0, {"recursion_limit": 40})
        except Exception:
            s = dict(s0, status="error", answer="요청을 처리하는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
        out = {"session_id": session_id, "run_id": run_id, "intent": s.get("intent"),
               "intent_reason": s.get("intent_reason"), "status": s.get("status", "ok"), "answer": s.get("answer", ""),
               "conditions": {k: v for k, v in (s.get("conditions") or {}).items() if v not in (None, False)},
               "origin": s.get("origin"), "plan": s.get("plan", []), "steps": s.get("steps", []),
               "tool_calls": s.get("tool_calls", []), "replans": s.get("replans", 0), "relaxed": s.get("relaxed", []),
               "recommendations": s.get("fits", [])[:5], "excluded": s.get("excluded", [])[:10],
               "facts": s.get("facts", []), "notices": s.get("notices", []), "saved": s.get("saved"),
               "previous_check": previous,
               "llm_calls": self.llm.calls - calls0, "elapsed_ms": round((time.perf_counter() - t) * 1000)}
        self.bus.publish(session_id, run_id, "run_end", status=out["status"], replans=out["replans"],
                         llm_calls=out["llm_calls"], elapsed_ms=out["elapsed_ms"])
        return out
