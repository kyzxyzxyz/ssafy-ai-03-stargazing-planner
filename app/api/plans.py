"""관람 계획 라우터 — prefix 덕분에 경로 앞부분(/api/plans)을 한 번만 적는다."""
from fastapi import APIRouter, HTTPException

from ..schemas import PlanIn, PlanOut
from ..store import PLANS

router = APIRouter(prefix="/api/plans", tags=["plans"])
NOT_FOUND = "그런 관람 계획이 없습니다."


@router.post("", response_model=PlanOut, status_code=201, summary="관람 계획 저장")
def create_plan(plan: PlanIn):
    plan_id = max(PLANS, default=0) + 1
    PLANS[plan_id] = {"plan_id": plan_id, **plan.model_dump()}
    return PLANS[plan_id]


@router.get("", response_model=list[PlanOut], summary="관람 계획 목록")
def list_plans():
    return list(PLANS.values())


@router.get("/{plan_id}", response_model=PlanOut, summary="관람 계획 상세")
def get_plan(plan_id: int):
    if plan_id not in PLANS:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return PLANS[plan_id]


@router.put("/{plan_id}", response_model=PlanOut, summary="관람 계획 수정")
def update_plan(plan_id: int, plan: PlanIn):      # 경로 + 본문
    if plan_id not in PLANS:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    PLANS[plan_id].update(plan.model_dump())
    return PLANS[plan_id]


@router.delete("/{plan_id}", status_code=204, summary="관람 계획 삭제")
def delete_plan(plan_id: int):                    # 돌려줄 내용 없음
    if PLANS.pop(plan_id, None) is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
