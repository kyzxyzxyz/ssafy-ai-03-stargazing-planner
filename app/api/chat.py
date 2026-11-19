"""대화 라우터 — 메인 Agent 를 한 번 실행하고 답변과 실행 과정을 함께 돌려준다"""
from fastapi import APIRouter

from agent.graph import ConcertAgent

from .. import db
from ..schemas import ChatIn, ChatOut

router = APIRouter(prefix="/api/chat", tags=["chat"])
agent = ConcertAgent(plan_saver=db.create_plan,       # 관람 계획 확정은 Tool 이 아니라 저장소가 직접 한다
                     check_lookup=db.latest_check)    # 로깅 Agent 의 이상 징후 판정을 참조 (F3020)


@router.post("", response_model=ChatOut, summary="대화 요청 (Agent 실행)")
def chat(req: ChatIn):
    return agent.run(req.session_id, req.message)
