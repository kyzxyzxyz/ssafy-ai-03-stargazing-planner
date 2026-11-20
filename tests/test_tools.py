"""Tool 단위 시험 (F3001 ~ F3004) — 외부 API 는 가짜 응답으로 바꿔 끼운다 (실제 API 를 부르지 않는다)
    python -m unittest discover -s tests -v   (stargazing_planner 폴더에서)
"""
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tools  # noqa: E402
import tempfile  # noqa: E402

_TMP = tempfile.mkdtemp()
tools.datagokr_budget.path = Path(_TMP) / "api_usage.json"   # 시험 호출이 실제 사용량 파일을 건드리지 않게

KEYS = {"KAKAO_REST_API_KEY": "test", "DATA_GO_KR_API_KEY": "test"}
NIGHT = "2026-11-21"


class FakeRes:
    def __init__(self, body=None, status=200, text=None):
        self._body, self.status_code = body, status
        self.text = text if text is not None else ("" if body is None else str(body))

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def kakao_doc(i, name, lat, lon):
    return {"id": str(i), "place_name": name, "y": str(lat), "x": str(lon), "road_address_name": f"경기 {name} 주소",
            "address_name": "", "category_name": "여행 > 관광,명소 > 천문대", "place_url": f"http://place.map.kakao.com/{i}"}


ORIGIN = {"documents": [kakao_doc(0, "강남역 2호선", 37.4979, 127.0276)], "meta": {"is_end": True}}
SITES = {"documents": [kakao_doc(1, "가까운 천문대", 37.6, 127.3), kakao_doc(2, "먼 천문대", 35.1, 129.0),
                       kakao_doc(3, "중간 천문대", 37.4, 127.6)], "meta": {"is_end": True}}


def riseset(sunset="1721", aste="1850", astm="0549", moonrise="2310", moonset="1302"):
    return {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {
        "locdate": "20261121", "location": "서울", "sunset": sunset + "  ", "aste": aste + "  ", "astm": astm,
        "moonrise": moonrise, "moonset": moonset}}}}}     # 실제 응답처럼 시각 뒤에 공백이 붙는다


LUNPH = {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": {"lunAge": 11.2}}}}}
ASTRO = {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [
    {"locdate": "202611  ", "astroTime": "", "astroEvent": "가을철 별자리 소개"},
    {"locdate": 20261121, "astroTime": "21:30", "astroEvent": "달과 토성의 근접"},
    {"locdate": 20261121, "astroTime": "09:00", "astroEvent": "낮의 사건"},
    {"locdate": 20261122, "astroTime": "03:45", "astroEvent": "유성우 극대기"},
    {"locdate": 20261122, "astroTime": "19:00", "astroEvent": "다음 날 저녁 사건"}]}}}}


def vilage(night=NIGHT, sky=lambda h: "1", pop=10):
    d = datetime.strptime(night, "%Y-%m-%d")
    items = []
    for i in range(18, 18 + 13):
        t = d + timedelta(hours=i)
        for cat, val in (("SKY", sky(i % 24)), ("PTY", "0"), ("POP", str(pop)), ("TMP", str(2 - (i - 18) // 2)),
                         ("WSD", "3.5"), ("REH", "80")):
            items.append({"category": cat, "fcstDate": t.strftime("%Y%m%d"), "fcstTime": t.strftime("%H00"), "fcstValue": val})
    return {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items}}}}


KEY_ERR = FakeRes(None, 200, "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode>"
                             "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>")


def _body(name, const, alt, az, mag, eye, up=True):
    return {"name": name, "constellation": const, "altitude": alt, "azimuth": az, "aboveHorizon": up,
            "magnitude": mag, "nakedEyeObject": eye}


PLANETS = {"meta": {}, "data": [_body("Sun", "Libra", 5, 250, -26.7, True), _body("Jupiter", "Leo", 40.2, 95, -2.1, True),
                                _body("Saturn", "Cetus", 7.0, 268, 0.5, True), _body("Mercury", "Libra", 3.0, 240, -0.5, True), _body("Mars", "Leo", 39, 100, 0.6, True),
                                _body("Uranus", "Taurus", 54, 280, 5.6, False), _body("Pluto", "Capricornus", 2, 240, 14.6, False),
                                _body("Venus", "Libra", -10, 120, -4.0, True, up=False)]}


def router(origin=ORIGIN, sites=SITES, rs=None, vf=None):
    """URL 로 어느 API 인지 가려 가짜 응답을 돌려준다"""
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {})))
        if "kakao" in url:
            return FakeRes(origin if (params or {}).get("size") == 1 else sites)
        if "RiseSet" in url:
            return FakeRes(rs or riseset())
        if "LunPh" in url:
            return FakeRes(LUNPH)
        if "AstroEvent" in url:
            return FakeRes(ASTRO)
        if "visibleplanets" in url:
            return FakeRes(PLANETS)
        return FakeRes(vf or vilage())
    return get, calls


@mock.patch.dict(os.environ, KEYS)
class ToolTests(unittest.TestCase):
    def setUp(self):
        tools.clear_caches()
        self._t = (tools.kakao_throttle.min_interval, tools.datagokr_throttle.min_interval)
        tools.kakao_throttle.min_interval = tools.datagokr_throttle.min_interval = 0
        self._now = mock.patch("tools.now_kst", return_value=datetime(2026, 11, 20, 12, 0))
        self._now.start()

    def tearDown(self):
        tools.kakao_throttle.min_interval, tools.datagokr_throttle.min_interval = self._t
        self._now.stop()

    # ── F3001 ──
    def test_catalog(self):
        cat = tools.catalog()
        self.assertEqual([c["name"] for c in cat], ["search_sites", "get_dark_window", "get_sky_forecast",
                                                   "get_astro_events", "get_visible_planets", "get_bright_stars",
                                                   "get_site_amenities", "get_month_events"])
        for c in cat:
            self.assertEqual(set(c), {"name", "description", "parameters"})
        self.assertTrue(all(t.kind == "external" for t in tools.TOOLS.values()))

    def test_unknown_tool_arg_and_exception(self):
        self.assertEqual(tools.run_tool("nope")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("search_sites", origin="강남", genre="x")["error"]["code"], "BAD_ARGUMENT")
        with mock.patch("tools.requests.get", side_effect=RuntimeError("boom")):
            # 예기치 않은 예외도 밖으로 던지지 않는다
            self.assertFalse(tools.run_tool("search_sites", origin="강남역")["ok"])

    def test_missing_keys(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(tools.run_tool("search_sites", origin="강남역")["error"]["code"], "INVALID_KEY")
            self.assertEqual(tools.run_tool("get_dark_window", lat=37.5, lon=127.0, night=NIGHT)["error"]["code"], "INVALID_KEY")
            self.assertEqual(tools.run_tool("get_sky_forecast", lat=37.5, lon=127.0, night=NIGHT)["error"]["code"], "INVALID_KEY")

    # ── F3002 ──
    def test_sites_sorted_filtered_and_default_radius_disclosed(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("search_sites", origin="강남역")
        self.assertTrue(r["ok"])
        names = [x["name"] for x in r["data"]["sites"]]
        self.assertEqual(names, ["가까운 천문대", "중간 천문대"])         # 부산(약 320km)은 반경 100km 밖
        self.assertLess(r["data"]["sites"][0]["distance_km"], r["data"]["sites"][1]["distance_km"])
        self.assertTrue(any("100km" in n for n in r["data"]["notes"]))    # 기본 반경을 썼다고 밝힌다
        self.assertFalse(any("위치로 보고" in n for n in r["data"]["notes"]))   # '강남역' ⊂ '강남역 2호선' → 같은 곳
        get, _ = router(origin={"documents": [kakao_doc(0, "별마당 도서관", 37.51, 127.06)], "meta": {"is_end": True}})
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("search_sites", origin="삼성동 별마당")
        self.assertTrue(any("'별마당 도서관' 위치로 보고" in n for n in r["data"]["notes"]))   # 다른 이름이면 밝힌다

    def test_sites_cache_and_failures(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            tools.run_tool("search_sites", origin="강남역", max_km=50)
            n = len(calls)
            tools.run_tool("search_sites", origin="강남역", max_km=50)
        self.assertEqual(len(calls), n)                                      # 같은 조건은 다시 부르지 않는다
        self.assertEqual(tools.run_tool("search_sites", origin="")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("search_sites", origin="강남역", max_km=0)["error"]["code"], "BAD_ARGUMENT")
        get, _ = router(origin={"documents": [], "meta": {"is_end": True}})
        with mock.patch("tools.requests.get", side_effect=get):
            self.assertEqual(tools.run_tool("search_sites", origin="없는동네zz")["error"]["code"], "NOT_FOUND")
        get, _ = router()
        with mock.patch("tools.requests.get", side_effect=get):
            self.assertEqual(tools.run_tool("search_sites", origin="강남역", max_km=5)["error"]["code"], "NO_RESULT")   # 5km 안에 없음
        with mock.patch("tools.requests.get", return_value=FakeRes({}, 401, "")):
            self.assertEqual(tools.run_tool("search_sites", origin="강남역", max_km=7)["error"]["code"], "INVALID_KEY")

    # ── F3003 ──
    def test_dark_window_and_two_nights(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_dark_window", lat=37.6, lon=127.3, night=NIGHT)
        d = r["data"]
        self.assertEqual((d["astro_dusk"], d["astro_dawn_next"], d["moon"]["rise"], d["moon"]["set"]),
                         ("18:50", "05:49", "23:10", "13:02"))
        self.assertEqual((d["moon"]["age"], d["basis"]), (11.2, "서울"))          # 월령 · 기준 지점
        locdates = [p["locdate"] for u, p in calls if "RiseSet" in u]
        self.assertEqual(locdates, ["20261121", "20261122"])            # 그날 저녁 + 다음 날 새벽

    def test_dark_window_reuses_nearby_and_missing_time(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            tools.run_tool("get_dark_window", lat=37.60, lon=127.30, night=NIGHT)
            n = len(calls)
            tools.run_tool("get_dark_window", lat=37.62, lon=127.31, night=NIGHT)   # 약 2km 옆
        self.assertEqual(len(calls), n)                                      # 가까운 곳은 같은 천문 결과를 쓴다
        tools.clear_caches()
        get, _ = router(rs=riseset(aste="----"))
        with mock.patch("tools.requests.get", side_effect=get):
            self.assertEqual(tools.run_tool("get_dark_window", lat=37.6, lon=127.3, night=NIGHT)["error"]["code"], "NO_TIME")

    def test_dark_window_bad_args_and_unregistered_key(self):
        self.assertEqual(tools.run_tool("get_dark_window", lat=37.6, lon=127.3, night="")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("get_dark_window", lat=0, lon=0, night=NIGHT)["error"]["code"], "BAD_ARGUMENT")
        with mock.patch("tools.requests.get", return_value=KEY_ERR):
            r = tools.run_tool("get_dark_window", lat=37.6, lon=127.3, night=NIGHT)
        self.assertEqual(r["error"]["code"], "INVALID_KEY")
        self.assertIn("1~2시간", r["error"]["message"])

    # ── F3004 ──
    def test_sky_forecast_hours(self):
        get, calls = router(vf=vilage(sky=lambda h: "1" if h < 23 else "4"))
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_sky_forecast", lat=37.6, lon=127.3, night=NIGHT)
        hours = r["data"]["hours"]
        self.assertEqual(len(hours), 12)                                     # 18시 ~ 다음 날 05시
        self.assertEqual((hours[0]["time"], hours[0]["sky_label"]), ("2026-11-21T18:00", "맑음"))
        self.assertEqual(hours[5]["sky_label"], "흐림")
        p = [p for u, p in calls if "Vilage" in u][0]
        self.assertEqual((p["base_date"], p["base_time"], p["nx"], p["ny"]), ("20261120", "1100", *tools.latlon_to_grid(37.6, 127.3)))

    def test_sky_forecast_out_of_range_not_invented(self):
        get, _ = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_sky_forecast", lat=37.6, lon=127.3, night="2026-11-30")
        self.assertEqual(r["error"]["code"], "NO_DATA")
        self.assertIn("3일", r["error"]["message"])

    def test_astro_events_only_that_night(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_astro_events", night=NIGHT)
            tools.run_tool("get_astro_events", night=NIGHT)
        self.assertEqual([e["event"] for e in r["data"]["events"]], ["달과 토성의 근접", "유성우 극대기"])
        self.assertEqual(sum(1 for u, _ in calls if "AstroEvent" in u), 1)        # 같은 달은 한 번만 부른다

    def test_grid_and_base_time(self):
        self.assertEqual(tools.latlon_to_grid(37.5665, 126.9780), (60, 127))      # 서울시청 (기상청 공개 값)
        self.assertEqual(tools.latlon_to_grid(35.1796, 129.0756), (98, 76))       # 부산시청
        self.assertEqual(tools.latest_base(datetime(2026, 11, 20, 2, 5)), ("20261119", "2300"))
        self.assertEqual(tools.latest_base(datetime(2026, 11, 20, 2, 15)), ("20261120", "0200"))
        self.assertEqual(tools.parse_hhmm("1752"), "17:52")
        self.assertIsNone(tools.parse_hhmm("--:--"))


    # ── 보조: 보이는 행성 ──
    def test_visible_planets(self):
        get, calls = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_visible_planets", lat=37.62, lon=127.31, night=NIGHT, at="03:15")
            again = tools.run_tool("get_visible_planets", lat=37.6, lon=127.3, night=NIGHT, at="03:19")
        self.assertTrue(r["ok"])
        url, params = calls[0]
        self.assertIn("visibleplanets", url)
        self.assertEqual(params["time"], "2026-11-21T18:10:00Z")        # 새벽 03:15 → 다음 날 03:10 KST → UTC
        self.assertEqual((params["latitude"], params["longitude"]), (37.5, 127.5))
        names = [o["name"] for o in r["data"]["objects"]]
        self.assertEqual(names, ["목성", "화성", "토성", "천왕성"])       # 해 · 지평선 아래 · 5° 아래(수성) · 너무 어두운 명왕성은 뺀다
        jup = r["data"]["objects"][0]
        self.assertEqual((jup["constellation"], jup["direction"], jup["altitude"], jup["naked_eye"]), ("사자자리", "동", 40, True))
        self.assertTrue(r["data"]["objects"][2]["low"])
        self.assertEqual(len(calls), 1)                                  # 가까운 곳 · 같은 10분은 다시 부르지 않는다
        self.assertEqual(again["data"]["at"], "03:10")

    def test_visible_planets_failures(self):
        self.assertEqual(tools.run_tool("get_visible_planets", lat=37.5, lon=127.0, night=NIGHT, at="25:00")["error"]["code"], "BAD_ARGUMENT")
        self.assertEqual(tools.run_tool("get_visible_planets", lat=10, lon=127.0, night=NIGHT)["error"]["code"], "BAD_ARGUMENT")
        with mock.patch("tools.requests.get", side_effect=requests.ConnectionError("down")):
            self.assertEqual(tools.run_tool("get_visible_planets", lat=37.5, lon=127.0, night=NIGHT)["error"]["code"], "UPSTREAM_ERROR")
        with mock.patch("tools.requests.get", return_value=FakeRes({"error": "x"})):
            self.assertEqual(tools.run_tool("get_visible_planets", lat=37.5, lon=127.0, night=NIGHT)["error"]["code"], "UPSTREAM_ERROR")


    # ── 보조: 밝은 별 (코드 계산) ──
    def test_alt_az_matches_visible_planets_api(self):
        # 2026-11-21 03:10 KST 서울(37.5, 127.0)에서 Visible Planets API 가 돌려준 값 (적경 · 적위 → 고도 · 방위)
        utc = datetime(2026, 11, 20, 18, 10, tzinfo=tools.timezone.utc)
        for ra, dec, alt, az in ((9.914652, 13.501889, 40.067, 105.12), (4.128434, 20.788110, 53.678, 253.233)):
            a, z = tools.alt_az(ra, dec, 37.5, 127.0, utc)
            self.assertAlmostEqual(a, alt, delta=0.05)
            self.assertAlmostEqual(z, az, delta=0.05)

    def test_bright_stars(self):
        with mock.patch("tools.requests.get", side_effect=AssertionError("외부 API 를 부르면 안 된다")):
            late = tools.run_tool("get_bright_stars", lat=37.5, lon=127.0, night="2026-11-20", at="03:10")
            eve = tools.run_tool("get_bright_stars", lat=37.5, lon=127.0, night="2026-11-20", at="21:00")
        self.assertTrue(late["ok"])
        names = [x["name"] for x in late["data"]["stars"]]
        self.assertEqual(names[0], "시리우스")                         # 가장 밝은 별이 앞
        sirius = late["data"]["stars"][0]
        self.assertEqual((sirius["direction"], sirius["constellation"]), ("남", "큰개자리"))
        self.assertIn("오리온자리", late["data"]["constellations"])
        self.assertTrue(all(x["altitude"] >= tools.STAR_MIN_ALT for x in late["data"]["stars"]))
        polaris = next(x for x in eve["data"]["stars"] if x["name"] == "북극성")
        self.assertAlmostEqual(polaris["altitude"], 37.5, delta=1.5)     # 북극성 고도 ≈ 위도
        self.assertEqual(polaris["direction"], "북")
        kinds = [x["kind"] for x in eve["data"]["stars"]]
        self.assertIn("은하", kinds)                                    # 성단 · 은하는 밝은 별과 따로 남는다
        self.assertLessEqual(kinds.count("별"), tools.STAR_LIMIT)

    def test_milky_way_follows_season_and_observing_start(self):
        nov = tools.run_tool("get_bright_stars", lat=37.5, lon=127.0, night="2026-11-20", at="19:00")["data"]["milky_way"]
        jul = tools.run_tool("get_bright_stars", lat=37.5, lon=127.0, night="2026-07-15", at="22:00")["data"]["milky_way"]
        self.assertFalse(nov["visible"])                                   # 11월 밤에는 은하수 중심이 지평선 아래
        self.assertTrue(jul["visible"])
        self.assertEqual(jul["direction"], "남")
        self.assertAlmostEqual(jul["altitude"], 90 - 37.5 - 29.0, delta=1.5)   # 남중 고도 = 90 − 위도 + 적위
        self.assertGreaterEqual(jul["best_time"], "22:00")                # 관측 시작 전 시각은 보지 않는다

    def test_month_events_tool_bad_month(self):
        self.assertEqual(tools.run_tool("get_month_events", month="11월")["error"]["code"], "BAD_ARGUMENT")

    def test_bright_stars_bad_input(self):
        for kw in (dict(lat=50, lon=127.0, night=NIGHT), dict(lat=37.5, lon=127.0, night="x"),
                   dict(lat=37.5, lon=127.0, night=NIGHT, at="9")):
            self.assertEqual(tools.run_tool("get_bright_stars", **kw)["error"]["code"], "BAD_ARGUMENT")


    def test_moon_phase(self):
        names = {a: tools.moon_phase(a)["name"] for a in (0.3, 3, 7.4, 11.2, 14.8, 18, 22.1, 26, 29.3)}
        self.assertEqual(list(names.values()), ["삭(신월)", "초승달", "상현달", "차오르는 달", "보름달",
                                                "기우는 달", "하현달", "그믐달", "삭(신월)"])
        self.assertEqual(tools.moon_phase(7.4)["illumination"], 0.5)   # 상현 · 하현은 절반
        self.assertEqual(tools.moon_phase(14.8)["illumination"], 1.0)
        self.assertTrue(tools.moon_phase(11.2)["waxing"])
        self.assertFalse(tools.moon_phase(18)["waxing"])


    # ── 단기예보의 기온 · 바람 · 습도, 오늘 밤은 초단기예보 ──
    def test_forecast_has_temp_wind_humidity(self):
        get, _ = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_sky_forecast", lat=37.5, lon=127.0, night=NIGHT)
        h = r["data"]["hours"][0]
        self.assertEqual((h["temp"], h["wind"], h["humidity"], h["source"]), (2.0, 3.5, 80, "단기"))
        self.assertEqual(r["data"]["ultra_hours"], 0)                 # 내일 밤은 6시간 밖 → 초단기예보를 부르지 않는다

    def test_tonight_uses_ultra_short_forecast(self):
        tonight = "2026-11-20"
        ultra = {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [
            {"category": c, "fcstDate": "20261120", "fcstTime": f"{hh}00", "fcstValue": v}
            for hh in ("18", "19", "20") for c, v in (("SKY", "4"), ("PTY", "0"), ("T1H", "-1"), ("WSD", "8"), ("REH", "90"))]}}}}
        base, calls = router(vf=vilage(night=tonight))

        def get(url, params=None, **k):
            if "UltraSrt" in url:
                calls.append((url, dict(params or {})))
                return FakeRes(ultra)
            return base(url, params, **k)
        with mock.patch("tools.now_kst", return_value=datetime(2026, 11, 20, 15, 0)), \
                mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_sky_forecast", lat=37.5, lon=127.0, night=tonight)
        hours = {h["time"][11:13]: h for h in r["data"]["hours"]}
        self.assertEqual((hours["18"]["sky"], hours["18"]["temp"], hours["18"]["source"]), ("4", -1.0, "초단기"))
        self.assertEqual(hours["18"]["pop"], 10)                      # 초단기에 없는 강수확률은 단기예보 값을 둔다
        self.assertEqual(hours["21"]["source"], "단기")
        self.assertEqual(r["data"]["ultra_hours"], 3)
        u = [p for u, p in calls if "UltraSrt" in u][0]
        self.assertEqual((u["base_date"], u["base_time"]), ("20261120", "1430"))

    def test_ultra_failure_falls_back(self):
        tonight = "2026-11-20"
        base, _ = router(vf=vilage(night=tonight))

        def get(url, params=None, **k):
            if "UltraSrt" in url:
                raise requests.ConnectionError("down")
            return base(url, params, **k)
        with mock.patch("tools.now_kst", return_value=datetime(2026, 11, 20, 15, 0)), \
                mock.patch("tools.requests.get", side_effect=get), mock.patch("tools.time.sleep"):
            r = tools.run_tool("get_sky_forecast", lat=37.5, lon=127.0, night=tonight)
        self.assertTrue(r["ok"])
        self.assertIn("초단기예보를 가져오지 못해 단기예보로 판단합니다.", r["data"]["notes"])

    # ── 관측지 주변 주차장 · 편의점 ──
    def test_site_amenities(self):
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            calls.append(dict(params))
            if params["category_group_code"] == "PK6":
                return FakeRes({"documents": [{"place_name": "공영주차장", "distance": "90", "place_url": "http://p",
                                               "x": "127.0711", "y": "37.6601"}]})
            return FakeRes({"documents": []})
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.run_tool("get_site_amenities", lat=37.66, lon=127.07)
            tools.run_tool("get_site_amenities", lat=37.66, lon=127.07)
        self.assertEqual(r["data"]["parking"], {"name": "공영주차장", "distance_m": 90, "url": "http://p", "kind": "주차장",
                                                "lat": 37.6601, "lon": 127.0711})
        self.assertIsNone(r["data"]["store"])                          # 없으면 지어내지 않는다
        self.assertIn("반경 3km 안에 편의점이 없습니다.", r["data"]["notes"])
        self.assertEqual(len(calls), 2)                                 # 같은 곳은 다시 부르지 않는다
        self.assertEqual((calls[0]["sort"], calls[0]["radius"]), ("distance", 3000))
        self.assertEqual(tools.run_tool("get_site_amenities", lat=0, lon=0)["error"]["code"], "BAD_ARGUMENT")

    # ── 관측지 후보: 카카오가 '천문대'로 분류한 곳 ──
    def test_sites_only_kakao_observatory_category(self):
        docs = [kakao_doc(1, "아이우주교실", 37.6, 127.3),                                   # 이름에 천문대가 없어도 분류가 천문대
                dict(kakao_doc(2, "천문대유통", 37.61, 127.3), category_name="가정,생활 > 식품판매"),
                dict(kakao_doc(3, "천문대식당", 37.62, 127.3), category_name="음식점 > 한식"),
                dict(kakao_doc(4, "천문대 주차장", 37.63, 127.3), category_name="교통,수송 > 교통시설 > 주차장"),
                kakao_doc(5, "먼 천문대", 35.1, 129.0)]
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            calls.append(dict(params))
            return FakeRes({"documents": docs, "meta": {"is_end": False}})
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.sites_near(37.5, 127.2, 100)
        self.assertEqual([x["name"] for x in r["data"]["sites"]], ["아이우주교실"])
        self.assertEqual(r["data"]["sites"][0]["category"], "여행 > 관광,명소 > 천문대")
        self.assertEqual((calls[0]["query"], calls[0]["sort"], calls[0]["x"], calls[0]["y"]), ("천문대", "distance", 127.2, 37.5))
        self.assertEqual(len(calls), 1)                                  # 반경 밖이 나오면 다음 쪽은 부르지 않는다
        self.assertEqual(tools.sites_near(10, 127, 100)["error"]["code"], "BAD_ARGUMENT")

    # ── 이번 달 천문현상 캘린더 ──
    def test_month_events(self):
        get, _ = router()
        with mock.patch("tools.requests.get", side_effect=get):
            r = tools.month_events(2026, 11)
        self.assertTrue(r["ok"])
        self.assertTrue(all(len(e["date"]) == 10 for e in r["data"]["events"]))   # 'YYYYMM' 별자리 소개는 뺀다
        self.assertEqual(r["data"]["events"][0]["moon"]["age"], 11.2)
        self.assertEqual(tools.month_events(2026, 13)["error"]["code"], "BAD_ARGUMENT")


@mock.patch.dict(os.environ, KEYS)
class RateLimitTests(unittest.TestCase):
    """공공데이터포털을 여러 스레드가 몰아 불러도 호출 간격(0.22초)을 지킨다 → 1초에 최대 5회"""

    def test_peak_calls_per_second(self):
        tools.clear_caches()
        stamps, lock = [], threading.Lock()

        def fake(*a, **k):
            with lock:
                stamps.append(time.monotonic())
            return FakeRes(riseset())

        from concurrent.futures import ThreadPoolExecutor
        with mock.patch("tools.requests.get", side_effect=fake):
            with ThreadPoolExecutor(8) as p:
                list(p.map(lambda i: tools.run_tool("get_dark_window", lat=33.5 + i * 0.5, lon=126.6 + i * 0.3, night=NIGHT), range(6)))
        peak = max(sum(1 for x in stamps if s <= x < s + 1) for s in stamps)
        self.assertLessEqual(peak, 5)


class QuotaTests(unittest.TestCase):
    """공공데이터포털 하루 호출 상한 — 닿으면 더 부르지 않고, 포털이 한도 초과(22)를 주면 그날은 멈춘다"""

    def setUp(self):
        tools.clear_caches()
        self.budget = tools.DailyBudget(Path(tempfile.mkdtemp()) / "u.json", limit=2)
        self._b = mock.patch("tools.datagokr_budget", self.budget)
        self._b.start()
        self._env = mock.patch.dict(os.environ, KEYS)
        self._env.start()

    def tearDown(self):
        self._b.stop(); self._env.stop()

    def test_stops_at_limit_without_calling(self):
        calls = []
        def get(*a, **k):
            calls.append(1)
            return FakeRes(riseset())
        with mock.patch("tools.requests.get", side_effect=get):
            tools._datagokr_get(tools.RISESET_URL, {"locdate": "20261121"})
            tools._datagokr_get(tools.RISESET_URL, {"locdate": "20261122"})
            body, err = tools._datagokr_get(tools.RISESET_URL, {"locdate": "20261123"})
            other, err2 = tools._datagokr_get(tools.LUNPH_URL, {"solYear": "2026"})
        self.assertEqual(len(calls), 3)                     # 출몰시각 2회 + 월령 1회 (서비스마다 따로 센다)
        self.assertEqual(err["error"]["code"], "QUOTA_EXCEEDED")
        self.assertIsNone(err2)
        self.assertEqual(self.budget.usage()["calls"]["RiseSetInfoService"], 2)

    def test_portal_limit_code_stops_the_day(self):
        xml = "<OpenAPI_ServiceResponse><returnReasonCode>22</returnReasonCode></OpenAPI_ServiceResponse>"
        calls = []
        def get(*a, **k):
            calls.append(1)
            return FakeRes(None, 200, xml)
        with mock.patch("tools.requests.get", side_effect=get):
            _, e1 = tools._datagokr_get(tools.RISESET_URL, {})
            _, e2 = tools._datagokr_get(tools.RISESET_URL, {})
        self.assertEqual((e1["error"]["code"], e2["error"]["code"]), ("QUOTA_EXCEEDED", "QUOTA_EXCEEDED"))
        self.assertEqual(len(calls), 1)                     # 한도 초과를 받은 뒤에는 다시 두드리지 않는다

    def test_portal_transient_error_is_retried(self):
        # 포털이 HTTP 500 + JSON 형식으로 '어플리케이션 에러(01)'를 줄 때가 있다 → 쉬고 다시 부른다
        app_err = FakeRes(None, 500, '{"OpenAPI_ServiceResponse": {"cmmMsgHeader": {"errMsg": "APPLICATION_ERROR", '
                                     '"returnAuthMsg": "어플리케이션 에러", "returnReasonCode": "01"}}}')
        self.budget.limit = 10
        with mock.patch("tools.requests.get", side_effect=[app_err, FakeRes(riseset())]), mock.patch("tools.time.sleep") as nap:
            body, err = tools._datagokr_get(tools.RISESET_URL, {})
        self.assertIsNone(err)
        self.assertIn(mock.call(tools.DATAGOKR_RETRY[0]), nap.call_args_list)   # 1초 쉬고 다시 (호출 간격 대기와 별개)
        with mock.patch("tools.requests.get", return_value=app_err) as get, mock.patch("tools.time.sleep"):
            _, err = tools._datagokr_get(tools.RISESET_URL, {})
        self.assertEqual(get.call_count, 3)                              # 처음 + 2번 더
        self.assertEqual(err["error"]["code"], "UPSTREAM_ERROR")
        self.assertIn("01 APPLICATION_ERROR", err["error"]["message"])  # 원인 코드 · 이름을 밝힌다
        key_err = FakeRes(None, 200, "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
        with mock.patch("tools.requests.get", return_value=key_err) as get, mock.patch("tools.time.sleep"):
            _, err = tools._datagokr_get(tools.RISESET_URL, {})
        self.assertEqual((err["error"]["code"], get.call_count), ("INVALID_KEY", 1))   # 키 오류는 다시 부르지 않는다

    def test_count_survives_restart_and_resets_next_day(self):
        with mock.patch("tools.requests.get", return_value=FakeRes(riseset())):
            tools._datagokr_get(tools.RISESET_URL, {})
        again = tools.DailyBudget(self.budget.path, limit=2)     # 서버를 다시 켠 것처럼
        self.assertEqual(again.usage()["calls"]["RiseSetInfoService"], 1)
        with mock.patch("tools.today_kst", return_value=tools.today_kst() + timedelta(days=1)):
            self.assertEqual(again.usage()["calls"], {})


if __name__ == "__main__":
    unittest.main()
