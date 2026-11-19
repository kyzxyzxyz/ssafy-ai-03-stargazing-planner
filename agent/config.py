"""실행 설정 — 키는 .env 에서 읽고, 상한 값은 한곳에 모은다"""
import os

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

GMS_BASE_URL = os.getenv("GMS_BASE_URL", "https://gms.ssafy.io/gmsapi/api.openai.com/v1")
MODEL = os.getenv("GMS_MODEL", "gpt-4.1-mini")
LLM_TIMEOUT = 30

MAX_REPLAN = 3          # 재계획 상한 (NF3004)
DETAIL_CAP = 20         # 한 단계에서 새로 부르는 공연 상세 조회 상한 (설계 시험 후 추가)
VENUE_CAP = 10          # 한 단계에서 새로 부르는 공연장 검색 상한
DEFAULT_GENRE = "대중음악"
WALK_SPEED_NOTE = "도보 시간은 가장 가까운 역까지 분속 67m로 계산했습니다."


# 검증용 결함 주입 (F3020 이상 징후를 일부러 만들 때만). repeat: 같은 목록 조회를 한 번 더, unplanned: 계획에 없는 공연장 검색
FAULT = os.getenv("AGENT_FAULT") or None


def gms_key() -> str | None:
    return os.getenv("GMS_API_KEY") or None
