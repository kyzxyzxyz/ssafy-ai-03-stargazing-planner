"""요청 · 응답 형식. 라우터가 가져다 쓴다."""
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, model_validator

HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


def _night(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return (h + (24 if h < 12 else 0)) * 60 + m          # 정오 전 시각은 그 밤의 다음 날 새벽


# ── 관측 계획 ───────────────────────────────────────────────
class PlanIn(BaseModel):
    title: str = Field(min_length=1, description="관측지 이름")
    plan_date: date = Field(description="관측하는 밤의 날짜 (YYYY-MM-DD). 새벽까지 이어져도 시작한 밤의 날짜")
    start_time: str | None = Field(None, pattern=HHMM, description="관측 시작 HH:MM. 모르면 비워 둔다")
    end_time: str | None = Field(None, pattern=HHMM, description="관측 끝 HH:MM. 자정을 넘기면 새벽 시각 (예: 02:00)")
    place_id: str | None = Field(None, description="카카오 장소 ID")
    place: str | None = Field(None, description="주소")
    note: str | None = Field(None, max_length=200, description="메모 (예: 늦어도 19:10 출발)")
    lat: float | None = Field(None, ge=32, le=39, description="관측지 위도 (추천에서 저장하면 채워진다)")
    lon: float | None = Field(None, ge=124, le=132, description="관측지 경도")

    @model_validator(mode="after")
    def end_after_start(self):
        if self.start_time and self.end_time and _night(self.end_time) <= _night(self.start_time):
            raise ValueError("end_time 은 start_time 보다 늦어야 합니다 (자정을 넘기면 새벽 시각으로).")
        return self


class PlanOut(PlanIn):
    plan_id: int
    created_at: str = Field(description="생성 일시 (KST)")


class PlanSaved(BaseModel):
    plan: PlanOut
    overlaps: list[PlanOut] = Field(description="같은 밤에 시간이 겹치는 다른 계획 (저장은 막지 않는다)")


# ── 대화 ───────────────────────────────────────────────────
class ChatIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)


class ChatOut(BaseModel):
    session_id: str
    run_id: str
    intent: str | None = Field(description="plan(관측 계획) · fact(일몰·박명·달·날씨 조회) · save · chat")
    intent_reason: str | None
    status: str = Field(description="ok · need_info · no_key · error · tool_error · replan_limit · no_fit")
    answer: str
    conditions: dict[str, Any]
    plan: list[dict[str, Any]] = Field(description="[{tool, reason}] 이번 요청의 작업 계획")
    steps: list[dict[str, Any]] = Field(description="[{step, status, round, info}] 실행 단계 순서")
    tool_calls: list[dict[str, Any]] = Field(description="[{tool, args, ok, code, elapsed_ms, round}] round = 재계획 회차")
    replans: int
    relaxed: list[str]
    origin: dict[str, Any] | None = Field(None, description="출발지 {name, address, lat, lon}")
    recommendations: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    facts: list[dict[str, Any]]
    notices: list[str]
    saved: PlanSaved | None
    previous_check: dict[str, Any] | None = Field(description="같은 세션 직전 실행의 이상 징후 판정 (로깅 Agent 결과 참조)")
    llm_calls: int
    elapsed_ms: int


# ── 실행 로그 ───────────────────────────────────────────────
class LogSession(BaseModel):
    session_id: str
    events: int
    runs: int
    first_ts: str
    last_ts: str


class LogEvent(BaseModel):
    run_id: str
    seq: int
    ts: str
    type: str = Field(description="run_start · step_start · step_end · tool_call · tool_result · decision · replan · run_end")
    payload: dict[str, Any]


class LogCheck(BaseModel):
    run_id: str
    session_id: str
    verdict: str = Field(description="normal(이상 없음) · anomaly(이상) · unknown(근거 이벤트가 없어 판정 불가)")
    rules: dict[str, Any] = Field(description="repeated_call · excessive_replan · unplanned_tool 별 {status, detail, evidence}")
    warnings: int = Field(description="경고 수 (진단과 섞지 않는다)")
    checked_at: str
    diagnosis_status: str | None = Field(description="NULL(정상이라 진단 안 함) · pending · done · failed")
    diagnosis: str | None = Field(description="LLM 원인 진단 (이상 판정에만)")
