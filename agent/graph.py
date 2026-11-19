"""메인 Agent 실행 흐름 (F3005 ~ F3011) — LangGraph

    analyze ─▶ plan ─▶ execute ─▶ judge ─▶ respond
       │         │                  │  ▲
       │         └──(Tool 없음)──▶  │  └ replan ◀┘  (충족 후보 0건, 상한 3회)
       └────(인사·저장·되묻기)────▶ respond

모델(LLM)은 분석 · 계획 · 응답 문장에만 쓰고, 조회 · 계산 · 판단 · 재계획은 코드가 한다.
각 단계의 진입 · 종료, Tool 호출, LLM 판단은 이벤트로 발행한다 (구독자를 모른다).
"""
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

import tools

from . import config
from .events import EventBus, bus as default_bus
from .judge import clean_venue, judge, prefilter
from .llm import LLM
from .memory import MemoryStore, memory as default_memory, merge_conditions
from .prompts import (CHAT_SYSTEM, FACT_SYSTEM, RESPOND_SYSTEM, Analysis, Plan, analyze_system,
                      plan_system)

WEEKDAY_KO = "월화수목금토일"
FATAL = ("INVALID_KEY", "UPSTREAM_ERROR")      # 다시 해도 결과가 같거나 일시 장애 → 재계획하지 않는다
GENERIC_WORDS = r"밴드|공연|콘서트|라이브|뮤지컬|연극|클래식|힙합|인디|록|재즈|음악|페스티벌|축제|추천|[\s,·/]"
SAVE_WORDS = ("저장", "확정", "담아", "이걸로", "그걸로", "번으로", "예약", "등록", "남겨")
COND_KEYS = ("date_from", "date_to", "start_after", "deadline", "budget", "genre", "region", "keyword", "perf_id")


class State(TypedDict, total=False):
    session_id: str
    run_id: str
    message: str
    intent: str
    intent_reason: str
    conditions: dict            # 사용자 조건 (기준 · 선호 · 제약)
    choice: int | None
    plan: list                  # [{tool, reason}]
    search: dict                # 실제로 조회할 조건 (재계획으로 넓어진다)
    relax_options: list         # 남은 완화 단계
    relaxed: list               # 적용한 완화 단계
    replans: int
    candidates: list
    details: dict               # perf_id → Tool 결과 (재계획 때 재사용)
    venues: dict                # venue_name → Tool 결과 (재사용)
    searches: dict              # 목록 조회 인자 → Tool 결과 (재사용)
    fits: list
    excluded: list
    facts: list
    tool_calls: list
    steps: list
    notices: list
    status: str                 # ok · need_info · no_key · error · tool_error · replan_limit · no_fit
    answer: str
    saved: dict | None


class ConcertAgent:
    def __init__(self, llm: LLM | None = None, bus: EventBus | None = None,
                 memory: MemoryStore | None = None, run_tool=None, plan_saver=None, check_lookup=None):
        self.llm = llm or LLM()
        self.bus = bus or default_bus
        self.memory = memory or default_memory
        self.run_tool = run_tool or tools.run_tool
        self.plan_saver = plan_saver            # 관람 계획 저장 함수 (서버가 주입)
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
        except Exception:
            return {"status": "error", "steps": self._leave(s, "analyze", "error", reason="LLM 호출 실패")}

        if a.intent == "save" and not any(w in s["message"] for w in SAVE_WORDS):
            # 저장은 되돌리기 어려운 동작이라, 저장을 뜻하는 말이 없으면 조건 변경(후속 요청)으로 본다
            self._emit(s, "decision", what="intent_corrected", value="plan", reason="저장을 뜻하는 말이 없음")
            a = a.model_copy(update={"intent": "plan", "is_followup": True,
                                     "reason": a.reason + " (저장을 뜻하는 말이 없어 조건 변경으로 처리)"})
        new = {k: getattr(a, k) for k in COND_KEYS}
        if new.get("keyword") and not re.sub(GENERIC_WORDS, "", new["keyword"]).strip():
            # '밴드 공연'처럼 일반 단어뿐인 키워드로 공연명을 검색하면 결과가 0건이 된다 → 버린다
            self._emit(s, "decision", what="keyword_dropped", value=new["keyword"], reason="공연명이 아닌 일반 단어")
            new["keyword"] = None
        cond = merge_conditions(mem.get("conditions"), new, a.is_followup) if a.intent in ("plan", "fact") else new
        cond["genre_by_user"] = bool(a.genre) or bool(a.is_followup and (mem.get("conditions") or {}).get("genre_by_user"))
        for k in ("date_from", "date_to"):                     # 형식이 틀린 날짜는 버린다 (지어내지 않음)
            if cond.get(k) and not tools.parse_date(cond[k]):
                cond[k] = None
        if cond.get("date_from") and not cond.get("date_to"):
            cond["date_to"] = cond["date_from"]
        if cond.get("date_from") and cond["date_to"] < cond["date_from"]:
            cond["date_from"], cond["date_to"] = cond["date_to"], cond["date_from"]

        self._emit(s, "decision", what="intent", value=a.intent, reason=a.reason, followup=a.is_followup)
        status = None
        if a.intent == "plan" and not cond.get("date_from"):
            status = "need_info"                                 # 날짜 없이는 계산할 기준이 없다 → Tool 전에 되묻기
        if a.intent == "fact" and not (cond.get("keyword") or cond.get("perf_id")):
            status = "need_info"
        out = {"intent": a.intent, "intent_reason": a.reason, "conditions": cond, "choice": a.choice,
               "steps": self._leave(s, "analyze", intent=a.intent, reason=a.reason,
                                    conditions={k: v for k, v in cond.items() if v not in (None, False)})}
        if status:
            out["status"] = status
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
        # 판단에 꼭 필요한 Tool 이 빠졌으면 코드가 보충한다 (모델이 지어낸 Tool 은 위에서 버렸다)
        if "search_performances" not in names and not cond.get("perf_id"):
            steps.insert(0, {"tool": "search_performances", "reason": "후보 공연 목록이 있어야 판단할 수 있음"})
            adjusted.append("search_performances")
        if "get_performance_detail" not in names and (s["intent"] == "fact" or cond.get("deadline")
                                                      or cond.get("budget") or s["intent"] == "plan"):
            steps.insert(1 if steps and steps[0]["tool"] == "search_performances" else 0,
                         {"tool": "get_performance_detail", "reason": "러닝타임·가격·시작 시각이 있어야 판단할 수 있음"})
            adjusted.append("get_performance_detail")
        if s["intent"] == "plan" and cond.get("deadline") and "search_venue" not in [x["tool"] for x in steps]:
            steps.append({"tool": "search_venue", "reason": "끝나야 하는 시각 판단에 역까지 도보 시간이 들어감"})
            adjusted.append("search_venue")
        order = {"search_performances": 0, "get_performance_detail": 1, "search_venue": 2}
        steps.sort(key=lambda x: order[x["tool"]])              # 앞선 Tool 의 출력이 다음 Tool 의 입력
        self._emit(s, "decision", what="plan", value=[x["tool"] for x in steps],
                   reason="; ".join(x["reason"] for x in steps), adjusted_by_code=adjusted)

        search = {"date_from": cond.get("date_from"), "date_to": cond.get("date_to"),
                  "region": cond.get("region"), "keyword": cond.get("keyword"),
                  "genre": cond.get("genre") or (config.DEFAULT_GENRE if s["intent"] == "plan" and not cond.get("keyword") else None)}
        relax = []
        if cond.get("region") in tools.DISTRICTS:
            sido = next(k for k, v in tools.SIDO.items() if v == tools.DISTRICTS[cond["region"]][0])
            relax.append({"kind": "region", "value": sido, "label": f"지역 {cond['region']} → {sido} 전체"})
        if cond.get("date_from"):
            relax.append({"kind": "dates", "value": 1, "label": "관람 날짜 앞뒤 하루씩 넓힘"})
        if not cond.get("genre_by_user") and search["genre"]:
            relax.append({"kind": "genre", "value": None, "label": f"장르 {search['genre']} → 전체 장르"})
        return {"plan": steps, "search": search, "relax_options": relax, "relaxed": [], "replans": 0,
                "details": {}, "venues": {}, "searches": {}, "notices": notices,
                "steps": self._leave(s, "plan", plan=[x["tool"] for x in steps], adjusted_by_code=adjusted)}

    # ── ③ Tool 호출과 결과 통합 (F3007) ──────────────────────
    def execute(self, s: State) -> dict:
        self._enter(s, "execute")
        plan = [x["tool"] for x in s["plan"]]
        search, cond = s["search"], s["conditions"]
        calls = list(s.get("tool_calls", []))
        details, venues = dict(s.get("details", {})), dict(s.get("venues", {}))
        searches = dict(s.get("searches", {}))
        notices = list(s.get("notices", []))
        candidates, fatal = [], None

        if "search_performances" in plan:
            genres = [search["genre"]] if search["genre"] else ([None] if search.get("keyword") else list(tools.GENRES))
            seen = set()
            for g in genres:
                args = {k: v for k, v in {"start_date": search["date_from"], "end_date": search["date_to"],
                                          "region": search["region"], "keyword": search["keyword"]}.items() if v}
                if g:
                    args["genre"] = g
                args["rows"] = 50
                key = json.dumps(args, sort_keys=True, ensure_ascii=False)
                if key in searches:
                    r = searches[key]                           # 재계획에서 같은 조건의 목록은 다시 부르지 않는다 (F3020 이 찾은 반복 호출)
                else:
                    r = searches[key] = self._call(s, calls, "search_performances", **args)
                if r["ok"]:
                    for n in r["data"]["notes"]:
                        if r["data"]["estimated"] and n not in notices:
                            notices.append(n)
                    for p in r["data"]["performances"]:
                        if p["perf_id"] not in seen:
                            seen.add(p["perf_id"]); candidates.append(p)
                elif r["error"]["code"] in FATAL:
                    fatal = r["error"]
                    break
        elif cond.get("perf_id"):
            candidates = [{"perf_id": cond["perf_id"], "name": cond["perf_id"]}]

        if config.FAULT == "repeat" and "search_performances" in plan and not fatal and calls:
            last = next(c for c in reversed(calls) if c["tool"] == "search_performances")
            self._call(s, calls, "search_performances", **last["args"])        # 검증용: 같은 입력으로 다시 부른다

        if not fatal and "get_performance_detail" in plan:
            cap = 5 if s["intent"] == "fact" else config.DETAIL_CAP
            order = prefilter(candidates, search) if search.get("date_from") else candidates
            # 재계획 때는 이미 조회한 상세를 다시 부르지 않는다. 새로 부르는 것은 상한까지
            todo = [p["perf_id"] for p in order if p["perf_id"] not in details][:cap]
            # 서로 독립인 상세 조회는 동시에 (NF3005). KOPIS 호출 간격은 tools.py 가 조절한다
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda pid: self._call(s, calls, "get_performance_detail", perf_id=pid), todo))
            for pid, r in zip(todo, results):
                details[pid] = r                                # 실패도 사유와 함께 남기고 다음 공연으로 진행
                if not r["ok"] and r["error"]["code"] == "INVALID_KEY" and fatal is None:
                    fatal = r["error"]                          # 키 오류만 전체를 멈춘다 (다른 공연도 같은 결과)

        if config.FAULT == "unplanned" and "search_venue" not in plan and candidates and not fatal:
            v = candidates[0].get("venue_name")
            if v:
                venues[v] = self._call(s, calls, "search_venue", venue_name=v)  # 검증용: 계획에 없던 호출

        if not fatal and "search_venue" in plan:
            budget = cond.get("budget")
            names = []
            for p in candidates:
                r = details.get(p["perf_id"])
                if not (r and r["ok"]):
                    continue
                if budget is not None and r["data"]["min_price"] is not None and r["data"]["min_price"] > budget:
                    continue
                v = r["data"].get("venue_name") or p.get("venue_name")
                if v and v not in venues and v not in names:
                    names.append(v)
            names = names[:config.VENUE_CAP]
            with ThreadPoolExecutor(max_workers=5) as pool:      # 실패해도 공연 판단은 계속
                for v, r in zip(names, pool.map(lambda v: self._call(s, calls, "search_venue", venue_name=v), names)):
                    venues[v] = r

        out = {"candidates": candidates, "details": details, "venues": venues, "searches": searches, "tool_calls": calls,
               "notices": notices,
               "steps": self._leave(s, "execute", "error" if fatal else "done", candidates=len(candidates),
                                    details=len(details), venues=len(venues),
                                    failed=[c["code"] for c in calls if not c["ok"] and c["round"] == s.get("replans", 0)])}
        if fatal:
            out["status"] = "tool_error"
            out["notices"] = notices + [fatal["message"]]
        return out

    # ── ④ 제약 판단 (F3008) ─────────────────────────────────
    def judge(self, s: State) -> dict:
        self._enter(s, "judge")
        if s.get("status") == "tool_error":
            return {"steps": self._leave(s, "judge", "skipped")}
        if s["intent"] == "fact":
            facts = []
            for p in s["candidates"]:
                r = s["details"].get(p["perf_id"])
                if r and r["ok"]:
                    d = r["data"]
                    v = s["venues"].get(d.get("venue_name"))
                    facts.append({k: d.get(k) for k in ("perf_id", "name", "runtime_min", "min_price", "max_price",
                                                         "price_raw", "schedule_raw", "period_from", "period_to",
                                                         "cast", "age", "poster")}
                                 | {"venue_name": clean_venue(d.get("venue_name")),
                                    "venue_address": v["data"]["venue"]["address"] if v and v["ok"] else None,
                                    "booking_url": (d.get("booking_links") or [{}])[0].get("url")})
                elif r:
                    facts.append({"perf_id": p["perf_id"], "name": p.get("name"), "error": r["error"]["code"]})
            return {"facts": facts, "steps": self._leave(s, "judge", facts=len(facts))}
        cond = dict(s["conditions"], date_from=s["search"]["date_from"], date_to=s["search"]["date_to"])
        fits, excluded = judge(s["candidates"], s["details"], s["venues"], cond)
        return {"fits": fits, "excluded": excluded,
                "steps": self._leave(s, "judge", fits=len(fits), excluded=len(excluded),
                                     criteria={k: cond.get(k) for k in ("deadline", "budget", "start_after")})}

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
        if opt["kind"] == "region":
            search["region"] = opt["value"]
        elif opt["kind"] == "dates":
            search["date_from"] = (date.fromisoformat(search["date_from"]) - timedelta(days=1)).isoformat()
            search["date_to"] = (date.fromisoformat(search["date_to"]) + timedelta(days=1)).isoformat()
        elif opt["kind"] == "genre":
            search["genre"] = None
        n = s.get("replans", 0) + 1
        self._emit(s, "replan", count=n, relaxed=opt["label"], reason="조건을 충족하는 공연이 0건",
                   reused_details=len(s.get("details", {})))
        steps = s.get("steps", []) + [{"step": "replan", "status": "done", "round": n,
                                        "info": {"relaxed": opt["label"], "reused_details": len(s.get("details", {}))}}]
        return {"search": search, "relax_options": opts, "relaxed": s.get("relaxed", []) + [opt["label"]],
                "replans": n, "steps": steps}

    # ── ⑥ 최종 응답 (F3011) ─────────────────────────────────
    def respond(self, s: State) -> dict:
        self._enter(s, "respond")
        status = s.get("status") or "ok"
        intent, cond = s.get("intent"), s.get("conditions") or {}
        notices = list(s.get("notices", []))
        saved = None

        if status == "no_key":
            answer = "LLM 키(GMS_API_KEY)가 설정되지 않았습니다. .env 에 키를 넣고 서버를 다시 켜 주세요."
        elif status == "error":
            answer = "요청을 처리하는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요."
        elif status == "need_info":
            answer = ("언제 보실 건가요? 관람 날짜를 알려 주시면 그날 공연 중에서 찾아 드릴게요."
                      if intent == "plan" else "어떤 공연인지 공연명이나 아티스트 이름을 알려 주세요.")
        elif status == "tool_error":
            code = next((c["code"] for c in reversed(s.get("tool_calls", [])) if not c["ok"]), None)
            blocked = next((n for n in notices if n == tools.BLOCKED_MSG), None)
            answer = ("외부 API 키가 없거나 잘못되어 공연 정보를 가져오지 못했습니다. .env 의 키를 확인해 주세요."
                      if code == "INVALID_KEY" else
                      "공연 정보(KOPIS)를 가져오지 못했습니다. " + blocked if blocked else
                      "공연 정보 서버가 응답하지 않습니다. 잠시 후 다시 시도해 주세요.")
        elif intent == "chat":
            answer = self._say(CHAT_SYSTEM, s["message"]) or "공연 관람 날짜, 지역, 끝나야 하는 시각, 예산을 말씀해 주세요."
        elif intent == "save":
            answer, saved = self._save(s)
        elif intent == "fact":
            if any("error" not in f for f in s.get("facts", [])):
                notices.append(config.SOLD_OUT_NOTE)
            payload = {"question": s["message"], "facts": s.get("facts", []), "notices": notices,
                       "excluded": [], "recommendations": [],
                       "sources": sorted({c["tool"] for c in s.get("tool_calls", []) if c["ok"]})}
            answer = (self._say(FACT_SYSTEM, json.dumps(payload, ensure_ascii=False)) or self._template(payload)
                      if payload["facts"] else "말씀하신 공연을 찾지 못했습니다. 공연명을 다시 확인해 주세요.")
        else:
            if intent == "plan" and not s.get("fits"):
                status = "replan_limit" if s.get("replans", 0) >= config.MAX_REPLAN else "no_fit"
                notices.append("조건을 모두 만족하는 공연을 찾지 못했습니다. 예산을 올리거나 끝나는 시각을 늦출 수 있는지 알려 주세요.")
            if any(f.get("walk_min") is not None for f in s.get("fits", [])):
                notices.append(config.WALK_SPEED_NOTE)
            if s.get("fits"):
                notices.append(config.SOLD_OUT_NOTE)       # 외부 API 로 확인할 수 없는 값은 지어내지 않고 밝힌다 (F3008)
            payload = {"conditions": {k: v for k, v in cond.items() if v not in (None, False)},
                       "criteria": ", ".join(c for c in (
                           f"종료 시각 + 가까운 역까지 도보 시간 ≤ {cond['deadline']}" if cond.get("deadline") else None,
                           f"최저가 ≤ {cond['budget']:,}원" if cond.get("budget") is not None else None,
                           f"시작 시각 ≥ {cond['start_after']}" if cond.get("start_after") else None,
                           "요청한 날짜에 공연") if c),
                       "recommendations": s.get("fits", [])[:5], "excluded": s.get("excluded", [])[:6],
                       "facts": s.get("facts", []), "replans": s.get("replans", 0),
                       "relaxed": s.get("relaxed", []), "notices": notices,
                       "sources": sorted({c["tool"] for c in s.get("tool_calls", []) if c["ok"]})}
            answer = self._say(RESPOND_SYSTEM, json.dumps(payload, ensure_ascii=False)) or self._template(payload)

        recs = s.get("fits", [])[:5]
        mem = {"last_message": s["message"], "last_answer": answer[:300]}
        if intent in ("plan", "fact") and status not in ("no_key", "error"):
            mem["conditions"] = cond
        if intent == "plan" and status == "ok":
            mem["recommendations"] = [{k: f.get(k) for k in ("perf_id", "name", "date", "start_time", "end_time",
                                                            "min_price", "venue_name")} for f in recs]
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
        lines = []
        for i, f in enumerate(p["recommendations"], 1):
            lines.append(f"{i}. {f['name']} — {f['date']} {f['start_time']}~{f['end_time']} ({f['runtime_min']}분), "
                         f"{(str(f['min_price']) + '원') if f['min_price'] is not None else '가격 확인 필요'}, {f['venue_name']}")
        for f in p["facts"]:
            lines.append(f"- {f.get('name')}: 러닝타임 {f.get('runtime_min')}분, 가격 {f.get('price_raw')}, 시각 {f.get('schedule_raw')}")
        lines += [f"제외: {x['name']} — {x['reason']}" for x in p["excluded"][:3]]
        lines += p["notices"]
        return "\n".join(lines) or "조건에 맞는 공연을 찾지 못했습니다."

    def _save(self, s: State):
        recs = self.memory.get(s["session_id"]).get("recommendations") or []
        idx = (s.get("choice") or 1) - 1
        if not recs:
            return "저장할 추천 공연이 없습니다. 먼저 관람 조건을 말씀해 주세요.", None
        if not 0 <= idx < len(recs):
            return f"추천은 1~{len(recs)}번까지 있습니다. 몇 번을 저장할까요?", None
        if self.plan_saver is None:
            return "저장소가 연결되어 있지 않아 저장하지 못했습니다.", None
        r = recs[idx]
        saved = self.plan_saver({"perf_id": r["perf_id"], "perf_nm": r["name"], "venue_name": r["venue_name"],
                                 "watch_date": r["date"], "start_time": r["start_time"],
                                 "end_time": r["end_time"], "price": r["min_price"]})
        plan, overlaps = saved["plan"], saved["overlaps"]
        msg = (f"관람 계획 #{plan['plan_id']}로 저장했습니다: {plan['perf_nm']}, {plan['watch_date']} "
               f"{plan['start_time']}~{plan['end_time']}.")
        if overlaps:
            msg += " 같은 날 시간이 겹치는 계획이 있습니다: " + ", ".join(
                f"#{o['plan_id']} {o['perf_nm']} {o['start_time']}~{o['end_time'] or '?'}" for o in overlaps)
        self._emit(s, "decision", what="save_plan", value=plan["plan_id"], overlaps=[o["plan_id"] for o in overlaps])
        return msg, saved

    # ── 그래프 ──────────────────────────────────────────────
    def _build(self):
        g = StateGraph(State)
        for name in ("analyze", "plan", "execute", "judge", "replan", "respond"):
            g.add_node(name, getattr(self, name))
        g.set_entry_point("analyze")
        g.add_conditional_edges("analyze", lambda s: "respond" if s.get("status") or s["intent"] in ("chat", "save")
                                else "plan", {"plan": "plan", "respond": "respond"})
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
                    tools._detail_cache.clear()  # 직전 실행에서 반복 호출이 있었으면 결과 재사용 캐시를 비우고 새로 시작
        try:
            s = self.graph.invoke(s0, {"recursion_limit": 40})
        except Exception:
            s = dict(s0, status="error", answer="요청을 처리하는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
        out = {"session_id": session_id, "run_id": run_id, "intent": s.get("intent"),
               "intent_reason": s.get("intent_reason"), "status": s.get("status", "ok"), "answer": s.get("answer", ""),
               "conditions": {k: v for k, v in (s.get("conditions") or {}).items() if v not in (None, False)},
               "plan": s.get("plan", []), "steps": s.get("steps", []), "tool_calls": s.get("tool_calls", []),
               "replans": s.get("replans", 0), "relaxed": s.get("relaxed", []),
               "recommendations": s.get("fits", [])[:5], "excluded": s.get("excluded", [])[:10],
               "facts": s.get("facts", []), "notices": s.get("notices", []), "saved": s.get("saved"),
               "previous_check": previous,
               "llm_calls": self.llm.calls - calls0, "elapsed_ms": round((time.perf_counter() - t) * 1000)}
        self.bus.publish(session_id, run_id, "run_end", status=out["status"], replans=out["replans"],
                         llm_calls=out["llm_calls"], elapsed_ms=out["elapsed_ms"])
        return out
