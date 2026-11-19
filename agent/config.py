"""실행 설정 — 키는 .env 에서 읽고, 상한 값은 한곳에 모은다"""
import os

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

GMS_BASE_URL = os.getenv("GMS_BASE_URL", "https://gms.ssafy.io/gmsapi/api.openai.com/v1")
MODEL = os.getenv("GMS_MODEL", "gpt-4.1-mini")
LLM_TIMEOUT = 30

MAX_REPLAN = 3          # 재계획 상한 (NF3004)
MAX_SITES = 6           # 한 번에 판단할 관측지 수 (가까운 순) — 외부 API 호출 수를 묶는다
MAX_NIGHTS = 4          # 한 번에 판단할 밤의 수 (단기예보 범위)
FORECAST_DAYS = 3       # 기상청 단기예보가 있는 대략의 범위(일)
# 길찾기 API 없이 직선거리로 이동 시간을 추정한다 → 추정이라는 사실을 밝힌다
TRAVEL_NOTE = "이동 시간은 직선거리의 1.3배를 시속 60km로 달린다고 보고 추정했습니다. 실제와 다를 수 있습니다."


# 검증용 결함 주입 (F3020 이상 징후를 일부러 만들 때만). repeat: 같은 관측지 조회를 한 번 더, unplanned: 계획에 없는 예보 조회
FAULT = os.getenv("AGENT_FAULT") or None


def gms_key() -> str | None:
    return os.getenv("GMS_API_KEY") or None
