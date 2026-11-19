"""SQLite 저장소 — 관람 계획(plans)과 실행 로그(run_logs)

DB 파일: data/concert.db (환경변수 DB_PATH 로 바꿀 수 있다, .gitignore 대상)
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
DB_PATH = Path(os.getenv("DB_PATH", Path(__file__).resolve().parent.parent / "data" / "concert.db"))

PLAN_COLS = ("plan_id", "perf_id", "perf_nm", "venue_name", "watch_date", "start_time", "end_time", "price", "created_at")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def session():
    """연결을 열고, 끝나면 커밋하고 닫는다 (Windows 에서 파일이 잠겨 남지 않도록)"""
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init():
    with session() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS plans (
            plan_id    INTEGER PRIMARY KEY AUTOINCREMENT,
            perf_id    TEXT,
            perf_nm    TEXT NOT NULL,
            venue_name TEXT,
            watch_date TEXT NOT NULL,
            start_time TEXT,
            end_time   TEXT,
            price      INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS run_logs (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            run_id     TEXT NOT NULL,
            seq        INTEGER NOT NULL,
            ts         TEXT NOT NULL,
            type       TEXT NOT NULL,
            payload    TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_run_logs_session ON run_logs(session_id, id);
        CREATE TABLE IF NOT EXISTS run_checks (
            run_id           TEXT PRIMARY KEY,
            session_id       TEXT NOT NULL,
            verdict          TEXT NOT NULL,      -- normal · anomaly · unknown(판정 불가)
            rules            TEXT NOT NULL,      -- 규칙별 판정과 근거 이벤트 seq
            warnings         INTEGER NOT NULL,   -- 경고 수 (진단과 섞지 않는다)
            checked_at       TEXT NOT NULL,
            diagnosis_status TEXT,               -- 진단 안 함(NULL) · pending · done · failed
            diagnosis        TEXT                -- LLM 진단 (판정과 따로)
        );
        """)


# ── 관람 계획 (F3015 · F3016) ───────────────────────────────
def _row(r) -> dict:
    return {k: r[k] for k in PLAN_COLS}


def _minutes(hhmm: str | None) -> int | None:
    if not hhmm:
        return None
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def overlaps(plan: dict, exclude_id: int | None = None) -> list[dict]:
    """같은 날짜에 시간이 겹치는 계획. 시작 시각이 없으면 겹침을 판단하지 않는다.
    종료 시각이 없으면 시작 시각 한 점으로 본다."""
    s1, e1 = _minutes(plan.get("start_time")), _minutes(plan.get("end_time"))
    if s1 is None:
        return []
    e1 = e1 if e1 is not None and e1 > s1 else s1
    found = []
    for other in list_plans(watch_date=str(plan["watch_date"])):
        if other["plan_id"] == exclude_id:
            continue
        s2, e2 = _minutes(other["start_time"]), _minutes(other["end_time"])
        if s2 is None:
            continue
        e2 = e2 if e2 is not None and e2 > s2 else s2
        if s1 < e2 and s2 < e1 or s1 == s2:
            found.append(other)
    return found


def create_plan(data: dict) -> dict:
    data = {k: (str(v) if k == "watch_date" else v) for k, v in data.items()}
    now = datetime.now(KST).isoformat(timespec="seconds")
    found = overlaps(data)
    with session() as c:
        cur = c.execute(
            "INSERT INTO plans (perf_id, perf_nm, venue_name, watch_date, start_time, end_time, price, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (data.get("perf_id"), data["perf_nm"], data.get("venue_name"), data["watch_date"],
             data.get("start_time"), data.get("end_time"), data.get("price"), now))
        plan_id = cur.lastrowid
    return {"plan": get_plan(plan_id), "overlaps": found}


def list_plans(watch_date: str | None = None) -> list[dict]:
    with session() as c:
        if watch_date:
            rows = c.execute("SELECT * FROM plans WHERE watch_date = ? ORDER BY start_time", (watch_date,))
        else:
            rows = c.execute("SELECT * FROM plans ORDER BY watch_date, start_time, plan_id")
        return [_row(r) for r in rows]


def get_plan(plan_id: int) -> dict | None:
    with session() as c:
        r = c.execute("SELECT * FROM plans WHERE plan_id = ?", (plan_id,)).fetchone()
        return _row(r) if r else None


def update_plan(plan_id: int, data: dict) -> dict | None:
    if get_plan(plan_id) is None:
        return None
    data = {k: (str(v) if k == "watch_date" else v) for k, v in data.items()}
    with session() as c:
        c.execute("UPDATE plans SET perf_id=?, perf_nm=?, venue_name=?, watch_date=?, start_time=?, end_time=?, price=?"
                  " WHERE plan_id=?",
                  (data.get("perf_id"), data["perf_nm"], data.get("venue_name"), data["watch_date"],
                   data.get("start_time"), data.get("end_time"), data.get("price"), plan_id))
    return {"plan": get_plan(plan_id), "overlaps": overlaps(data, exclude_id=plan_id)}


def delete_plan(plan_id: int) -> bool:
    with session() as c:
        return c.execute("DELETE FROM plans WHERE plan_id = ?", (plan_id,)).rowcount > 0


# ── 실행 로그 (F3013 · F3014) — 추가 · 조회 · 삭제만, 수정 함수는 두지 않는다 ──
def append_event(event: dict):
    with session() as c:
        c.execute("INSERT INTO run_logs (session_id, run_id, seq, ts, type, payload) VALUES (?, ?, ?, ?, ?, ?)",
                  (event["session_id"], event["run_id"], event["seq"], event["ts"], event["type"],
                   json.dumps(event["payload"], ensure_ascii=False)))


def list_sessions() -> list[dict]:
    with session() as c:
        rows = c.execute("""SELECT session_id, COUNT(*) AS events, COUNT(DISTINCT run_id) AS runs,
                                   MIN(ts) AS first_ts, MAX(ts) AS last_ts
                            FROM run_logs GROUP BY session_id ORDER BY MAX(id) DESC""")
        return [dict(r) for r in rows]


def get_session_events(session_id: str) -> list[dict]:
    with session() as c:
        rows = c.execute("SELECT run_id, seq, ts, type, payload FROM run_logs WHERE session_id = ? ORDER BY id",
                         (session_id,))
        return [dict(r, payload=json.loads(r["payload"])) for r in rows]


def delete_session(session_id: str) -> bool:
    with session() as c:
        c.execute("DELETE FROM run_checks WHERE session_id = ?", (session_id,))
        return c.execute("DELETE FROM run_logs WHERE session_id = ?", (session_id,)).rowcount > 0


# ── 이상 징후 판정 (F3020) — 판정과 진단을 따로 남긴다 ─────────
def save_check(check: dict):
    now = datetime.now(KST).isoformat(timespec="seconds")
    with session() as c:
        c.execute("INSERT OR REPLACE INTO run_checks (run_id, session_id, verdict, rules, warnings, checked_at,"
                  " diagnosis_status, diagnosis) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                  (check["run_id"], check["session_id"], check["verdict"],
                   json.dumps(check["rules"], ensure_ascii=False), len(check["warnings"]), now,
                   "pending" if check["verdict"] == "anomaly" else None))


def save_diagnosis(run_id: str, status: str, text: str | None):
    with session() as c:
        c.execute("UPDATE run_checks SET diagnosis_status = ?, diagnosis = ? WHERE run_id = ?", (status, text, run_id))


def _check_row(r) -> dict:
    return dict(r, rules=json.loads(r["rules"]))


def get_checks(session_id: str) -> list[dict]:
    with session() as c:
        rows = c.execute("SELECT * FROM run_checks WHERE session_id = ? ORDER BY checked_at, rowid", (session_id,))
        return [_check_row(r) for r in rows]


def latest_check(session_id: str) -> dict | None:
    with session() as c:
        r = c.execute("SELECT * FROM run_checks WHERE session_id = ? ORDER BY rowid DESC LIMIT 1", (session_id,)).fetchone()
        return _check_row(r) if r else None
