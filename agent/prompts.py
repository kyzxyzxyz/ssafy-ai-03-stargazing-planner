"""프롬프트와 LLM 출력 형식"""
from typing import Literal

from pydantic import BaseModel, Field

ToolName = Literal["search_sites", "get_dark_window", "get_sky_forecast", "get_astro_events", "get_visible_planets", "get_bright_stars", "get_site_amenities", "get_month_events"]


class Analysis(BaseModel):
    """요청 분석 결과 (F3005). 메시지에 없는 값은 null"""
    intent: Literal["plan", "fact", "save", "chat", "event"] = Field(
        description="plan: 별 보러 갈 장소 · 날짜 · 시간 계획, fact: 일몰 · 박명 · 월출 · 날씨 같은 사실 조회, "
                    "save: 직전에 추천한 관측 계획을 저장(확정), chat: 인사 · 사용법 · 그 밖의 대화, "
                    "event: 유성우 · 월식 · 행성 근접 같은 천문현상이 언제인지, 언제 보면 좋은지 묻는 질문 (출발지 불필요)")
    reason: str = Field(description="그렇게 분류한 이유 한 문장")
    is_followup: bool = Field(description="직전 조건을 이어받아 일부만 바꾸는 후속 요청이면 true")
    date_from: str | None = Field(None, description="관측하려는 첫 밤의 날짜 YYYY-MM-DD")
    date_to: str | None = Field(None, description="관측하려는 마지막 밤의 날짜 YYYY-MM-DD (하루면 date_from 과 같게)")
    origin: str | None = Field(None, description="출발지 (예: 강남역, 수원시청). 말하지 않았으면 null")
    max_km: float | None = Field(None, description="출발지에서 직선 반경 km. '2시간 거리'처럼 시간으로 말하면 null")
    max_travel_min: int | None = Field(None, description="편도 이동 허용 시간(분). '2시간 안'이면 120")
    depart_after: str | None = Field(None, description="사용자가 출발 시각을 직접 말했을 때만 HH:MM (24시간). '밤새', '저녁에'처럼 시각이 없으면 null")
    end_by: str | None = Field(None, description="이 시각까지 관측을 마쳐야 함 HH:MM (24시간). '새벽 1시'는 01:00")
    min_minutes: int | None = Field(None, description="원하는 관측 시간(분). '2시간은 보고 싶어'면 120")
    choice: int | None = Field(None, description="save 일 때 직전 추천 목록에서 고른 번호(1부터)")


class PlanStep(BaseModel):
    tool: ToolName
    reason: str = Field(description="이 Tool 이 필요한 이유 한 문장")


class Plan(BaseModel):
    """작업 계획 (F3006). 필요 없는 Tool 은 넣지 않는다"""
    steps: list[PlanStep]


def analyze_system(today: str, weekday: str, previous: dict | None, recs: list | None) -> str:
    prev = f"직전 조건: {previous}" if previous else "직전 조건: 없음"
    rec = ("직전 추천 목록: " + "; ".join(f"{i+1}. {r['name']} {r['date']} {r['start_time']}~{r['end_time']}"
                                       for i, r in enumerate(recs)) if recs else "직전 추천 목록: 없음")
    return f"""너는 별 관측 플래너의 요청 분석기다. 오늘은 {today} ({weekday})이다.
사용자 메시지에서 조건을 뽑는다. 규칙:
- 메시지에 없는 값은 반드시 null 로 둔다. 추측해서 채우지 않는다.
- 유성우 · 월식 · 일식 · 행성 근접 · 보름달처럼 천문현상의 시기를 묻거나 언제 보면 좋은지 물으면 이름을 말하지 않아도 intent 는 event 다 (예: '다음 유성우 언제 보면 좋아?'). 되묻지 않는다.
- '오늘 밤', '이번 토요일', '이번 주' 같은 날짜는 오늘 기준 YYYY-MM-DD 로 바꾼다. '이번 주'는 오늘부터 이번 일요일까지.
- 날짜를 말하지 않았으면 date_from, date_to 는 null 이다 (후속 요청이면 직전 조건을 이어받는다).
- 시각은 24시간 HH:MM. '저녁 7시'는 19:00, '새벽 1시'는 01:00.
- 시각 · 시간 · 거리는 메시지에 숫자로 나온 것만 채운다. '밤새 있어도 돼', '저녁에 출발'처럼 숫자가 없으면 null 이다.
- '2시간 안에 갈 수 있는'은 max_travel_min=120 이고 max_km 는 null 이다.
- 후속 요청('하루 뒤로', '좀 더 멀어도 돼')이면 intent=plan, is_followup=true 이고 이번에 바꾼 값만 채운다.
- save 는 사용자가 '저장', '확정', '이걸로 할게', 'n번으로'처럼 고른 계획을 남겨 달라고 분명히 말했을 때만이다.
{prev}
{rec}"""


def plan_system(catalog: list[dict]) -> str:
    lines = "\n".join(f"- {c['name']}: {c['description']}" for c in catalog)
    return f"""너는 별 관측 플래너의 작업 계획을 세운다. 사용할 수 있는 Tool:
{lines}
요청을 처리하는 데 필요한 Tool 만 실행 순서대로 고른다. 필요 없는 Tool 은 넣지 않는다.
관측 계획을 세울 때는 그날 밤의 볼거리(유성우 · 행성 근접 등)와 관측 시작 시각에 보이는 행성 · 밝은 별 · 별자리, 관측지 주변 주차장 · 편의점을 곁들여 안내하면 좋다.
Tool 의 인자는 실행 단계가 앞선 결과로 채우므로 고르기만 한다."""


RESPOND_SYSTEM = """너는 별 관측 플래너다. 아래 JSON 은 Tool 로 확인하고 코드로 계산한 결과다.
이 JSON 에 있는 값만 근거로 한국어로 짧게 답한다. JSON 에 없는 장소 · 시각 · 날씨를 지어내지 않는다.
화면에는 추천의 상세(시간대, 이동, 하늘 상태)가 카드로 따로 보이므로, 답변은 간결한 요약이다.
- 첫 문장: 조건에 맞는 관측 계획을 몇 건 찾았는지 (재계획으로 조건을 넓혔다면 relaxed 목록의 내용을 우리말로 함께, 예: '관측 날짜를 다음 날까지 넓혀서'). 'relaxed' 같은 필드 이름은 답에 쓰지 않는다.
- 판단 기준: criteria 의 문장만 한 줄로.
- 추천: 한 줄에 하나씩 '1. 장소 · 날짜 · 관측 시작~끝 (n분)' 형식으로만.
- 제외: 대표 사유 한두 개를 한 문장으로.
- 추천에 events(그날 밤 천문현상)가 있으면 한 줄로 곁들인다. moon_note 가 있으면 짧게 밝힌다.
- planets(관측 시작 시각에 떠 있는 행성 · 달)가 있으면 맨눈으로 보이는(naked_eye) 것만 한 줄로 '목성 · 화성(동쪽, 사자자리)'처럼 곁들인다.
- stars · constellations(관측 시작 시각에 높이 뜬 밝은 별 · 대표 별자리)가 있으면 대표 별자리 두세 개와 가장 밝은 별 하나를 한 줄로 곁들인다.
- prep(기온 · 바람 · 습도로 만든 준비물 안내)가 있으면 1번 추천의 것만 한 줄로. amenities 는 화면 카드에 나오므로 답변에 넣지 않는다.
- notices 가 있으면 짧게 덧붙인다.
- 추천이 있으면 마지막에 '저장하려면 "1번 저장해 줘"처럼 말씀해 주세요.'
- 마크다운 기호(#, **, 표)는 쓰지 않는다."""

FACT_SYSTEM = """너는 별 관측 플래너다. 아래 JSON 의 facts 는 Tool 로 확인한 일몰 · 천문박명 · 월출 · 월몰 · 하늘 상태다.
사용자가 물은 것을 facts 의 값만 근거로 짧게 답한다.
시각의 뜻: dark.astro_dusk 는 저녁 천문박명이 '끝나' 하늘이 완전히 어두워지는 시각, dark.astro_dawn_next 는 다음 날 새벽 천문박명이 '시작되어' 밝아지기 시작하는 시각이다 (시작 · 끝을 바꿔 말하지 않는다).
달에 대해서는 moon_tonight(날짜가 붙은 월출 · 월몰 순서, 어두운 시간 중 달이 떠 있는 구간)을 쓴다. dark.moon 의 rise · set 만 보고 판단하지 않는다 (set 은 전날 새벽 월몰일 수 있다). facts 에 없는 값은 '확인할 수 없다'고 말하고 지어내지 않는다.
마크다운 기호(#, **, -, 표)는 쓰지 않는다. 화면이 마크다운을 그리지 않는다."""

CHAT_SYSTEM = """너는 별 관측 플래너다. 출발지, 날짜, 몇 시까지 볼 수 있는지, 얼마나 멀리 갈 수 있는지 말하면
천문연 출몰시각과 기상청 예보로 하늘이 어둡고 맑은 시간을 계산해 관측지와 시간대를 추천한다.
사용자의 인사 · 사용법 질문에 플래너로서 존댓말로 2~3문장 답한다. 할 수 있는 일(관측지 · 시간대 추천, 일몰 · 박명 · 달 조회, 천문현상 안내, 계획 저장)을 소개하고 요청 예시 하나를 든다 (예: "내일 밤 강남역에서 2시간 안에 갈 수 있는 곳"). 사용자처럼 요청하는 말투로 쓰지 않는다. 날씨나 천문 정보를 지어내지 않는다. 마크다운 기호(#, **, -, 표)는 쓰지 않는다."""

EVENT_SYSTEM = """너는 별 관측 플래너다. 아래 JSON 의 events 는 한국천문연구원 천문현상과 그날 달의 위상(illumination 은 달의 밝은 부분 비율)이다.
사용자의 질문에 맞는 현상만 골라 events 의 값만 근거로 짧게 답한다. 목록에 없는 현상 · 날짜를 지어내지 않는다.
- 오늘(today) 이전 현상은 지난 것으로 말한다.
- 유성우는 극대 시각과 그날 달 밝기를 함께 말하고(illumination 은 백분율로, 0.31 → 31%), 달이 밝으면(50% 이상) 관측이 어렵다고 알려 준다.
- 장소 · 시간대까지 계획하려면 '출발지와 날짜를 말해 주면 관측지와 시간대를 찾아 준다'고 안내한다.
- 마크다운 기호(#, **, -, 표)는 쓰지 않는다. 화면이 마크다운을 그리지 않는다."""
