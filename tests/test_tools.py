"""Tool 단위 시험 (F3001 ~ F3004) — 외부 API 는 가짜 응답으로 바꿔 끼운다.
키 없이도 돌아간다:   python -m unittest discover -s tests -v   (concert_planner 폴더에서)
"""
import os
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tools  # noqa: E402


class FakeRes:
    def __init__(self, body=None, status=200, content=None):
        self._body, self.status_code = body, status
        self.text = ""
        self.content = (content or "").encode("utf-8")

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


def xml(inner):
    return FakeRes(content=f'<?xml version="1.0" encoding="UTF-8"?><dbs>{inner}</dbs>')


LIST_XML = xml("""
<db><mt20id>PF100001</mt20id><prfnm>밴드A 단독 공연</prfnm><prfpdfrom>2026.11.21</prfpdfrom>
<prfpdto>2026.11.22</prfpdto><fcltynm>롤링홀 (롤링홀)</fcltynm><area>서울특별시</area>
<genrenm>대중음악</genrenm><prfstate>공연예정</prfstate></db>
<db><mt20id>PF100002</mt20id><prfnm>지난 공연</prfnm><prfpdfrom>2026.11.01</prfpdfrom>
<prfpdto>2026.11.02</prfpdto><fcltynm>어딘가</fcltynm><area></area><prfstate>공연완료</prfstate></db>
""")
DETAIL_XML = xml("""
<db><mt20id>PF100001</mt20id><prfnm>밴드A 단독 공연</prfnm><prfpdfrom>2026.11.21</prfpdfrom>
<prfpdto>2026.11.22</prfpdto><fcltynm>롤링홀 (롤링홀)</fcltynm><prfcast>밴드A</prfcast>
<prfruntime>1시간 40분</prfruntime><prfage>만 7세 이상</prfage>
<pcseguidance>스탠딩 66,000원, 지정석 77,000원</pcseguidance><genrenm>대중음악</genrenm>
<prfstate>공연예정</prfstate><dtguidance>토요일(18:00), 일요일(17:00)</dtguidance>
<relates><relate><relatenm>예매처</relatenm><relateurl>https://ticket.example/1</relateurl></relate></relates></db>
""")
KEY_ERR_XML = xml("<db><returncode>02</returncode><errmsg>SERVICE KEY IS NOT REGISTERED ERROR</errmsg></db>")

VENUE = {"documents": [{"place_name": "롤링홀", "road_address_name": "서울 마포구 어울마당로 35",
                        "address_name": "", "phone": "", "place_url": "http://place.map.kakao.com/1",
                        "x": "126.92", "y": "37.55"}]}
STATION = {"documents": [{"place_name": "상수역 6호선", "distance": "402"}]}

KEYS = {"KOPIS_API_KEY": "test", "KAKAO_REST_API_KEY": "test"}


@mock.patch.dict(os.environ, KEYS)
class ToolTests(unittest.TestCase):
    def setUp(self):
        tools._detail_cache.clear()                 # 결과 재사용 · 차단 대기가 시험끼리 섞이지 않게
        tools._list_cache.clear()
        tools._blocked_until = 0.0
        self._interval = tools.KOPIS_MIN_INTERVAL
        tools.KOPIS_MIN_INTERVAL = 0

    def tearDown(self):
        tools.KOPIS_MIN_INTERVAL = self._interval
        tools._blocked_until = 0.0

    def test_list_cache_reuses_same_query(self):
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            tools.run_tool("search_performances", region="홍대")
            tools.run_tool("search_performances", region="홍대")
            tools.run_tool("search_performances", region="부산")
        self.assertEqual(g.call_count, 2)                  # 같은 조건은 한 번만 부른다

    def test_cooldown_after_block_stops_calls(self):
        blocked = FakeRes(status=400, content="<H1>Request Blocked</H1>")
        with mock.patch("tools.requests.get", return_value=blocked), mock.patch("tools.time.sleep"):
            tools.run_tool("search_performances", region="홍대")
        with mock.patch("tools.requests.get", return_value=DETAIL_XML) as g:
            r = tools.run_tool("get_performance_detail", perf_id="PF100001")
        self.assertEqual((r["error"]["code"], g.call_count), ("UPSTREAM_ERROR", 0))   # 막힌 동안은 부르지 않는다
        self.assertEqual(r["error"]["message"], tools.BLOCKED_MSG)
        tools._blocked_until = 0.0
        with mock.patch("tools.requests.get", return_value=DETAIL_XML) as g:
            self.assertTrue(tools.run_tool("get_performance_detail", perf_id="PF100001")["ok"])   # 대기가 끝나면 다시 부른다

    def test_detail_cache_reuses_and_kopis_block_detected(self):
        with mock.patch("tools.requests.get", return_value=DETAIL_XML) as g:
            tools.run_tool("get_performance_detail", perf_id="PF100001")
            tools.run_tool("get_performance_detail", perf_id="PF100001")
        self.assertEqual(g.call_count, 1)
        blocked = FakeRes(status=400, content="<H1>Request Blocked</H1>")
        with mock.patch("tools.requests.get", return_value=blocked) as g, mock.patch("tools.time.sleep") as sl:
            r = tools.run_tool("search_performances")
        # 순간 차단은 더 길게 쉬고 다시 부르고(1.5초, 3초), 계속 막히면 실패로 돌려준다
        self.assertEqual((r["error"]["code"], g.call_count), ("UPSTREAM_ERROR", tools.KOPIS_RETRY + 1))
        self.assertEqual([c.args[0] for c in sl.call_args_list if c.args[0] >= 1], [1.5, 3.0])
        tools._blocked_until = 0.0
        ok_after = [blocked, DETAIL_XML]
        with mock.patch("tools.requests.get", side_effect=ok_after), mock.patch("tools.time.sleep"):
            self.assertTrue(tools.run_tool("get_performance_detail", perf_id="PF100009")["ok"])   # 한 번 막혀도 다시 불러 성공
        self.assertEqual(r["error"]["message"], tools.BLOCKED_MSG)

    # ── F3001 ──
    def test_catalog_only_name_description_parameters(self):
        cat = tools.catalog()
        self.assertEqual([c["name"] for c in cat],
                         ["search_performances", "get_performance_detail", "search_venue"])
        for c in cat:
            self.assertEqual(set(c), {"name", "description", "parameters"})
        self.assertTrue(all(t.kind == "external" for t in tools.TOOLS.values()))

    def test_unknown_tool_and_unknown_arg_fail_not_raise(self):
        self.assertEqual(tools.run_tool("nope")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("search_performances", price=1)["error"]["code"], "BAD_ARGUMENT")

    def test_unexpected_exception_becomes_upstream_error(self):
        with mock.patch("tools.requests.get", side_effect=RuntimeError("boom")):
            self.assertEqual(tools.run_tool("search_venue", venue_name="롤링홀")["error"]["code"], "UPSTREAM_ERROR")

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for name, args in [("search_performances", {}), ("get_performance_detail", {"perf_id": "PF1"}),
                               ("search_venue", {"venue_name": "롤링홀"})]:
                self.assertEqual(tools.run_tool(name, **args)["error"]["code"], "INVALID_KEY", name)

    def test_kopis_key_error_and_timeout(self):
        with mock.patch("tools.requests.get", return_value=KEY_ERR_XML):
            self.assertEqual(tools.run_tool("search_performances")["error"]["code"], "INVALID_KEY")
        with mock.patch("tools.requests.get", side_effect=requests.Timeout("service=secret")):
            r = tools.run_tool("search_performances")
        self.assertEqual(r["error"]["code"], "UPSTREAM_ERROR")
        self.assertNotIn("secret", r["error"]["message"])          # 키가 메시지에 새지 않는다

    # ── F3002 ──
    def test_list_default_period_and_extract_ids(self):
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances")
        p = g.call_args.kwargs["params"]
        today = tools.today_kst()
        self.assertEqual(p["stdate"], today.strftime("%Y%m%d"))
        self.assertEqual(p["eddate"], (today + timedelta(days=6)).strftime("%Y%m%d"))
        self.assertEqual(p["shcate"], "CCCD")                       # 기본 장르 대중음악
        self.assertTrue(r["ok"])
        self.assertFalse(r["data"]["estimated"])
        self.assertIn("1주", r["data"]["notes"][0])
        perfs = r["data"]["performances"]
        self.assertEqual([x["perf_id"] for x in perfs], ["PF100001"])   # 공연완료 제외
        self.assertEqual(perfs[0]["period_from"], "2026-11-21")
        self.assertEqual(perfs[0]["venue_name"], "롤링홀 (롤링홀)")

    def test_list_region_codes(self):
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances", region="홍대")
        self.assertEqual((g.call_args.kwargs["params"]["signgucode"],
                          g.call_args.kwargs["params"]["signgucodesub"]), ("11", "1144"))
        self.assertFalse(r["data"]["estimated"])
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances", region="부산")
        self.assertEqual(g.call_args.kwargs["params"]["signgucode"], "26")
        self.assertNotIn("signgucodesub", g.call_args.kwargs["params"])

    def test_list_widened_query_is_disclosed(self):
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances", region="서울 어딘가")
        self.assertEqual(g.call_args.kwargs["params"]["signgucode"], "11")
        self.assertTrue(r["data"]["estimated"])
        self.assertEqual(r["data"]["queried"]["region"], "서울")
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances", region="화성시청앞")
        self.assertNotIn("signgucode", g.call_args.kwargs["params"])
        self.assertTrue(r["data"]["estimated"])
        start = tools.today_kst()
        with mock.patch("tools.requests.get", return_value=LIST_XML) as g:
            r = tools.run_tool("search_performances", start_date=start.isoformat(),
                               end_date=(start + timedelta(days=60)).isoformat())
        self.assertEqual(g.call_args.kwargs["params"]["eddate"], (start + timedelta(days=30)).strftime("%Y%m%d"))
        self.assertTrue(r["data"]["estimated"])

    def test_list_failures(self):
        self.assertEqual(tools.run_tool("search_performances", start_date="이번주")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("search_performances", start_date="2026-11-20",
                                        end_date="2026-11-10")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("search_performances", genre="트로트")["error"]["code"], "BAD_ARGUMENT")
        with mock.patch("tools.requests.get", return_value=xml("")):
            self.assertEqual(tools.run_tool("search_performances")["error"]["code"], "NO_DATA")

    # ── F3003 ──
    def test_detail_chained_from_list(self):
        with mock.patch("tools.requests.get", return_value=LIST_XML):
            pid = tools.run_tool("search_performances")["data"]["performances"][0]["perf_id"]
        with mock.patch("tools.requests.get", return_value=DETAIL_XML) as g:
            r = tools.run_tool("get_performance_detail", perf_id=pid)
        self.assertTrue(g.call_args.args[0].endswith(f"/pblprfr/{pid}"))
        d = r["data"]
        self.assertEqual(d["runtime_min"], 100)
        self.assertEqual((d["min_price"], d["max_price"]), (66000, 77000))
        self.assertEqual(d["schedule"], {"토요일": ["18:00"], "일요일": ["17:00"]})
        self.assertEqual(d["booking_links"][0]["url"], "https://ticket.example/1")

    def test_detail_empty_runtime_is_not_filled(self):
        body = xml("<db><mt20id>PF100001</mt20id><prfnm>밴드A</prfnm><prfruntime> </prfruntime></db>")
        with mock.patch("tools.requests.get", return_value=body):
            r = tools.run_tool("get_performance_detail", perf_id="PF100001")
        self.assertEqual(r["error"]["code"], "NO_RUNTIME")

    def test_detail_unreadable_price_and_schedule_stay_none(self):
        body = xml("<db><mt20id>PF1</mt20id><prfnm>A</prfnm><prfruntime>90분</prfruntime>"
                   "<pcseguidance>추후 공지</pcseguidance><dtguidance>공연 일정은 예매처 참고</dtguidance></db>")
        with mock.patch("tools.requests.get", return_value=body):
            d = tools.run_tool("get_performance_detail", perf_id="PF1")["data"]
        self.assertIsNone(d["min_price"])
        self.assertIsNone(d["schedule"])
        self.assertEqual(d["schedule_raw"], "공연 일정은 예매처 참고")

    def test_kopis_nodata_code(self):
        nodata = xml("<db><returncode>04</returncode><errmsg>NODATA ERROR</errmsg></db>")
        with mock.patch("tools.requests.get", return_value=nodata):
            self.assertEqual(tools.run_tool("get_performance_detail", perf_id="PF999")["error"]["code"], "NOT_FOUND")
        with mock.patch("tools.requests.get", return_value=nodata):
            self.assertEqual(tools.run_tool("search_performances")["error"]["code"], "NO_DATA")

    def test_kakao_map_disabled_message(self):
        res = FakeRes({}, 403)
        res.text = '{"errorType":"NotAuthorizedError","message":"App(x) disabled OPEN_MAP_AND_LOCAL service."}'
        with mock.patch("tools.requests.get", return_value=res):
            r = tools.run_tool("search_venue", venue_name="롤링홀")
        self.assertEqual(r["error"]["code"], "INVALID_KEY")
        self.assertIn("카카오맵", r["error"]["message"])

    def test_detail_not_found_and_bad_arg(self):
        with mock.patch("tools.requests.get", return_value=xml("")):
            self.assertEqual(tools.run_tool("get_performance_detail", perf_id="PF999")["error"]["code"], "NOT_FOUND")
        self.assertEqual(tools.run_tool("get_performance_detail", perf_id="abc")["error"]["code"], "BAD_ARGUMENT")

    def test_parsers(self):
        self.assertEqual(tools.parse_runtime("2시간 (인터미션 15분 포함)"), 120)
        self.assertEqual(tools.parse_runtime("90분"), 90)
        self.assertIsNone(tools.parse_runtime("미정"))
        self.assertEqual(tools.parse_prices("전석무료"), [0])
        self.assertEqual(tools.parse_prices("R석 110,000원 / S석 88,000원"), [88000, 110000])
        s = tools.parse_schedule("화요일 ~ 금요일(20:00), 토요일 ~ 일요일(15:00,19:00), HOL(15:00)")
        self.assertEqual(s["수요일"], ["20:00"])
        self.assertEqual(s["일요일"], ["15:00", "19:00"])
        self.assertEqual(s["HOL"], ["15:00"])
        self.assertEqual(tools.parse_schedule("금요일 ~ 월요일(19:30)")["월요일"], ["19:30"])

    # ── F3004 ──
    def test_venue_ok_with_station(self):
        with mock.patch("tools.requests.get", side_effect=[FakeRes(VENUE), FakeRes(STATION)]) as g:
            r = tools.run_tool("search_venue", venue_name="롤링홀 (롤링홀)")
        self.assertEqual(g.call_args_list[0].kwargs["params"]["query"], "롤링홀")   # 괄호 꼬리 제거
        self.assertEqual(g.call_args_list[0].kwargs["headers"]["Authorization"], "KakaoAK test")
        d = r["data"]
        self.assertEqual(d["venue"]["address"], "서울 마포구 어울마당로 35")
        self.assertIsNone(d["venue"]["phone"])
        self.assertEqual(d["nearest_station"], {"name": "상수역 6호선", "distance_m": 402, "walk_min": 6})
        self.assertIn("막차", d["note"])
        self.assertTrue(d["name_matches"])

    def test_venue_different_top_name_is_flagged(self):
        other = {"documents": [{**VENUE["documents"][0], "place_name": "아스트라 라이브스튜디오"}]}
        with mock.patch("tools.requests.get", side_effect=[FakeRes(other), FakeRes(STATION)]):
            d = tools.run_tool("search_venue", venue_name="아스트라홀")["data"]
        self.assertFalse(d["name_matches"])

    def test_venue_station_lookup_failure_keeps_venue(self):
        with mock.patch("tools.requests.get", side_effect=[FakeRes(VENUE), FakeRes({}, 500)]):
            r = tools.run_tool("search_venue", venue_name="롤링홀")
        self.assertTrue(r["ok"])
        self.assertIsNone(r["data"]["nearest_station"])

    def test_venue_failures(self):
        self.assertEqual(tools.run_tool("search_venue", venue_name="")["error"]["code"], "BAD_ARGUMENT")
        with mock.patch("tools.requests.get", return_value=FakeRes({"documents": []})):
            self.assertEqual(tools.run_tool("search_venue", venue_name="없는곳")["error"]["code"], "NO_RESULT")
        with mock.patch("tools.requests.get", return_value=FakeRes({}, 401)):
            self.assertEqual(tools.run_tool("search_venue", venue_name="롤링홀")["error"]["code"], "INVALID_KEY")


@mock.patch.dict(os.environ, KEYS)
class RateLimitTests(unittest.TestCase):
    """KOPIS 이용제한: 1초당 10회 조회 시 서비스 중지 → 여러 스레드가 몰아 불러도 초당 3회 이하"""

    def test_peak_calls_per_second_under_limit(self):
        import threading
        import time as t
        from concurrent.futures import ThreadPoolExecutor
        tools._detail_cache.clear(); tools._blocked_until = 0.0
        stamps, lock = [], threading.Lock()

        def fake(*a, **k):
            with lock:
                stamps.append(t.monotonic())
            return DETAIL_XML

        with mock.patch("tools.requests.get", side_effect=fake):
            with ThreadPoolExecutor(8) as p:
                list(p.map(lambda i: tools.run_tool("get_performance_detail", perf_id=f"PF{900 + i}"), range(10)))
        peak = max(sum(1 for x in stamps if s <= x < s + 1) for s in stamps)
        self.assertLessEqual(peak, 3)
        tools._detail_cache.clear()


if __name__ == "__main__":
    unittest.main()
