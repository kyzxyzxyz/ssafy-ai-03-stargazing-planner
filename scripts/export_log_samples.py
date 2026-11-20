"""대표 시나리오를 실제 Claude · 외부 API 로 돌려 세션별 실행 로그를 docs/실행 로그 샘플/ 에 JSON 으로 남긴다.

    python scripts/export_log_samples.py

- 임시 DB(DB_PATH)로 돌려 실제 관측 계획 · 실행 로그를 건드리지 않는다.
- 파일마다 {설명, 세션, 요청: [{id, message, status, intent, run_id, answer, 판정}], events} — 판정은 로깅 Agent 의 F3020 결과.
- 고장 주입: F1 은 같은 Tool 을 한 번 더(AGENT_FAULT=repeat), F2 는 계획에 없는 Tool 을(unplanned), S4 는 행성 API 를 막아 한 Tool 만 실패시킨다.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "samples.db")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import tools  # noqa: E402
from agent import config  # noqa: E402
from app.main import app  # noqa: E402

OUT = ROOT / "docs" / "실행 로그 샘플"

SCENARIOS = [
    ("S1_한번에_충족_후_저장", "조건을 한 번에 충족하는 관측 계획 추천 → 1번 저장", "v-s1",
     ["내일 밤 강남역에서 출발해서 2시간 안에 갈 수 있는 곳에서 별 보고 싶어. 밤새 있어도 돼", "1번 저장해 줘"], None),
    ("S2_재계획_후_충족", "반경 6km 안에 천문대가 없어 날짜 → 반경 1.5배 순으로 재계획한 뒤 충족", "v-s2",
     ["내일 밤 양평군청에서 출발해서 6km 안에서 별 보고 싶어"], None),
    ("S3_재계획_상한", "새벽 1시까지는 달이 떠 있어 재계획 3회 후 상한에서 멈추고 조건 조정을 되묻는다", "v-s3",
     ["내일 밤 강남역에서 출발, 새벽 1시까지 별 보고 싶어"], None),
    ("S4_Tool_하나_실패_후_진행", "행성 API 가 응답하지 않아도 그 Tool 만 비우고 관측 계획은 그대로 낸다", "v-s4",
     ["내일 밤 강남역에서 출발해서 100km 안에서 별 보고 싶어"], "planets_down"),
    ("S5_Tool_키_오류", "카카오 키가 틀리면 재계획하지 않고 바로 키 오류를 안내한다", "v-s5",
     ["내일 밤 수원역에서 별 보고 싶어"], "bad_kakao"),
    ("S6_Tool_필요_없음", "인사 · 사용법은 Tool 을 부르지 않는다", "v-s6",
     ["안녕! 넌 뭘 할 수 있어?"], None),
    ("S7_사실_조회", "출발지 자리의 일몰 · 천문박명 · 달을 조회해 답한다", "v-s7",
     ["오늘 밤 서울시청 기준 일몰이랑 천문박명 시각 알려 줘"], None),
    ("S8_천문현상_질문", "출발지 없이 천문현상과 그날 달 밝기로 답한다", "v-s8",
     ["다음 유성우 언제 보면 좋아?"], None),
    ("F1_이상징후_반복호출", "같은 입력으로 관측지 조회를 두 번 부르게 해 로깅 Agent 가 '반복 호출'로 판정하고 LLM 이 진단한다", "v-f1",
     ["내일 밤 강남역에서 출발해서 100km 안에서 별 보고 싶어"], "repeat"),
    ("F2_이상징후_계획외호출", "사실 조회 계획에 없던 예보 조회를 부르게 해 '계획 외 호출'로 판정한다", "v-f2",
     ["오늘 밤 서울시청 기준 일몰 시각 알려 줘"], "unplanned"),
]


def wait_checks(c, sid, runs):
    """로깅 Agent 가 실행마다 판정을 남기고, 이상이면 LLM 진단까지 끝날 때까지 기다린다"""
    checks = []
    for _ in range(60):
        checks = c.get(f"/api/logs/{sid}/checks").json()
        done = len(checks) >= runs and all(x.get("diagnosis") or x.get("verdict") != "anomaly" for x in checks)
        if done:
            break
        time.sleep(1)
    return checks


def run(c, name, desc, sid, messages, fault):
    real_key, real_url = os.environ.get("KAKAO_REST_API_KEY"), tools.PLANETS_URL
    tools.clear_caches()
    if fault in ("repeat", "unplanned"):
        config.FAULT = fault
    elif fault == "bad_kakao":
        os.environ["KAKAO_REST_API_KEY"] = "invalid-key-for-sample"
    elif fault == "planets_down":
        tools.PLANETS_URL = "https://planets.invalid/v3"
    results = []
    try:
        for m in messages:
            d = c.post("/api/chat", json={"session_id": sid, "message": m}).json()
            results.append(d)
    finally:
        config.FAULT = None
        if real_key is not None:
            os.environ["KAKAO_REST_API_KEY"] = real_key
        tools.PLANETS_URL = real_url
    checks = {x["run_id"]: x for x in wait_checks(c, sid, len(messages))}
    sample = {"설명": desc, "세션": sid, "요청": [], "events": c.get(f"/api/logs/{sid}").json()}
    for i, (m, d) in enumerate(zip(messages, results), 1):
        sample["요청"].append({"id": f"{name.split('_')[0]}-{i}", "message": m, "status": d.get("status"), "intent": d.get("intent"),
                               "run_id": d.get("run_id"), "replans": d.get("replans"), "relaxed": d.get("relaxed"),
                               "tool_calls": len(d.get("tool_calls") or []), "llm_calls": d.get("llm_calls"),
                               "elapsed_ms": d.get("elapsed_ms"), "answer": d.get("answer"), "판정": checks.get(d.get("run_id"))})
    path = OUT / f"{name}.json"
    path.write_text(json.dumps(sample, ensure_ascii=False, indent=1), encoding="utf-8")
    last = sample["요청"][-1]
    verdict = (last["판정"] or {}).get("verdict")
    print(f"{name}: status={last['status']} replans={last['replans']} tools={last['tool_calls']} "
          f"events={len(sample['events'])} 판정={verdict} → {path.name}")
    return sample


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    only = set(sys.argv[1:])
    with TestClient(app) as c:
        for sc in SCENARIOS:
            if not only or sc[0].split("_")[0] in only:
                run(c, *sc)
