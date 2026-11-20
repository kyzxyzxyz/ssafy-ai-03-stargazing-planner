# Stargazing Planner — Agent 기반 별 관측 플래너

"내일 밤 강남역에서 출발, 2시간 안에 갈 수 있는 곳에서 새벽 1시까지 별 보고 싶어" 같은 요청을 받아, 외부 API Tool로 주변 관측지 · 천문박명 · 달 · 구름을 확인하고 **하늘이 어둡고 맑은 시간**을 계산해 관측지와 시간대를 추천한다.

## 제출 문서

| 산출물 | 파일 |
|---|---|
| 요구사항 정의서 (도메인 근거, 요구사항 표, 기획 검증) | [docs/기획서.md](docs/기획서.md) |
| Agent 설계 문서 | [docs/Agent 설계 문서.md](docs/Agent%20설계%20문서.md) |
| Tool 정의서 | [docs/Tool 정의서.md](docs/Tool%20정의서.md) |
| API 명세서 | [docs/API 명세서.md](docs/API%20명세서.md) |
| 검증 결과 | [docs/검증 결과.md](docs/검증%20결과.md) |
| 실행 로그 샘플 (대표 시나리오 10건) | [docs/실행 로그 샘플/](docs/실행%20로그%20샘플) |
| 확인 항목별 화면 캡처 | [docs/화면 캡처/](docs/화면%20캡처) |
| 셀프 체크리스트 | [docs/셀프체크리스트.xlsx](docs/셀프체크리스트.xlsx) |
| 상호 체크리스트 (파트너 점검) | [docs/상호체크리스트.xlsx](docs/상호체크리스트.xlsx) |

## 기능

| 기능 | 내용 |
|---|---|
| Tool (F3001~F3004) | 카카오 로컬(출발지 · 천문대 · 별 관측지), 천문연 출몰시각 · 월령(일몰 · 천문박명 · 월출 · 월몰 · 달의 밝기), 기상청 단기예보(시간대별 하늘 상태 · 강수). 보조로 천문연 천문현상(그날 밤 볼거리)과 Visible Planets(관측 시작 시각에 보이는 행성), 밝은 별 · 대표 별자리(외부 API 없이 고정 좌표로 계산), 관측지 후보는 카카오맵 업종 분류가 '천문대'인 곳, 관측지 주변 주차장 · 편의점(카카오 카테고리 검색, 카드의 '주변 지도'에서 지도로 표시), 기온 · 바람 · 습도로 만든 준비물 안내, 오늘 밤은 기상청 초단기예보 반영. 홈에는 이번 달 천문현상 캘린더, 오늘 달의 위상, 출발지 기준 앞으로 3일 밤 비교, 주변 관측지 지도('📍 내 위치'를 누르면 브라우저 현재 위치 기준, 위치는 저장하지 않음). 성공 · 실패를 같은 모양으로 |
| 추천 점수 · 은하수 | 관측 시간 · 맑음 비율 · 습도 · 이동으로 5점 만점 점수와 등급(최고의 밤 · 좋음 · 보통 · 아쉬움), 관측 시간 중 은하수 중심이 보이는지 |
| 천문현상 질문 | "다음 유성우 언제 보면 좋아?"처럼 출발지 없이 물으면 이번 달 · 다음 달 천문현상과 그날 달 밝기로 답함 |
| 저장한 계획 관리 | 예보 범위 안의 계획은 예보를 다시 확인해 '볼 시간 줄어듦 · 보기 어려움'과 원인(달 · 박명 / 구름 · 비)을 표시, 캘린더 파일(.ics, 1시간 전 알림)로 내보내기 |
| 메인 Agent (F3005~F3011) | LangGraph `analyze → plan → execute → judge → (replan → execute)* → respond`. LLM은 분석 · Tool 선택 · 답변 문장에만, 조회 · 계산 · 판단 · 재계획은 코드 |
| 제약 판단 | 관측 가능 시간 = 천문박명 사이 어두운 시간 ∩ 달이 진 시간 ∩ 맑은 시간 ∩ 머무는 시간. 예보가 없으면 맑다고 치지 않고, 이동 시간은 직선거리로 추정했다고 밝힘 |
| 재계획 | 충족 0건이면 다음 날 → 반경 1.5배 → '구름많음' 허용, 상한 3회, 조회 결과 재사용 |
| 대화 맥락 | "하루 뒤로"는 날짜만 바꾸고 나머지 유지, "1번 저장해 줘"로 저장 |
| 이벤트 · 로깅 Agent (F3012~F3014) | 단계 · Tool 호출 · LLM 판단을 이벤트로, 로깅 Agent가 SQLite에 세션 단위 저장 (LLM 미사용). 조회 · 삭제만 |
| 관측 계획 (F3015 · F3016) | 같은 밤에 시간이 겹치면 저장하되 알림 (자정을 넘기는 관측 포함) |
| 화면 (F3018 · F3019) | 대화 · 관측 계획 · 실행 로그. 추천 카드에 밤 시간 막대(18시~06시)와 관측 가능 구간, 실행 단계 · Tool 이력 · 재계획 표시 |
| **심화** 이상 징후 (F3020) | 반복 호출 · 재계획 과다 · 계획 외 호출을 규칙으로 판정, 이상인 실행만 LLM 진단 |

## 실행

```bash
python -m venv .venv
source .venv/Scripts/activate      # PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env               # 키 입력
```

| 확인 | 명령 |
|---|---|
| 서버 (터미널 1) | `uvicorn app.main:app --reload` → http://localhost:8000/docs |
| 화면 (터미널 2) | `python -m http.server 5500` → http://localhost:5500 |
| Tool 8종 (정상 · 빈 입력 · 키 없음) | `python tools.py` |
| 단위 시험 (키 없이, 외부 API를 부르지 않음) | `python -m unittest discover -s tests -v` |
| 로깅 Agent 없이 | `LOGGING_AGENT=off uvicorn app.main:app` |
| 이상 징후 일부러 만들기 (검증용) | `AGENT_FAULT=repeat` 또는 `AGENT_FAULT=unplanned` |

## API 키

| 변수 | 발급 |
|---|---|
| `DATA_GO_KR_API_KEY` | 공공데이터포털(data.go.kr) → "한국천문연구원_출몰시각 정보" · "월령 정보" · "천문현상 정보", "기상청_단기예보 조회서비스" 활용 신청 → 마이페이지의 일반 인증키(**Decoding**). 승인 직후 1~2시간은 미등록 오류가 날 수 있음 |
| `KAKAO_REST_API_KEY` | developers.kakao.com → 앱 키의 REST API 키 (카카오맵 사용 설정 ON) |
| `GMS_API_KEY` | SSAFY GMS. LLM은 GMS를 거쳐 **`gpt-4.1-mini`** (OpenAI 호환) — 주소 `https://gms.ssafy.io/gmsapi/api.openai.com/v1` |

키는 `.env`에만 두고 코드 · Git에 올리지 않는다.

## 구조

```
agent/
├─ graph.py          메인 Agent (LangGraph)
├─ judge.py          관측 가능 시간 계산 · 점수 · 저장 계획 다시 확인 (코드)
├─ grounding.py      메시지에 없는 시각 · 시간 · 거리 비우기
├─ prompts.py        프롬프트, LLM 출력 형식
├─ llm.py · memory.py · config.py
├─ events.py         이벤트 버스
├─ logging_agent.py  로깅 서브 Agent
└─ monitor.py        이상 징후 규칙 판정 (F3020)
app/
├─ main.py · db.py · schemas.py
└─ api/              chat.py · plans.py · logs.py
tools.py             Tool 8종 (필수 3종 + 보조 5종)
index.html           화면
tests/               Tool · 판단 · Agent · 로깅 · 저장소 시험
scripts/             export_log_samples.py (실행 로그 샘플 만들기)
docs/                제출 문서
├─ 기획서.md · Agent 설계 문서.md · Tool 정의서.md · API 명세서.md · 검증 결과.md
├─ 실행 로그 샘플/   대표 시나리오 10건의 세션별 실행 로그 (JSON)
├─ 화면 캡처/        확인 항목별 실행 화면 (목록은 폴더의 README.md)
└─ 셀프체크리스트.xlsx · 상호체크리스트.xlsx
data/stars.db        SQLite (실행하면 생김, Git 제외)
```

## 외부 API 출처와 이용 조건

- 한국천문연구원 출몰시각 · 월령 · 천문현상 정보 (공공데이터포털): 이용허락범위 제한 없음
- 기상청 단기예보 조회서비스 (공공데이터포털): 공공누리 제1유형(출처 표시)
- 지도: Leaflet + OpenStreetMap 타일 (키 없음, 화면에 '© OpenStreetMap contributors' 출처 표시)
- Visible Planets API (`api.visibleplanets.dev`): 키 없음, 개인 운영이라 호출 한도 확인 못 함 → 초당 1회 · 결과 재사용
- 카카오 로컬 API: 카카오 개발자 운영정책
- 호출 예절: 공공데이터포털 초당 5회 이하 · 카카오 0.15초 간격, 같은 조회 결과 재사용. 공공데이터포털은 서비스별 하루 상한(`DATA_GO_KR_DAILY_LIMIT`, 기본 1000)을 두고 한도 초과(22)를 받으면 그날은 멈춤 — [기획서 2.1](docs/기획서.md)

## 실행 로그 샘플

`python scripts/export_log_samples.py` — 대표 시나리오 10개를 임시 DB로 실제 LLM · 외부 API에 돌려 `docs/실행 로그 샘플/`에 세션별 실행 로그와 F3020 판정을 JSON으로 남긴다. (`S1 S8`처럼 이름 앞부분을 주면 그것만)
