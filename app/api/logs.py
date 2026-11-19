"""실행 로그 라우터 (F3014) — 목록 · 상세 · 삭제만. 기록을 고칠 수 있으면 관찰의 의미가 없어 수정 API 는 두지 않는다"""
from fastapi import APIRouter, HTTPException

from .. import db
from ..schemas import LogCheck, LogEvent, LogSession

router = APIRouter(prefix="/api/logs", tags=["logs"])
NOT_FOUND = "그런 세션의 실행 로그가 없습니다."


@router.get("", response_model=list[LogSession], summary="실행 로그 세션 목록")
def list_sessions():
    return db.list_sessions()


@router.get("/{session_id}", response_model=list[LogEvent], summary="세션 실행 로그 상세 (발생 순서)")
def get_session(session_id: str):
    events = db.get_session_events(session_id)
    if not events:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return events


@router.get("/{session_id}/checks", response_model=list[LogCheck], summary="세션 실행별 이상 징후 판정·진단 (F3020)")
def get_checks(session_id: str):
    return db.get_checks(session_id)


@router.delete("/{session_id}", status_code=204, summary="세션 실행 로그 삭제")
def delete_session(session_id: str):
    if not db.delete_session(session_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
