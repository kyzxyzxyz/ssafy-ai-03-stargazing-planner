"""SQLite 저장소 — 관측 계획(plans)과 실행 로그(run_logs) · 이상 징후 판정(run_checks)

DB 파일: data/stars.db (환경변수 DB_PATH 로 바꿀 수 있다, .gitignore 대상)
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
DB_PATH = Path(os.getenv("DB_PATH", Path(__file__).resolve().parent.parent / "data" / "stars.db"))

PLAN_COLS = ("plan_id", "place_id", "title", "place", "plan_date", "start_time", "end_time", "note", "lat", "lon", "created_at")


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
            place_id   TEXT,
            title      TEXT NOT NULL,              -- 관측지 이름
            place      TEXT,                       -- 주소
            plan_date  TEXT NOT NULL,              -- 관측하는 밤의 날짜
            start_time TEXT,
            end_time   TEXT,                       -- 자정을 넘기면 다음 날 새벽 (start_time 보다 작을 수 있다)
            note       TEXT,
            lat        REAL,                       -- 관측지 좌표 (다시 확인 · 캘린더용, 없으면 이름으로 찾는다)
            lon        REAL,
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
        cols = {r[1] for r in c.execute("PRAGMA table_info(plans)")}
        for col in ("lat", "lon"):                    # 좌표 열이 없던 예전 DB 에 덧붙인다
            if col not in cols:
                c.execute(f"ALTER TABLE plans ADD COLUMN {col} REAL")


# ── 관측 계획 (F3015 · F3016) ───────────────────────────────
def _row(r) -> dict:
    return {k: r[k] for k in PLAN_COLS}


def _night_minutes(hhmm: str | None) -> int | None:
    """관측하는 밤 기준 분. 정오 전 시각(00:00~11:59)은 그 밤의 다음 날 새벽으로 본다"""
    if not hhmm:
        return None
    h, m = map(int, hhmm.split(":"))
    return (h + (24 if h < 12 else 0)) * 60 + m


def overlaps(plan: dict, exclude_id: int | None = None) -> list[dict]:
    """같은 밤에 시간이 겹치는 계획. 시작 시각이 없으면 겹침을 판단하지 않는다.
    종료 시각이 없으면 시작 시각 한 점으로 본다. 자정을 넘기는 관측(21:00~02:00)도 한 구간으로 본다."""
    s1, e1 = _night_minutes(plan.get("start_time")), _night_minutes(plan.get("end_time"))
    if s1 is None:
        return []
    e1 = e1 if e1 is not None and e1 > s1 else s1
    found = []
    for other in list_plans(plan_date=str(plan["plan_date"])):
        if other["plan_id"] == exclude_id:
            continue
        s2, e2 = _night_minutes(other["start_time"]), _night_minutes(other["end_time"])
        if s2 is None:
            continue
        e2 = e2 if e2 is not None and e2 > s2 else s2
        if s1 < e2 and s2 < e1 or s1 == s2:
            found.append(other)
    return found


def _values(data: dict) -> tuple:
    return (data.get("place_id"), data["title"], data.get("place"), str(data["plan_date"]),
            data.get("start_time"), data.get("end_time"), data.get("note"), data.get("lat"), data.get("lon"))


def create_plan(data: dict) -> dict:
    data = dict(data, plan_date=str(data["plan_date"]))
    now = datetime.now(KST).isoformat(timespec="seconds")
    found = overlaps(data)
    with session() as c:
        cur = c.execute("INSERT INTO plans (place_id, title, place, plan_date, start_time, end_time, note, lat, lon, created_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", _values(data) + (now,))
        plan_id = cur.lastrowid
    return {"plan": get_plan(plan_id), "overlaps": found}


def list_plans(plan_date: str | None = None) -> list[dict]:
    with session() as c:
        if plan_date:
            rows = c.execute("SELECT * FROM plans WHERE plan_date = ? ORDER BY start_time", (plan_date,))
        else:
            rows = c.execute("SELECT * FROM plans ORDER BY plan_date, start_time, plan_id")
        return [_row(r) for r in rows]


def get_plan(plan_id: int) -> dict | None:
    with session() as c:
        r = c.execute("SELECT * FROM plans WHERE plan_id = ?", (plan_id,)).fetchone()
        return _row(r) if r else None


def update_plan(plan_id: int, data: dict) -> dict | None:
    if get_plan(plan_id) is None:
        return None
    data = dict(data, plan_date=str(data["plan_date"]))
    with session() as c:
        c.execute("UPDATE plans SET place_id=?, title=?, place=?, plan_date=?, start_time=?, end_time=?, note=?, lat=?, lon=?"
                  " WHERE plan_id=?", _values(data) + (plan_id,))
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
