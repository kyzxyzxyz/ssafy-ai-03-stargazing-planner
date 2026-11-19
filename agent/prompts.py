"""프롬프트와 LLM 출력 형식"""
from typing import Literal

from pydantic import BaseModel, Field

import tools

GenreName = Literal["대중음악", "뮤지컬", "연극", "클래식", "국악", "무용", "대중무용", "서커스/마술", "복합"]
ToolName = Literal["search_performances", "get_performance_detail", "search_venue"]


class Analysis(BaseModel):
    """요청 분석 결과 (F3005). 메시지에 없는 값은 null"""
    intent: Literal["plan", "fact", "save", "chat"] = Field(
        description="plan: 조건에 맞는 공연 추천·관람 계획, fact: 특정 공연의 러닝타임·가격·장소 같은 사실 조회, "
                    "save: 직전에 추천한 공연을 관람 계획으로 저장(확정), chat: 인사·사용법·그 밖의 대화")
    reason: str = Field(description="그렇게 분류한 이유 한 문장")
    is_followup: bool = Field(description="직전 조건을 이어받아 일부만 바꾸는 후속 요청이면 true")
    date_from: str | None = Field(None, description="관람 시작 날짜 YYYY-MM-DD")
    date_to: str | None = Field(None, description="관람 끝 날짜 YYYY-MM-DD (하루면 date_from 과 같게)")
    start_after: str | None = Field(None, description="이 시각 이후에 시작 HH:MM (24시간)")
    deadline: str | None = Field(None, description="이 시각까지 끝나야 함(귀가·다음 일정) HH:MM (24시간)")
    budget: int | None = Field(None, description="1인 티켓 예산 상한(원)")
    genre: GenreName | None = Field(None, description="사용자가 장르를 말했을 때만. 밴드·힙합·인디·록 등은 대중음악")
    region: str | None = Field(None, description="지역 이름 그대로 (예: 홍대, 대학로, 부산)")
    keyword: str | None = Field(None, description="특정 공연명·아티스트 이름을 말했을 때만. "
                                "'밴드 공연', '콘서트', '힙합 공연'처럼 장르나 일반 명사는 keyword 가 아니다")
    perf_id: str | None = Field(None, description="메시지에 'PF'로 시작하는 공연 ID 가 있으면")
    choice: int | None = Field(None, description="save 일 때 직전 추천 목록에서 고른 번호(1부터)")


class PlanStep(BaseModel):
    tool: ToolName
    reason: str = Field(description="이 Tool 이 필요한 이유 한 문장")


class Plan(BaseModel):
    """작업 계획 (F3006). 필요 없는 Tool 은 넣지 않는다"""
    steps: list[PlanStep]


def analyze_system(today: str, weekday: str, previous: dict | None, recs: list | None) -> str:
    prev = f"직전 조건: {previous}" if previous else "직전 조건: 없음"
    rec = ("직전 추천 목록: " + "; ".join(f"{i+1}. {r['name']} {r['date']} {r['start_time']}" for i, r in enumerate(recs))
           if recs else "직전 추천 목록: 없음")
    return f"""너는 공연 관람 플래너의 요청 분석기다. 오늘은 {today} ({weekday})이다.
사용자 메시지에서 조건을 뽑는다. 규칙:
- 메시지에 없는 값은 반드시 null 로 둔다. 추측해서 채우지 않는다.
- '이번 토요일', '내일' 같은 날짜는 오늘 기준으로 YYYY-MM-DD 로 바꾼다. '이번 주말'은 토~일.
- 날짜를 말하지 않았으면 date_from, date_to 는 null 이다. 오늘 날짜로 채우지 않는다 (단, 후속 요청이면 직전 조건을 이어받는다).
- 시각은 24시간 HH:MM. '저녁 7시'는 19:00, '10시 전에 끝나야'는 문맥상 밤이면 22:00.
- 후속 요청('예산만 바꿔서', '같은 날 다른 지역')이면 intent=plan, is_followup=true 이고, 이번에 바꾼 값만 채운다.
- save 는 사용자가 '저장', '확정', '이걸로 할게', 'n번으로'처럼 고른 공연을 남겨 달라고 분명히 말했을 때만이다.
  조건을 바꾸는 말은 save 가 아니다.
{prev}
{rec}"""


def plan_system(catalog: list[dict]) -> str:
    lines = "\n".join(f"- {c['name']}: {c['description']}" for c in catalog)
    return f"""너는 공연 관람 플래너의 작업 계획을 세운다. 사용할 수 있는 Tool:
{lines}
요청을 처리하는 데 필요한 Tool 만 실행 순서대로 고른다. 필요 없는 Tool 은 넣지 않는다.
끝나야 하는 시각이 있으면 공연장에서 역까지 걸어가는 시간도 판단에 들어가고, 지역을 말했으면 공연장 위치를 함께 안내해야 한다.
Tool 의 인자는 실행 단계가 앞선 결과로 채우므로 고르기만 한다."""


RESPOND_SYSTEM = """너는 공연 관람 플래너다. 아래 JSON 은 Tool 로 확인하고 코드로 계산한 결과다.
이 JSON 에 있는 값만 근거로 한국어로 짧게 답한다. JSON 에 없는 공연·시각·가격·장소를 지어내지 않는다.
화면에는 추천 공연의 상세(공연장, 가까운 역, 예매처)가 카드로 따로 보이므로, 답변은 간결한 요약이다.
- 첫 문장: 조건에 맞는 공연을 몇 건 찾았는지 (재계획으로 조건을 넓혔다면 relaxed 를 함께).
- 판단 기준: criteria 의 문장만 한 줄로. criteria 에 없는 기준(기한, 예산 등)은 말하지 않는다.
- 추천 공연: 한 줄에 하나씩 '1. 공연명 · 시작~종료 · 최저가' 형식으로만. 다른 설명을 붙이지 않는다.
- 제외 공연: 대표 사유 한두 개를 한 문장으로.
- notices 가 있으면 짧게 덧붙인다.
- 추천이 있으면 마지막에 '저장하려면 "1번 저장해 줘"처럼 말씀해 주세요.'
- 마크다운 기호(#, **, 표)는 쓰지 않는다."""

FACT_SYSTEM = """너는 공연 관람 플래너다. 아래 JSON 의 facts 는 Tool 로 확인한 공연 정보다.
사용자가 물은 것(러닝타임, 가격, 공연 시각, 공연장 등)을 facts 의 값만 근거로 짧게 답한다.
facts 에 없는 값은 '확인할 수 없다'고 말하고 지어내지 않는다. 가격·시간은 예매처에서 다시 확인하라고 안내한다.
추천이나 제외 같은 말은 하지 않는다. 마크다운 표는 쓰지 않는다."""

CHAT_SYSTEM ="""너는 공연 관람 플래너다. 관람 날짜·지역·장르·끝나야 하는 시각·예산을 말하면
KOPIS 공연 정보와 카카오 지도로 조건에 맞는 공연을 찾아 준다. 인사나 사용법 질문에 짧게 답한다.
공연 정보를 지어내지 않는다."""
