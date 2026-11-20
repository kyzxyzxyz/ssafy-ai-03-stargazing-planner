"""메인 Agent · 판단 · 이벤트 · 로깅 Agent · 저장소 시험 — LLM 과 외부 API 는 가짜로 바꿔 끼운다
    python -m unittest discover -s tests -v   (stargazing_planner 폴더에서)
"""
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import config  # noqa: E402
from agent.events import EventBus  # noqa: E402
from agent.graph import StarAgent  # noqa: E402
from agent.judge import judge_site, moon_free, travel_minutes  # noqa: E402
from agent.logging_agent import LoggingAgent  # noqa: E402
from agent.memory import MemoryStore  # noqa: E402
from agent.prompts import Analysis, Plan, PlanStep  # noqa: E402

NIGHT = "2026-11-21"
N = date(2026, 11, 21)


def ok(data):
    return {"ok": True, "data": data}


def fail(code, msg=None):
    return {"ok": False, "error": {"code": code, "message": msg or code}}


class FakeLLM:
    """분석 결과를 정해 두고 돌려준다. 계획은 관측지 조회만 (나머지는 코드가 보충하는지 본다)"""
    available = True

    def __init__(self, plan_tools=("search_sites",), **analysis):
        self.analysis = analysis
        self.plan_tools = plan_tools
        self.calls = 0

    def structured(self, schema, system, user):
        self.calls += 1
        if schema is Analysis:
            base = {"intent": "plan", "reason": "테스트", "is_followup": False}
            return Analysis(**{**base, **self.analysis})
        return Plan(steps=[PlanStep(tool=t, reason="후보") for t in self.plan_tools])

    def text(self, system, user):
        self.calls += 1
        return "답변"


def site(i, km):
    return {"site_id": str(i), "name": f"천문대{i}", "lat": 37.5 + i * 0.1, "lon": 127.3, "distance_km": km,
            "address": f"주소{i}", "url": None}


def dark(dusk="18:50", dawn="05:49", rise="23:10", set_="13:02", rise_n=None, set_n="13:40", age=11.0):
    return ok({"date": NIGHT, "sunset": "17:21", "astro_dusk": dusk, "astro_dawn_next": dawn,
               "moon": {"rise": rise, "set": set_, "rise_next": rise_n, "set_next": set_n, "age": age}})


def sky(clear_until=24, night=NIGHT, cloudy="4"):
    hours = []
    for h in range(18, 30):
        day = night if h < 24 else "2026-11-22"
        hh = h % 24
        hours.append({"time": f"{day}T{hh:02d}:00", "sky": "1" if h < clear_until else cloudy,
                      "sky_label": None, "pty": "0", "pop": 10})
    return ok({"date": night, "hours": hours, "notes": []})


class FakeTools:
    def __init__(self, sites=None, darks=None, skies=None, site_err=None):
        self.sites = sites if sites is not None else [site(1, 40)]
        self.darks, self.skies, self.site_err = darks or {}, skies or {}, site_err
        self.log = []

    def __call__(self, name, **a):
        self.log.append((name, a))
        if name == "search_sites":
            if self.site_err:
                return fail(self.site_err)
            limit = a.get("max_km") or 100
            got = sorted([x for x in self.sites if x["distance_km"] <= limit], key=lambda x: x["distance_km"])[:a.get("rows", 15)]
            return ok({"origin": {"name": "강남역", "lat": 37.49, "lon": 127.02}, "notes": [], "sites": got}) if got \
                else fail("NO_RESULT", "반경 안에 관측지 없음")
        if name == "get_astro_events":
            return ok({"night": a["night"], "events": [{"date": a["night"], "time": "21:30", "event": "달과 토성의 근접"}]})
        if name == "get_month_events":
            return ok({"month": a["month"], "events": [{"date": "2026-12-14", "time": "08:00", "event": "쌍둥이자리 유성우 극대",
                                                        "moon": {"age": 4.6, "name": "초승달", "illumination": .2, "waxing": True}}]})
        if name == "get_site_amenities":
            return ok({"parking": {"name": "주차장", "distance_m": 120, "url": None, "kind": "주차장"}, "store": None,
                       "radius_m": 3000, "notes": []})
        if name == "get_bright_stars":
            return ok({"night": a["night"], "at": a["at"], "notes": [], "constellations": ["오리온자리"], "stars": [
                {"name": "시리우스", "constellation": "큰개자리", "kind": "별", "altitude": 36, "direction": "남", "magnitude": -1.46}]})
        if name == "get_visible_planets":
            return ok({"night": a["night"], "at": a["at"], "notes": [], "objects": [
                {"name": "목성", "constellation": "사자자리", "altitude": 40, "direction": "동", "magnitude": -2.1,
                 "naked_eye": True, "low": False}]})
        key = f"{a['lat']:.1f}|{a['night']}"
        if name == "get_dark_window":
            return self.darks.get(key, self.darks.get("*", dark()))
        return self.skies.get(key, self.skies.get("*", sky()))


def make(llm, tools_, bus=None):
    return StarAgent(llm=llm, bus=bus or EventBus(), memory=MemoryStore(), run_tool=tools_)


PLAN = dict(date_from=NIGHT, origin="강남역")


class JudgeTests(unittest.TestCase):
    def test_moon_free_tracks_rise_and_set(self):
        from datetime import datetime
        w = (datetime(2026, 11, 21, 18, 50), datetime(2026, 11, 22, 5, 49))
        free, _ = moon_free(w, N, {"rise": "23:10", "set": "13:02", "rise_next": None, "set_next": "13:40"})
        self.assertEqual([(s.strftime("%H:%M"), e.strftime("%H:%M")) for s, e in free], [("18:50", "23:10")])
        free, _ = moon_free(w, N, {"rise": "15:00", "set": None, "rise_next": "15:40", "set_next": "02:30"})
        self.assertEqual([(s.strftime("%H:%M"), e.strftime("%H:%M")) for s, e in free], [("02:30", "05:49")])
        free, note = moon_free(w, N, {"rise": "12:00", "set": None, "rise_next": "12:40", "set_next": None})
        self.assertEqual((free, note), ([], "달이 밤새 떠 있음"))

    def test_observe_window_with_clouds_and_end_by(self):
        r = judge_site(site(1, 40), N, dark(), sky(clear_until=22), {"end_by": "01:00", "min_minutes": 120}, False)
        self.assertTrue(r["fit"])
        self.assertEqual((r["start_time"], r["end_time"], r["observe_min"]), ("18:50", "22:00", 190))
        self.assertEqual(r["latest_depart"], "17:58")                     # 40km → 이동 추정 52분 앞
        r = judge_site(site(1, 40), N, dark(), sky(clear_until=20), {"min_minutes": 120}, False)
        self.assertFalse(r["fit"])
        self.assertIn("< 원하는 120분", r["reason"])

    def test_depart_after_and_travel_limit(self):
        r = judge_site(site(1, 80), N, dark(), sky(), {"depart_after": "20:00", "min_minutes": 60}, False)
        self.assertEqual(r["start_time"], "21:44")                       # 20:00 + 이동 추정 104분
        self.assertEqual(travel_minutes(80), 104)
        r = judge_site(site(1, 80), N, dark(), sky(), {"max_travel_min": 60}, False)
        self.assertIn("이동 추정", r["reason"])

    def test_missing_forecast_or_time_not_invented(self):
        r = judge_site(site(1, 40), N, dark(), fail("NO_DATA"), {}, False)
        self.assertFalse(r["fit"]); self.assertIn("예보가 없어", r["reason"])
        r = judge_site(site(1, 40), N, fail("NO_TIME"), sky(), {}, False)
        self.assertIn("천문박명 시각이 없어", r["reason"])

    def test_thin_moon_does_not_block(self):
        moon_all_night = dict(rise="12:00", set_=None, rise_n="12:40", set_n=None)
        self.assertFalse(judge_site(site(1, 40), N, dark(**moon_all_night, age=14.0), sky(), {}, False)["fit"])
        r = judge_site(site(1, 40), N, dark(**moon_all_night, age=2.0), sky(), {}, False)
        self.assertTrue(r["fit"]); self.assertIn("가는 달", r["moon_note"])        # 월령 2 → 떠 있어도 관측 가능

    def test_cloudy_allowed_when_relaxed(self):
        s = sky(clear_until=18, cloudy="3")
        self.assertFalse(judge_site(site(1, 40), N, dark(), s, {}, False)["fit"])
        self.assertTrue(judge_site(site(1, 40), N, dark(), s, {}, True)["fit"])


class PrepTests(unittest.TestCase):
    def test_prep_from_observing_hours(self):
        from datetime import datetime
        from agent.judge import prep_info
        hours = [{"time": f"2026-11-22T{h:02d}:00", "temp": t, "wind": w, "humidity": r}
                 for h, t, w, r in ((1, 1.0, 3.0, 70), (2, -1.0, 8.0, 88), (3, -2.0, 4.0, 90), (9, -9.0, 20.0, 99))]
        p = prep_info(hours, (datetime(2026, 11, 22, 1, 30), datetime(2026, 11, 22, 3, 30)))
        self.assertEqual(p["weather"], {"temp_min": -2.0, "temp_max": 1.0, "wind_max": 8.0, "humidity_max": 90})  # 9시는 관측 밖
        self.assertEqual(len(p["prep"]), 3)
        self.assertIn("핫팩", p["prep"][0])
        self.assertEqual(prep_info([{"time": "2026-11-22T01:00"}], (datetime(2026, 11, 22, 1), datetime(2026, 11, 22, 2)))["prep"], [])


class ScoreAndRecheckTests(unittest.TestCase):
    def test_score_parts_and_grade(self):
        from datetime import datetime
        from agent.judge import score_fit
        best = (datetime(2026, 11, 22, 1), datetime(2026, 11, 22, 5))
        hours = [{"time": f"2026-11-22T{h:02d}:00", "sky": "1"} for h in range(1, 5)]
        top = score_fit(240, hours, best, 0, 60)
        self.assertEqual((top["score"], top["grade"]), (5.0, "최고의 밤"))
        cloudy = score_fit(120, [dict(h, sky="3") for h in hours], best, 120, 100)
        self.assertEqual(cloudy["score_parts"], {"length": 1.0, "clarity": 0.0, "humidity": 0.0, "travel": 0.0})
        self.assertEqual(cloudy["grade"], "아쉬움")

    def test_fits_sorted_by_score(self):
        # 가까운 곳(이동 짧음)이 같은 관측 시간이면 먼저
        t = FakeTools(sites=[site(1, 90), site(2, 20)])
        r = make(FakeLLM(**PLAN), t).run("s", "q")
        self.assertEqual([f["name"] for f in r["recommendations"]][:2], ["천문대2", "천문대1"])
        self.assertGreater(r["recommendations"][0]["score"], r["recommendations"][1]["score"])

    def test_recheck_plan(self):
        from agent.judge import recheck_plan
        plan = {"plan_id": 1, "plan_date": NIGHT, "start_time": "19:00", "end_time": "22:00"}
        self.assertEqual(recheck_plan(plan, dark(), sky())["status"], "good")
        worse = recheck_plan(plan, dark(), sky(clear_until=20))            # 20시부터 흐림
        bad = recheck_plan(plan, dark(), sky(clear_until=19))
        self.assertEqual(bad["status"], "bad")
        self.assertEqual((worse["status"], worse["now_min"], worse["saved_min"]), ("worse", 60, 180))   # 1/3만 남음
        self.assertIn("20시", worse["note"])
        self.assertEqual(recheck_plan(plan, dark(), fail("NO_DATA"))["status"], "unknown")   # 예보 없으면 판단하지 않음

    def test_night_outlook(self):
        from agent.judge import night_outlook
        n = night_outlook(N, dark(), sky(clear_until=22))
        self.assertEqual((n["ok"], n["windows"]), (True, ["18:50~22:00"]))
        self.assertEqual(n["moon_up"], ["23:10~05:49"])                       # 달이 23:10에 떠서 새벽까지
        self.assertEqual(n["reason"], "달이 23:10에 뜨기 전까지 · 구름 · 비로 70분 빠짐")
        allnight = night_outlook(N, dark(rise="12:00", set_=None, rise_n="12:40", set_n=None), sky())
        self.assertEqual((allnight["observe_min"], allnight["reason"]), (0, "달이 밤새 떠 있어 하늘이 밝아요"))
        # 새벽에 달이 지지만 그 시간 예보가 없으면 '구름'이 아니라 '예보 없음'이라고 말한다
        late = dark(rise="12:00", set_=None, rise_n=None, set_n="05:00")
        sk = sky(); sk["data"]["hours"] = [h for h in sk["data"]["hours"] if h["time"][11:13] not in ("04", "05")]
        n = night_outlook(N, late, sk)
        self.assertEqual(n["no_forecast"], ["04:00~05:49"])
        self.assertIn("아직 예보가 없어", n["reason"])
        self.assertNotIn("구름", n["reason"])
        self.assertFalse(night_outlook(N, dark(), fail("NO_DATA"))["ok"])


class GraphTests(unittest.TestCase):
    def test_graph_nodes(self):
        g = make(FakeLLM(), FakeTools()).graph.get_graph()
        self.assertTrue({"analyze", "plan", "execute", "judge", "replan", "respond"} <= set(g.nodes))

    def test_happy_path_and_code_added_tools(self):
        r = make(FakeLLM(**PLAN, end_by="01:00"), FakeTools()).run("s", "내일 밤 강남역에서 새벽 1시까지")
        self.assertEqual(r["status"], "ok")
        self.assertEqual([p["tool"] for p in r["plan"]], ["search_sites", "get_dark_window", "get_sky_forecast"])
        plan_step = next(st for st in r["steps"] if st["step"] == "plan")
        self.assertEqual(plan_step["info"]["adjusted_by_code"], ["get_dark_window", "get_sky_forecast"])
        f = r["recommendations"][0]
        self.assertEqual((f["name"], f["start_time"], f["end_time"]), ("천문대1", "18:50", "23:10"))
        self.assertIn(config.TRAVEL_NOTE, r["notices"])

    def test_visible_planets_at_start_time_only_when_planned(self):
        t = FakeTools(sites=[site(i, 30 + i) for i in range(1, 8)])
        r = make(FakeLLM(plan_tools=("search_sites", "get_visible_planets", "get_bright_stars", "get_site_amenities"), **PLAN), t).run("s", "q")
        asked = [a for n, a in t.log if n == "get_visible_planets"]
        self.assertEqual(len(asked), 5)                               # 화면에 내놓는 추천 수만큼만
        f = r["recommendations"][0]
        self.assertEqual(asked[0]["at"], f["start_time"])            # 관측 시작 시각 기준
        self.assertEqual(f["planets"][0]["name"], "목성")
        self.assertEqual((f["stars"][0]["name"], f["constellations"]), ("시리우스", ["오리온자리"]))
        self.assertEqual(len([n for n, _ in t.log if n == "get_bright_stars"]), 5)
        self.assertEqual(f["amenities"]["parking"]["distance_m"], 120)
        self.assertIsNone(f["amenities"]["store"])
        self.assertIn("get_visible_planets", [c["tool"] for c in r["tool_calls"]])
        t2 = FakeTools()
        r2 = make(FakeLLM(**PLAN), t2).run("s", "q")
        self.assertNotIn("get_visible_planets", [n for n, _ in t2.log])  # 계획에 없으면 부르지 않는다
        self.assertNotIn("planets", r2["recommendations"][0])
        self.assertNotIn("stars", r2["recommendations"][0])

    def test_unsaid_times_are_dropped(self):
        # 모델이 '밤새 있어도 돼'에서 18:00 출발 · 2시간 관측을 지어내도 코드가 비운다
        bus = EventBus()
        r = make(FakeLLM(**PLAN, depart_after="18:00", min_minutes=120, max_travel_min=120), FakeTools(), bus).run(
            "s", "내일 밤 강남역에서 출발해서 2시간 안에 갈 수 있는 곳에서 별 보고 싶어. 밤새 있어도 돼")
        c = r["conditions"]
        self.assertIsNone(c.get("depart_after"))
        self.assertEqual(c["max_travel_min"], 120)           # '2시간 안'은 말했다
        self.assertIsNone(c.get("min_minutes"))              # 같은 "2시간"을 관측 시간으로도 쓰지 않는다
        self.assertNotIn("18:00", r["answer"])

    def test_llm_quota_is_explained(self):
        llm = FakeLLM(**PLAN)
        def boom(*a, **k):
            raise RuntimeError("Error code: 429 - insufficient_quota")
        llm.structured = boom
        t = FakeTools()
        r = make(llm, t).run("s", "내일 밤 강남역")
        self.assertEqual(r["status"], "error")
        self.assertIn("사용 한도", r["answer"])
        self.assertEqual(t.log, [])

    def test_event_question_without_origin(self):
        t, bus = FakeTools(), EventBus()
        r = make(FakeLLM(intent="event"), t, bus).run("s", "다음 유성우 언제 보면 좋아?")
        self.assertEqual(r["status"], "ok")
        self.assertEqual([n for n, _ in t.log], ["get_month_events", "get_month_events"])   # 이번 달 · 다음 달
        self.assertEqual([p["tool"] for p in r["plan"]], ["get_month_events"])
        self.assertEqual(r["facts"][0]["event"], "쌍둥이자리 유성우 극대")
        self.assertIn("lookup", [st["step"] for st in r["steps"]])

    def test_save_keeps_coordinates(self):
        saved = []
        a = make(FakeLLM(**PLAN), FakeTools())
        a.plan_saver = lambda p: saved.append(p) or {"plan": dict(p, plan_id=1, created_at="x"), "overlaps": []}
        a.run("s", "first")
        a.llm.analysis = {"intent": "save", "choice": 1}
        a.run("s", "1번 저장해 줘")
        self.assertEqual((saved[0]["lat"], saved[0]["lon"]), (37.6, 127.3))

    def test_widened_radius_checks_farther_sites(self):
        # 가까운 6곳이 모두 구름이면 반경을 넓힐 때 7 · 8번째 곳을 새로 본다 (같은 6곳만 다시 보지 않는다)
        sites = [site(i, 10 * i) for i in range(1, 9)]
        skies = {f"{37.5 + i * 0.1:.1f}|{NIGHT}": sky(clear_until=18) for i in range(1, 7)}
        skies["*"] = sky()
        t = FakeTools(sites=sites, skies=skies)
        r = make(FakeLLM(**PLAN, max_km=100), t).run("s", "강남역에서 100km 안")
        judged = {round(a["lat"], 1) for n, a in t.log if n == "get_dark_window"}
        self.assertIn(round(37.5 + 0.7, 1), judged)                       # 7번째 곳
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["recommendations"][0]["name"], "천문대7")
        judge_steps = [st for st in r["steps"] if st["step"] == "judge"]
        self.assertTrue(judge_steps[0]["info"]["reasons"])                # 제외 사유를 로그에 남긴다

    def test_greeting_skips_tools(self):
        t = FakeTools()
        r = make(FakeLLM(intent="chat"), t).run("s", "안녕")
        self.assertEqual((r["plan"], t.log), ([], []))

    def test_missing_origin_or_date_asks_first(self):
        t = FakeTools()
        r = make(FakeLLM(date_from=NIGHT), t).run("s", "토요일에 별 보고 싶어")
        self.assertEqual(r["status"], "need_info")
        self.assertIn("어디에서 출발", r["answer"])
        r = make(FakeLLM(origin="강남역"), t).run("s2", "강남에서 별 보러 갈래")
        self.assertIn("어느 날 밤", r["answer"])
        self.assertEqual(t.log, [])

    def test_replan_extends_date_then_radius_and_reuses(self):
        # 21일 밤은 흐리고, 22일 밤도 흐리고, 반경을 넓히면 먼 관측지는 맑다
        t = FakeTools(sites=[site(1, 40), site(5, 140)],
                      skies={"37.6|2026-11-21": sky(clear_until=18), "37.6|2026-11-22": sky(clear_until=18, night="2026-11-22"),
                             "*": sky()})
        r = make(FakeLLM(**PLAN, max_km=100), t).run("s", "강남역에서 100km 안")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["relaxed"], ["관측 날짜를 다음 날까지 넓힘", "반경을 1.5배로 넓힘"])
        self.assertEqual(r["recommendations"][0]["name"], "천문대5")
        keys = [(n, a.get("lat"), a.get("night")) for n, a in t.log if n != "search_sites"]
        self.assertEqual(len(keys), len(set(keys)))                       # 재계획 때 같은 조회를 다시 부르지 않음

    def test_replan_limit(self):
        t = FakeTools(skies={"*": sky(clear_until=18)})
        r = make(FakeLLM(**PLAN), t).run("s", "q")
        self.assertEqual((r["status"], r["replans"]), ("replan_limit", config.MAX_REPLAN))

    def test_one_failure_does_not_stop(self):
        t = FakeTools(sites=[site(1, 40), site(2, 50)], darks={"37.6|2026-11-21": fail("UPSTREAM_ERROR")})
        r = make(FakeLLM(**PLAN), t).run("s", "q")
        self.assertEqual([f["name"] for f in r["recommendations"]], ["천문대2"])
        self.assertTrue(any(x["name"] == "천문대1" for x in r["excluded"]))

    def test_invalid_key_stops_without_replan(self):
        t = FakeTools(darks={"*": fail("INVALID_KEY", "공공데이터포털 인증키가 아직 등록되지 않았습니다")})
        r = make(FakeLLM(**PLAN), t).run("s", "q")
        self.assertEqual((r["status"], r["replans"]), ("tool_error", 0))
        self.assertIn("등록되지 않", r["answer"])

    def test_no_llm_key(self):
        llm = FakeLLM(); llm.available = False
        r = make(llm, FakeTools()).run("s", "q")
        self.assertEqual(r["status"], "no_key")

    def test_followup_updates_only_changed(self):
        a = make(FakeLLM(**PLAN, end_by="01:00", min_minutes=90), FakeTools())
        a.run("s", "내일 밤 강남역, 새벽 1시까지 1시간 반은 보고 싶어")
        a.llm.analysis = {"is_followup": True, "date_from": "2026-11-22"}
        r = a.run("s", "하루 뒤로")
        self.assertEqual((r["conditions"]["date_from"], r["conditions"]["origin"], r["conditions"]["end_by"]),
                         ("2026-11-22", "강남역", "01:00"))

    def test_save_from_recommendation_and_guard(self):
        saved = []
        a = make(FakeLLM(**PLAN), FakeTools())
        a.plan_saver = lambda p: saved.append(p) or {"plan": dict(p, plan_id=7, created_at="x"), "overlaps": []}
        a.run("s", "first")
        a.llm.analysis = {"intent": "save", "choice": 1}
        r = a.run("s", "1번 저장해 줘")
        self.assertEqual((saved[0]["title"], saved[0]["plan_date"]), ("천문대1", NIGHT))
        self.assertIn("#7", r["answer"])
        a.llm.analysis = {"intent": "save"}
        a.run("s", "하루 뒤로 바꿔 줘")                                  # 저장을 뜻하는 말이 없으면 저장하지 않는다
        self.assertEqual(len(saved), 1)


class EventTests(unittest.TestCase):
    def test_events_and_logging_agent(self):
        bus, got = EventBus(), []
        LoggingAgent(save=got.append).start(bus)
        make(FakeLLM(**PLAN), FakeTools(), bus=bus).run("sA", "q")
        types = [e["type"] for e in got]
        self.assertEqual((types[0], types[-1]), ("run_start", "run_end"))
        for t in ("step_start", "step_end", "tool_call", "tool_result", "decision"):
            self.assertIn(t, types)
        self.assertTrue(all("elapsed_ms" in e["payload"] for e in got if e["type"] == "tool_result"))
        self.assertEqual({e["session_id"] for e in got}, {"sA"})

    def test_agent_works_without_or_with_broken_logger(self):
        bus = EventBus()
        r1 = make(FakeLLM(**PLAN), FakeTools(), bus=bus).run("s", "q")
        bus.subscribe(lambda e: 1 / 0)
        r2 = make(FakeLLM(**PLAN), FakeTools(), bus=bus).run("s", "q")
        self.assertEqual((r1["status"], r2["status"]), ("ok", "ok"))


class MonitorTests(unittest.TestCase):
    def run_with_logger(self, llm, tools_, fault=None, diagnose=None):
        bus, checks, diags = EventBus(), [], []
        la = LoggingAgent(save=lambda e: None, save_check=checks.append,
                          save_diagnosis=lambda r, st, t: diags.append((r, st, t)), diagnose=diagnose, background=False)
        la.start(bus)
        old, config.FAULT = config.FAULT, fault
        try:
            make(llm, tools_, bus=bus).run("m", "q")
        finally:
            config.FAULT = old
        return checks[-1], diags, la

    def test_normal_no_diagnosis(self):
        c, d, la = self.run_with_logger(FakeLLM(**PLAN), FakeTools(), diagnose=lambda *a: "진단")
        self.assertEqual((c["verdict"], d, la.diagnoses), ("normal", [], 0))

    def test_repeated_call(self):
        c, d, _ = self.run_with_logger(FakeLLM(**PLAN), FakeTools(), fault="repeat", diagnose=lambda *a: "진단")
        self.assertEqual([w["rule"] for w in c["warnings"]], ["repeated_call"])
        self.assertEqual(d[0][1], "done")

    def test_unplanned_tool(self):
        c, _, _ = self.run_with_logger(FakeLLM(intent="fact", origin="강남역", date_from=NIGHT), FakeTools(), fault="unplanned")
        self.assertEqual([w["rule"] for w in c["warnings"]], ["unplanned_tool"])

    def test_excessive_replan(self):
        c, _, _ = self.run_with_logger(FakeLLM(**PLAN), FakeTools(skies={"*": sky(clear_until=18)}))
        self.assertIn("excessive_replan", [w["rule"] for w in c["warnings"]])

    def test_unknown_when_evidence_missing(self):
        from agent.monitor import check_run
        r = check_run([{"seq": 1, "type": "run_start", "payload": {}},
                       {"seq": 2, "type": "tool_call", "payload": {"tool": "search_sites", "args": {}}}])
        self.assertEqual(r["verdict"], "unknown")


class PlanStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DB_PATH"] = os.path.join(self.tmp.name, "t.db")
        import importlib
        import app.db as db
        self.db = importlib.reload(db)
        self.db.init()

    def tearDown(self):
        os.environ.pop("DB_PATH", None)
        self.tmp.cleanup()

    def test_coordinates_saved_and_ics_export(self):
        from fastapi.testclient import TestClient
        import importlib
        import app.api.plans as plans_api
        importlib.reload(plans_api)
        from fastapi import FastAPI
        app = FastAPI(); app.include_router(plans_api.router)
        c = TestClient(app)
        r = c.post("/api/plans", json={"title": "천문대, A", "plan_date": NIGHT, "start_time": "22:00", "end_time": "02:00",
                                       "place": "경기 양주시", "note": "늦어도 21:10 출발", "lat": 37.7, "lon": 127.0})
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.json()["plan"]["lat"], r.json()["plan"]["lon"]), (37.7, 127.0))
        ics = c.get("/api/plans/export.ics").text
        self.assertIn("DTSTART;TZID=Asia/Seoul:20261121T220000", ics)
        self.assertIn("DTEND;TZID=Asia/Seoul:20261122T020000", ics)      # 자정을 넘기면 다음 날
        self.assertIn("SUMMARY:별 관측 · 천문대\\, A", ics)              # 쉼표는 이스케이프
        self.assertIn("TRIGGER:-PT60M", ics)
        self.assertEqual(c.get("/api/plans/export.ics?plan_id=999").status_code, 404)

    def test_old_db_gets_coordinate_columns(self):
        import sqlite3
        path = os.environ["DB_PATH"] + ".old"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE plans (plan_id INTEGER PRIMARY KEY AUTOINCREMENT, place_id TEXT, title TEXT NOT NULL, place TEXT,"
                    " plan_date TEXT NOT NULL, start_time TEXT, end_time TEXT, note TEXT, created_at TEXT NOT NULL)")
        con.commit(); con.close()
        os.environ["DB_PATH"] = path
        import importlib
        db = importlib.reload(self.db)
        db.init()
        saved = db.create_plan({"title": "B", "plan_date": NIGHT, "lat": 37.1, "lon": 127.1})
        self.assertEqual(saved["plan"]["lat"], 37.1)

    def test_overnight_overlap(self):
        a = self.db.create_plan({"title": "A", "plan_date": NIGHT, "start_time": "21:00", "end_time": "02:00"})
        b = self.db.create_plan({"title": "B", "plan_date": NIGHT, "start_time": "01:00", "end_time": "03:00"})
        c = self.db.create_plan({"title": "C", "plan_date": NIGHT, "start_time": "19:00", "end_time": "21:00"})
        self.assertEqual(a["overlaps"], [])
        self.assertEqual([o["title"] for o in b["overlaps"]], ["A"])        # 자정을 넘긴 관측끼리도 겹침
        self.assertEqual(c["overlaps"], [])                                   # 21:00 끝과 21:00 시작은 안 겹침
        self.assertTrue(b["plan"]["created_at"])

    def test_update_delete_and_logs(self):
        p = self.db.create_plan({"title": "A", "plan_date": NIGHT})["plan"]
        self.assertEqual(self.db.update_plan(p["plan_id"], {"title": "A2", "plan_date": NIGHT})["plan"]["title"], "A2")
        self.assertTrue(self.db.delete_plan(p["plan_id"]))
        self.assertIsNone(self.db.get_plan(p["plan_id"]))
        for sid in ("s1", "s1", "s2"):
            self.db.append_event({"session_id": sid, "run_id": "r", "seq": 1, "ts": "t", "type": "x", "payload": {}})
        self.assertEqual({s["session_id"]: s["events"] for s in self.db.list_sessions()}, {"s1": 2, "s2": 1})
        self.assertFalse(any(n.startswith("update") and "log" in n for n in dir(self.db)))


if __name__ == "__main__":
    unittest.main()
