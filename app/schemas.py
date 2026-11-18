"""요청 · 응답 형식. 라우터가 가져다 쓴다."""
from datetime import date

from pydantic import BaseModel


class PlanIn(BaseModel):
    perf_nm: str                      # 공연명
    watch_date: date                  # "2026-11-21" 형식만 통과
    start_time: str | None = None     # 모르면 비워 둔다 ("" 로 채우지 않는다)


class PlanOut(PlanIn):                # PlanIn의 칸 + 번호
    plan_id: int
