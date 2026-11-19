"""관측 계획 라우터 (F3015 · F3016) — 같은 밤에 시간이 겹치면 저장은 하되 overlaps 로 알린다"""
from fastapi import APIRouter, HTTPException

from .. import db
from ..schemas import PlanIn, PlanOut, PlanSaved

router = APIRouter(prefix="/api/plans", tags=["plans"])
NOT_FOUND = "그런 관측 계획이 없습니다."


@router.post("", response_model=PlanSaved, status_code=201, summary="관측 계획 저장")
def create_plan(plan: PlanIn):
    return db.create_plan(plan.model_dump())


@router.get("", response_model=list[PlanOut], summary="관측 계획 목록")
def list_plans():
    return db.list_plans()


@router.get("/{plan_id}", response_model=PlanOut, summary="관측 계획 상세")
def get_plan(plan_id: int):
    plan = db.get_plan(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return plan


@router.put("/{plan_id}", response_model=PlanSaved, summary="관측 계획 수정")
def update_plan(plan_id: int, plan: PlanIn):
    saved = db.update_plan(plan_id, plan.model_dump())
    if saved is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return saved


@router.delete("/{plan_id}", status_code=204, summary="관측 계획 삭제")
def delete_plan(plan_id: int):
    if not db.delete_plan(plan_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
