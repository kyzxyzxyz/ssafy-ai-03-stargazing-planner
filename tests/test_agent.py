"""메인 Agent · 이벤트 · 로깅 Agent · 계획 저장 시험 — LLM 과 외부 API 는 가짜로 바꿔 끼운다
    python -m unittest discover -s tests -v   (concert_planner 폴더에서)
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import config  # noqa: E402
from agent.events import EventBus  # noqa: E402
from agent.graph import ConcertAgent  # noqa: E402
from agent.judge import judge  # noqa: E402
from agent.logging_agent import LoggingAgent  # noqa: E402
from agent.memory import MemoryStore  # noqa: E402
from agent.prompts import Analysis, Plan, PlanStep  # noqa: E402

SAT = "2026-11-21"


def ok(data):
    return {"ok": True, "data": data}


def fail(code):
    return {"ok": False, "error": {"code": code, "message": code}}


class FakeLLM:
    """분석 결과를 정해 두고 돌려준다. 계획은 목록·상세만 (공연장은 코드가 보충하는지 본다)"""
    available = True

    def __init__(self, **analysis):
        self.analysis = analysis
        self.calls = 0

    def structured(self, schema, system, user):
        self.calls += 1
        if schema is Analysis:
            base = {"intent": "plan", "reason": "테스트", "is_followup": False}
            return Analysis(**{**base, **self.analysis})
        return Plan(steps=[PlanStep(tool="search_performances", reason="후보"),
                           PlanStep(tool="get_performance_detail", reason="러닝타임")])

    def text(self, system, user):
        self.calls += 1
        return "답변"


def perf(pid, frm=SAT, to=SAT, venue="롤링홀"):
    return {"perf_id": pid, "name": f"공연{pid}", "period_from": frm, "period_to": to, "venue_name": venue}


def detail(pid, runtime=100, price=30000, sched=None):
    return ok({"perf_id": pid, "name": f"공연{pid}", "runtime_min": runtime, "min_price": price, "max_price": price,
               "price_raw": f"{price}원", "schedule": sched if sched is not None else {"토요일": ["18:00"]},
               "schedule_raw": "", "venue_name": "롤링홀", "booking_links": [], "age": None})


class FakeTools:
    def __init__(self, lists, details=None, venue=None):
        self.lists, self.details = lists, details or {}
        self.venue = venue or ok({"venue": {"address": "서울"}, "nearest_station": {"name": "상수역", "walk_min": 5}})
        self.log = []

    def __call__(self, name, **args):
        self.log.append((name, args))
        if name == "search_performances":
            key = (args.get("region"), args.get("genre"), args.get("start_date"))
            perfs = self.lists.get(key, self.lists.get("*", []))
            return ok({"performances": perfs, "notes": [], "estimated": False}) if perfs else fail("NO_DATA")
        if name == "get_performance_detail":
            return self.details.get(args["perf_id"], detail(args["perf_id"]))
        return self.venue


def make(llm, tools_, bus=None):
    return ConcertAgent(llm=llm, bus=bus or EventBus(), memory=MemoryStore(), run_tool=tools_)


class GraphTests(unittest.TestCase):
    def test_graph_nodes(self):
        g = make(FakeLLM(), FakeTools({})).graph.get_graph()
        self.assertTrue({"analyze", "plan", "execute", "judge", "replan", "respond"} <= set(g.nodes))

    def test_happy_path_and_code_added_venue(self):
        t = FakeTools({"*": [perf("PF1")]})
        r = make(FakeLLM(date_from=SAT, deadline="22:00", budget=70000, region="홍대"), t).run("s", "q")
        self.assertEqual(r["status"], "ok")
        self.assertEqual([p["tool"] for p in r["plan"]],
                         ["search_performances", "get_performance_detail", "search_venue"])  # 기한이 있어 코드가 보충
        f = r["recommendations"][0]
        self.assertEqual((f["start_time"], f["end_time"], f["walk_min"], f["latest_start"]), ("18:00", "19:40", 5, "20:15"))
        self.assertIn(config.SOLD_OUT_NOTE, r["notices"])           # 매진 여부는 확인 못 했다고 밝힌다

    def test_no_sold_out_note_without_recommendations(self):
        t = FakeTools({"*": [perf("PF1")]}, {"PF1": detail("PF1", price=90000)})
        r = make(FakeLLM(date_from=SAT, budget=1000, genre="대중음악"), t).run("s", "q")
        self.assertEqual(r["recommendations"], [])
        self.assertNotIn(config.SOLD_OUT_NOTE, r["notices"])

    def test_greeting_skips_tools(self):
        t = FakeTools({"*": [perf("PF1")]})
        r = make(FakeLLM(intent="chat"), t).run("s", "안녕")
        self.assertEqual(r["plan"], [])
        self.assertEqual(t.log, [])

    def test_missing_date_asks_before_tools(self):
        t = FakeTools({"*": [perf("PF1")]})
        r = make(FakeLLM(deadline="22:00"), t).run("s", "10시 전에 끝나는 공연")
        self.assertEqual(r["status"], "need_info")
        self.assertEqual(t.log, [])

    def test_replan_reuses_details_and_stops_at_limit(self):
        # 어떤 단계에서도 예산을 못 맞춘다 → 지역 · 기간 · 장르 3회 재계획 후 상한에서 멈춤
        lists = {"*": [perf("PF1"), perf("PF2")]}
        t = FakeTools(lists, {"PF1": detail("PF1", price=90000), "PF2": detail("PF2", price=90000)})
        r = make(FakeLLM(date_from=SAT, budget=5000, region="홍대"), t).run("s", "q")
        self.assertEqual(r["replans"], config.MAX_REPLAN)
        self.assertEqual(r["status"], "replan_limit")
        self.assertEqual(len(r["relaxed"]), 3)
        detail_calls = [a["perf_id"] for n, a in t.log if n == "get_performance_detail"]
        self.assertEqual(sorted(detail_calls), ["PF1", "PF2"])          # 재계획 때 같은 상세를 다시 부르지 않음
        search_args = [tuple(sorted(a.items())) for n, a in t.log if n == "search_performances"]
        self.assertEqual(len(search_args), len(set(search_args)))      # 같은 조건의 목록도 다시 부르지 않음 (S3 에서 발견)
        self.assertEqual({c["round"] for c in r["tool_calls"]}, {0, 1, 2, 3})

    def test_replan_finds_after_region_relax(self):
        lists = {("홍대", "대중음악", SAT): [perf("PF1")], ("서울", "대중음악", SAT): [perf("PF1"), perf("PF9")]}
        t = FakeTools(lists, {"PF1": detail("PF1", price=90000), "PF9": detail("PF9", price=20000)})
        r = make(FakeLLM(date_from=SAT, budget=30000, region="홍대"), t).run("s", "q")
        self.assertEqual((r["status"], r["replans"]), ("ok", 1))
        self.assertEqual(r["recommendations"][0]["perf_id"], "PF9")

    def test_detail_cap(self):
        t = FakeTools({"*": [perf(f"PF{i}") for i in range(40)]},
                      {f"PF{i}": detail(f"PF{i}", price=90000) for i in range(40)})
        r = make(FakeLLM(date_from=SAT, budget=5000, genre="대중음악"), t).run("s", "q")
        first_round = [c for c in r["tool_calls"] if c["tool"] == "get_performance_detail" and c["round"] == 0]
        self.assertEqual(len(first_round), config.DETAIL_CAP)

    def test_one_detail_failure_does_not_stop(self):
        t = FakeTools({"*": [perf("PF1"), perf("PF2")]}, {"PF1": fail("UPSTREAM_ERROR")})
        r = make(FakeLLM(date_from=SAT), t).run("s", "q")
        self.assertEqual(r["status"], "ok")
        self.assertEqual([f["perf_id"] for f in r["recommendations"]], ["PF2"])
        self.assertTrue(any(x["perf_id"] == "PF1" for x in r["excluded"]))

    def test_invalid_key_stops_without_replan(self):
        t = FakeTools({})
        t.lists = {}
        t.__class__ = type("KeyFail", (FakeTools,), {"__call__": lambda self, n, **a: fail("INVALID_KEY")})
        r = make(FakeLLM(date_from=SAT, region="홍대"), t).run("s", "q")
        self.assertEqual((r["status"], r["replans"]), ("tool_error", 0))

    def test_kopis_blocked_message_reaches_answer(self):
        import tools as T
        blocked = lambda name, **a: {"ok": False, "error": {"code": "UPSTREAM_ERROR", "message": T.BLOCKED_MSG}}
        r = make(FakeLLM(date_from=SAT, region="홍대"), blocked).run("s", "q")
        self.assertEqual((r["status"], r["replans"]), ("tool_error", 0))
        self.assertIn("잠시 막았습니다", r["answer"])

    def test_no_llm_key(self):
        llm = FakeLLM(); llm.available = False
        r = make(llm, FakeTools({})).run("s", "q")
        self.assertEqual(r["status"], "no_key")
        self.assertIn("GMS_API_KEY", r["answer"])

    def test_generic_keyword_dropped(self):
        t = FakeTools({"*": [perf("PF1")]})
        r = make(FakeLLM(date_from=SAT, keyword="밴드 공연"), t).run("s", "q")
        self.assertNotIn("keyword", r["conditions"])
        self.assertTrue(all("keyword" not in a for n, a in t.log if n == "search_performances"))
        r = make(FakeLLM(date_from=SAT, keyword="잔나비 콘서트"), FakeTools({"*": [perf("PF1")]})).run("s2", "q")
        self.assertEqual(r["conditions"]["keyword"], "잔나비 콘서트")             # 아티스트 이름은 남는다

    def test_followup_updates_only_changed(self):
        t = FakeTools({"*": [perf("PF1")]})
        a = make(FakeLLM(date_from=SAT, budget=70000, region="홍대", deadline="22:00"), t)
        a.run("s", "first")
        a.llm.analysis = {"is_followup": True, "budget": 30000}
        r = a.run("s", "예산만 3만 원으로")
        self.assertEqual((r["conditions"]["budget"], r["conditions"]["region"], r["conditions"]["deadline"]),
                         (30000, "홍대", "22:00"))

    def test_save_from_recommendation(self):
        saved = []
        t = FakeTools({"*": [perf("PF1")]})
        a = make(FakeLLM(date_from=SAT), t)
        a.plan_saver = lambda p: saved.append(p) or {"plan": dict(p, plan_id=7, created_at="x"), "overlaps": []}
        a.run("s", "first")
        a.llm.analysis = {"intent": "save", "choice": 1}
        r = a.run("s", "1번 저장해 줘")
        self.assertEqual(saved[0]["perf_id"], "PF1")
        self.assertIn("#7", r["answer"])


class EventTests(unittest.TestCase):
    def test_events_and_logging_agent(self):
        bus, saved = EventBus(), []
        LoggingAgent(save=saved.append).start(bus)
        r = make(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), bus=bus).run("sA", "q")
        types = [e["type"] for e in saved]
        self.assertEqual(types[0], "run_start"); self.assertEqual(types[-1], "run_end")
        for t in ("step_start", "step_end", "tool_call", "tool_result", "decision"):
            self.assertIn(t, types)
        intent = next(e for e in saved if e["type"] == "decision" and e["payload"]["what"] == "intent")
        self.assertEqual(intent["payload"]["reason"], "테스트")
        self.assertTrue(all("elapsed_ms" in e["payload"] for e in saved if e["type"] == "tool_result"))
        self.assertEqual({e["session_id"] for e in saved}, {"sA"})
        self.assertEqual([e["seq"] for e in saved], list(range(1, len(saved) + 1)))
        self.assertEqual(r["status"], "ok")

    def test_agent_works_without_or_with_broken_logger(self):
        bus = EventBus()
        r1 = make(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), bus=bus).run("s", "q")   # 구독자 없음
        bus.subscribe(lambda e: 1 / 0)                                                                # 고장 난 구독자
        r2 = make(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), bus=bus).run("s", "q")
        self.assertEqual((r1["status"], r2["status"]), ("ok", "ok"))

    def test_logging_agent_save_failure_counted(self):
        bus = EventBus()
        la = LoggingAgent(save=lambda e: 1 / 0); la.start(bus)
        bus.publish("s", "r", "x")
        self.assertEqual(la.failures, 1)


class MonitorTests(unittest.TestCase):
    """F3020 — 규칙 판정, 판정 불가, 이상일 때만 LLM 진단, 메인 Agent 의 참조"""

    def run_with_logger(self, llm, tools_, fault=None, diagnose=None, sid="m"):
        bus, checks, diags = EventBus(), [], []
        la = LoggingAgent(save=lambda e: None, save_check=checks.append,
                          save_diagnosis=lambda r, st, t: diags.append((r, st, t)), diagnose=diagnose, background=False)
        la.start(bus)
        old, config.FAULT = config.FAULT, fault
        try:
            make(llm, tools_, bus=bus).run(sid, "q")
        finally:
            config.FAULT = old
        return checks[-1], diags, la

    def test_normal_run_no_diagnosis(self):
        calls = []
        c, d, la = self.run_with_logger(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}),
                                        diagnose=lambda *a: calls.append(a) or "진단")
        self.assertEqual(c["verdict"], "normal")
        self.assertEqual((d, calls, la.diagnoses), ([], [], 0))          # 정상 실행에는 LLM 을 부르지 않는다

    def test_repeated_call_detected_and_diagnosed(self):
        c, d, _ = self.run_with_logger(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), fault="repeat",
                                       diagnose=lambda sys_, user: "계획 단계가 아니라 실행 단계에서 같은 목록 조회를 반복했습니다.")
        self.assertEqual(c["verdict"], "anomaly")
        self.assertEqual([w["rule"] for w in c["warnings"]], ["repeated_call"])
        self.assertEqual(d[0][1], "done")                                  # 진단은 판정과 따로 저장

    def test_unplanned_tool_detected(self):
        c, _, _ = self.run_with_logger(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), fault="unplanned")
        self.assertEqual([w["rule"] for w in c["warnings"]], ["unplanned_tool"])

    def test_excessive_replan_detected(self):
        t = FakeTools({"*": [perf("PF1")]}, {"PF1": detail("PF1", price=90000)})
        c, _, _ = self.run_with_logger(FakeLLM(date_from=SAT, budget=5000, region="홍대"), t)
        self.assertIn("excessive_replan", [w["rule"] for w in c["warnings"]])

    def test_diagnosis_failure_keeps_verdict(self):
        def boom(*a):
            raise RuntimeError
        c, d, _ = self.run_with_logger(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), fault="repeat", diagnose=boom)
        self.assertEqual((c["verdict"], d[0][1]), ("anomaly", "failed"))

    def test_missing_evidence_is_unknown_not_normal(self):
        from agent.monitor import check_run
        partial = [{"seq": 1, "type": "run_start", "payload": {}},
                   {"seq": 2, "type": "tool_call", "payload": {"tool": "search_venue", "args": {}}}]
        r = check_run(partial)
        self.assertEqual(r["verdict"], "unknown")
        self.assertEqual(r["rules"]["unplanned_tool"]["status"], "unknown")

    def test_main_agent_reads_previous_check(self):
        bus = EventBus()
        a = make(FakeLLM(date_from=SAT), FakeTools({"*": [perf("PF1")]}), bus=bus)
        a.check_lookup = lambda sid: {"run_id": "r0", "verdict": "anomaly", "warnings": 1,
                                      "rules": {"repeated_call": {"status": "warn"}}}
        seen = []
        bus.subscribe(seen.append)
        r = a.run("s", "q")
        self.assertEqual(r["previous_check"]["rules"], ["repeated_call"])
        self.assertTrue(any(e["type"] == "decision" and e["payload"]["what"] == "previous_check" for e in seen))


class JudgeTests(unittest.TestCase):
    def test_unknown_schedule_gives_latest_start(self):
        fits, ex = judge([perf("PF1")], {"PF1": detail("PF1", runtime=120, sched={})}, {},
                         {"date_from": SAT, "deadline": "21:00"})
        self.assertEqual(fits, [])
        self.assertIn("늦어도 19:00", ex[0]["reason"])

    def test_unknown_price_not_excluded_but_noted(self):
        fits, _ = judge([perf("PF1")], {"PF1": detail("PF1", price=None)}, {}, {"date_from": SAT, "budget": 1000})
        self.assertIn("가격을 확인할 수 없어", fits[0]["notes"][0])


class PlanStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DB_PATH"] = os.path.join(self.tmp.name, "t.db")
        import importlib
        import app.db as db
        self.db = importlib.reload(db)
        self.db.init()

    def tearDown(self):
        self.tmp.cleanup()

    def test_overlap_reported_but_saved(self):
        a = self.db.create_plan({"perf_nm": "A", "watch_date": SAT, "start_time": "18:00", "end_time": "20:00"})
        b = self.db.create_plan({"perf_nm": "B", "watch_date": SAT, "start_time": "19:30", "end_time": "21:00"})
        c = self.db.create_plan({"perf_nm": "C", "watch_date": SAT, "start_time": "20:00", "end_time": "21:00"})
        d = self.db.create_plan({"perf_nm": "D", "watch_date": "2026-11-22", "start_time": "19:00"})
        self.assertEqual(a["overlaps"], [])
        self.assertEqual([o["perf_nm"] for o in b["overlaps"]], ["A"])
        self.assertEqual([o["perf_nm"] for o in c["overlaps"]], ["B"])     # 20:00 종료와 20:00 시작은 겹치지 않음
        self.assertEqual(d["overlaps"], [])
        self.assertEqual(len(self.db.list_plans()), 4)
        self.assertTrue(b["plan"]["created_at"])

    def test_update_delete(self):
        p = self.db.create_plan({"perf_nm": "A", "watch_date": SAT})["plan"]
        self.assertEqual(self.db.update_plan(p["plan_id"], {"perf_nm": "A2", "watch_date": SAT})["plan"]["perf_nm"], "A2")
        self.assertTrue(self.db.delete_plan(p["plan_id"]))
        self.assertIsNone(self.db.get_plan(p["plan_id"]))
        self.assertIsNone(self.db.update_plan(999, {"perf_nm": "x", "watch_date": SAT}))

    def test_run_logs_by_session_no_update_function(self):
        for sid in ("s1", "s1", "s2"):
            self.db.append_event({"session_id": sid, "run_id": "r", "seq": 1, "ts": "t", "type": "x", "payload": {}})
        self.assertEqual({s["session_id"]: s["events"] for s in self.db.list_sessions()}, {"s1": 2, "s2": 1})
        self.assertTrue(self.db.delete_session("s1"))
        self.assertEqual(self.db.get_session_events("s1"), [])
        self.assertFalse(any(n.startswith("update") and "log" in n for n in dir(self.db)))


if __name__ == "__main__":
    unittest.main()
