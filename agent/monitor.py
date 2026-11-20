"""이상 징후 판단 (F3020, 심화) — 로깅 Agent 가 실행 로그를 근거로 판정한다

판정은 규칙으로만 한다 (LLM 없음). 이벤트를 대조하고 횟수를 센다.
    repeated_call   같은 Tool 을 같은 입력으로 2번 이상 호출
    excessive_replan 재계획이 상한에 도달
    unplanned_tool  작업 계획(decision: plan)에 없던 Tool 호출
근거가 되는 이벤트가 없으면 그 규칙은 '판정 불가(unknown)'로 남긴다. '이상 없음'으로 치지 않는다.
경고가 하나라도 있는 실행에만 LLM 이 원인을 진단하고, 진단은 판정과 따로 저장한다.
"""
import json
from collections import Counter

from . import config

RULES = {
    "repeated_call": "같은 Tool을 같은 입력으로 반복 호출",
    "excessive_replan": "재계획 과다 (상한 도달)",
    "unplanned_tool": "계획에 없던 Tool 호출",
}


def check_run(events: list[dict]) -> dict:
    """한 실행(run)의 이벤트 목록 → {verdict, rules{rule: {status, detail, evidence}}, warnings}"""
    types = [e["type"] for e in events]
    rules = {}
    complete = "run_start" in types and "run_end" in types
    calls = [e for e in events if e["type"] == "tool_call"]
    plans = [e for e in events if e["type"] == "decision" and e["payload"].get("what") == "plan"]
    replans = [e for e in events if e["type"] == "replan"]

    # ① 반복 호출 — tool_call 이벤트만 있으면 판정할 수 있다
    if not complete:
        rules["repeated_call"] = {"status": "unknown", "detail": "실행 시작·종료 이벤트가 없어 판정할 수 없음"}
    else:
        key = lambda e: (e["payload"]["tool"], json.dumps(e["payload"].get("args", {}), sort_keys=True, ensure_ascii=False))
        dup = {k: n for k, n in Counter(key(e) for e in calls).items() if n > 1}
        rules["repeated_call"] = ({"status": "warn", "detail": "; ".join(f"{t} {a} ×{n}" for (t, a), n in dup.items()),
                                   "evidence": [e["seq"] for e in calls if key(e) in dup]}
                                  if dup else {"status": "ok", "detail": f"Tool 호출 {len(calls)}건 중 중복 없음"})

    # ② 재계획 과다 — run_end 의 replans 와 replan 이벤트 수를 대조한다
    end = next((e for e in events if e["type"] == "run_end"), None)
    if end is None:
        rules["excessive_replan"] = {"status": "unknown", "detail": "run_end 이벤트가 없어 재계획 횟수를 확정할 수 없음"}
    elif end["payload"].get("replans", 0) != len(replans):
        rules["excessive_replan"] = {"status": "unknown",
                                     "detail": f"run_end replans={end['payload'].get('replans')}와 replan 이벤트 {len(replans)}건이 다름"}
    elif len(replans) >= config.MAX_REPLAN:
        rules["excessive_replan"] = {"status": "warn", "detail": f"재계획 {len(replans)}회 (상한 {config.MAX_REPLAN})",
                                     "evidence": [e["seq"] for e in replans]}
    else:
        rules["excessive_replan"] = {"status": "ok", "detail": f"재계획 {len(replans)}회"}

    # ③ 계획에 없던 호출 — 계획 이벤트가 있어야 대조할 수 있다
    if not calls:
        rules["unplanned_tool"] = {"status": "ok" if complete else "unknown", "detail": "Tool 호출 없음"}
    elif not plans:
        rules["unplanned_tool"] = {"status": "unknown", "detail": "작업 계획 이벤트가 없어 대조할 수 없음"}
    else:
        planned = set(plans[-1]["payload"].get("value") or [])
        extra = [e for e in calls if e["payload"]["tool"] not in planned]
        rules["unplanned_tool"] = ({"status": "warn", "detail": "계획에 없던 호출: " + ", ".join(sorted({e["payload"]["tool"] for e in extra})),
                                    "evidence": [e["seq"] for e in extra]}
                                   if extra else {"status": "ok", "detail": f"계획 {sorted(planned)} 안에서만 호출"})

    statuses = [r["status"] for r in rules.values()]
    verdict = "anomaly" if "warn" in statuses else "unknown" if "unknown" in statuses else "normal"
    warnings = [{"rule": k, "label": RULES[k], **v} for k, v in rules.items() if v["status"] == "warn"]
    return {"verdict": verdict, "rules": rules, "warnings": warnings}


DIAGNOSE_SYSTEM = """너는 Agent 실행 로그 감사자다. 규칙 판정에서 경고가 나온 실행의 이벤트 요약을 읽고,
원인이 메인 Agent의 어느 단계(분석·계획·실행·판단·재계획) 또는 Tool·외부 API 쪽 문제인지, 무엇을 고치면 되는지
세 문장 이내 한국어로 진단한다. 로그에 없는 사실은 지어내지 않는다.
마크다운 기호(#, **, `, -, 표)는 쓰지 않는다. 화면이 마크다운을 그리지 않는다."""


def summarize_for_diagnosis(events: list[dict], check: dict) -> str:
    lines = [f"경고: {w['label']} — {w['detail']}" for w in check["warnings"]]
    for e in events:
        p = e["payload"]
        if e["type"] in ("decision", "replan", "run_end", "run_start"):
            lines.append(f"#{e['seq']} {e['type']} {json.dumps(p, ensure_ascii=False)[:200]}")
        elif e["type"] == "tool_call":
            lines.append(f"#{e['seq']} tool_call {p['tool']} {json.dumps(p.get('args'), ensure_ascii=False)[:120]} round={p.get('round')}")
        elif e["type"] == "tool_result" and not p.get("ok"):
            lines.append(f"#{e['seq']} tool_result {p['tool']} 실패 {p.get('code')}")
    return "\n".join(lines[:120])
