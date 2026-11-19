# Concert Planner — Agent 기반 공연 관람 플래너

"이번 토요일 홍대에서 밴드 공연 보고 10시 전에 끝났으면 좋겠어. 7만 원 이하로" 같은 요청을 받아, 외부 API Tool로 공연 후보·러닝타임·가격·공연장을 모으고 시간·예산 제약에 맞는 관람 계획을 제안한다. 2회차 Crate Digger(음악) 도메인을 이어 간다.

## 진행 상황

| 일차 | 범위 | 상태 |
|---|---|---|
| 1일차 | FastAPI 골격, 기획·기획 검증(외부 API·LLM 호출, 설계 시험), Tool 3종 F3001 ~ F3004 | 완료 (호출 한도·약관 재확인 남음) |
| 2일차 | 메인 Agent F3005 ~ F3011, 로깅 F3012 ~ F3014, 계획·서버·화면 F3015 ~ F3019, API 명세서 | 완료 |
| 3일차 | 심화 F3020 이상 징후 판단, 4장 검증(대표 시나리오 11건), 제출 문서 | 완료 (화면 캡처·셀프 체크리스트 남음) |

## 제출 문서

| 산출물 | 파일 |
|---|---|
| 요구사항 정의서 (도메인 근거, 요구사항 표, 기획 검증) | [docs/기획서.md](docs/기획서.md) |
| Agent 설계 문서 | [docs/Agent 설계 문서.md](docs/Agent%20설계%20문서.md) |
| Tool 정의서 | [docs/Tool 정의서.md](docs/Tool%20정의서.md) |
| API 명세서 | [docs/API 명세서.md](docs/API%20명세서.md) |
| 검증 결과 (4장, 대표 시나리오) | [docs/검증 결과.md](docs/검증%20결과.md) |
| 실행 로그 샘플 (대표 요청 전체, 재계획, 상한, Tool 실패, 이상 징후) | [docs/실행 로그 샘플/](docs/실행%20로그%20샘플/) |

## 기능

| 기능 | 내용 |
|---|---|
| Tool (F3001 ~ F3004) | KOPIS 공연목록·공연상세, 카카오 로컬 공연장 위치·가까운 역. 성공·실패를 같은 모양(`ok`/`data`/`error`)으로 반환 |
| 메인 Agent (F3005 ~ F3011) | LangGraph `analyze → plan → execute → judge → (replan → execute)* → respond`. LLM은 요청 분석·Tool 선택·답변 문장에만, 조회·계산·판단·재계획은 코드가 한다 |
| 제약 판단 | 시작 시각 + 러닝타임 + 역까지 도보 시간 ≤ 끝나야 하는 시각, 최저가 ≤ 예산. 시작 시각을 모르면 지어내지 않고 "늦어도 몇 시 시작"을 역산. 잔여석·매진 여부는 공개 API가 없어 판단하지 않고 예매처 확인을 안내 |
| 재계획 | 충족 0건이면 지역 → 날짜 ±1일 → 장르 전체 순으로 넓힘. 상한 3회, 단계별 상세 조회 20건, 이미 조회한 상세는 재사용 |
| 대화 맥락 | 세션별로 직전 조건·추천을 기억. "예산만 3만 원으로"는 바뀐 조건만 갱신, "1번 저장해 줘"는 직전 추천을 저장 |
| 이벤트·로깅 Agent (F3012 ~ F3014) | 메인 Agent가 단계·Tool 호출·LLM 판단을 이벤트로 발행, 로깅 Agent가 구독해 SQLite에 세션 단위로 저장 (LLM 미사용). 로그는 조회·삭제만 |
| 관람 계획 (F3015·F3016) | SQLite 저장. 같은 날 시간이 겹치면 저장하되 겹치는 계획을 알림 |
| 화면 (F3018·F3019) | 2회차 Crate Digger의 디자인 언어(어두운 유리 질감, 앰버 강조색, 1위 공연 포스터를 흐리게 깐 배경)에 공연 입장 티켓 모티프. 대화 · 관람 계획 · 실행 로그. 추천은 포스터 카드(시간·가격·공연장·가까운 역·예매처·[저장]), 조건 칩, 실행 단계 진행 표시와 Tool 이력, 재계획 지점, 처리 중 상태, 키 누락 안내 |
| **심화** 이상 징후 (F3020) | 로깅 Agent가 실행이 끝날 때마다 반복 호출 · 재계획 과다 · 계획에 없던 호출을 규칙으로 판정(근거가 없으면 "판정 불가"). 이상인 실행에만 LLM이 원인을 진단해 따로 저장. 메인 Agent는 다음 요청에서 직전 판정을 참조 |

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
| Tool 3종 (정상 · 빈 입력 · 키 없음) | `python tools.py` |
| 단위 시험 (키 없이, 54건) | `python -m unittest discover -s tests -v` |
| 로깅 Agent 없이 서버 실행 | `LOGGING_AGENT=off uvicorn app.main:app` (대화는 되고 실행 로그만 쌓이지 않는다) |
| 이상 징후 일부러 만들기 (검증용) | `AGENT_FAULT=repeat` 또는 `AGENT_FAULT=unplanned` 로 서버 실행 → 실행 로그 탭에서 판정·진단 확인 |

화면은 서버(8000)가 켜져 있어야 데이터를 받아 온다. 서버가 꺼져 있거나 키가 없으면 화면 위쪽에 안내가 뜬다.

### 화면에서 해 볼 것

1. **대화** 탭: `이번 토요일 홍대에서 밴드 공연, 밤 10시 전에 끝나고 7만 원 이하` → 오른쪽에 실행 단계와 Tool 호출 이력
2. `예산만 3만 원으로 바꿔 줘` → 날짜·지역·시각은 그대로, 예산만 바뀐다
3. `1번 저장해 줘` → **관람 계획** 탭에 저장. 같은 날 시간이 겹치면 알림
4. **관람 계획** 탭에서 날짜·시각을 고쳐 [수정], [삭제] → 목록에 바로 반영
5. **실행 로그** 탭: 세션을 누르면 실행별 이상 징후 판정(이상 없음 · 이상 · 판정 불가)과 진단, 이벤트가 발생 순서대로. [삭제]로 세션 로그 삭제

처음 하는 요청은 공연 상세를 여러 건 조회해 10 ~ 20초 걸린다. 같은 공연은 10분 동안 결과를 다시 쓴다.

## 구조

```
agent/
├─ graph.py          메인 Agent (LangGraph) — 분석 · 계획 · 실행 · 판단 · 재계획 · 응답
├─ judge.py          제약 판단 계산 (코드)
├─ prompts.py        프롬프트, LLM 출력 형식 (Analysis, Plan)
├─ llm.py            GMS(OpenAI 호환) 연결
├─ memory.py         대화 맥락
├─ events.py         이벤트 버스 (발행자는 구독자를 모른다)
├─ logging_agent.py  로깅 서브 Agent (구독 → 저장, 실행 종료 시 판정)
├─ monitor.py        이상 징후 규칙 판정 (F3020)
└─ config.py         재계획 상한 · 조회 상한 · 모델
app/
├─ main.py           FastAPI 앱, CORS, 라우터, 로깅 Agent 연결
├─ db.py             SQLite (plans, run_logs, run_checks)
├─ schemas.py        요청·응답 형식
└─ api/              chat.py · plans.py · logs.py
tools.py             외부 API Tool 3종 (F3001~F3004)
index.html           화면
tests/               Tool · Agent · 로깅 · 저장소 시험
docs/                기획서, Agent 설계, Tool 정의서, API 명세서, 검증 결과, 실행 로그 샘플
data/concert.db      SQLite (실행하면 생김, Git 제외)
```

## API 키 발급

- KOPIS: kopis.or.kr → 공연예술통계 → OpenAPI → 회원가입·로그인 후 서비스키 신청 → `.env`의 `KOPIS_API_KEY`
- 카카오: developers.kakao.com → 애플리케이션 추가 → 앱 키의 REST API 키 → `KAKAO_REST_API_KEY` (카카오맵 사용 설정 ON)
- GMS: SSAFY GMS(gms.ssafy.io)에서 발급 → `GMS_API_KEY`. OpenAI 호환 주소 `https://gms.ssafy.io/gmsapi/api.openai.com/v1`

키는 `.env`에만 두고 코드·Git에 올리지 않는다.

## 외부 API 출처와 이용 조건

- KOPIS 공연예술통합전산망 오픈API: 공연목록, 공연상세
  - **출처 : (재)예술경영지원센터 공연예술통합전산망, [www.kopis.or.kr](https://www.kopis.or.kr)** (KOPIS 이용 조건에 따라 화면에도 표시)
  - 이용제한: 1초당 10회 조회 시 서비스 중지, 출처 미기재 시 중단 가능, 인증키 1인 1개(PC에서만). 자세한 내용과 대응은 [기획서 2.1](docs/기획서.md)
  - 이 서비스는 KOPIS를 동시 2개 · 0.35초 간격(초당 3회 미만)으로 부르고, 목록·상세 결과를 10분간 재사용하며, 차단을 확인하면 2분간 부르지 않는다
- 카카오 로컬 API: 키워드로 장소 검색, 카테고리로 장소 검색 (카카오 개발자 운영정책)
