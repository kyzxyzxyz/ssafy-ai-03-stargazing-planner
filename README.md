# Concert Planner — Agent 기반 공연 관람 플래너

"이번 토요일 홍대에서 밴드 공연 보고 10시 전에 끝났으면 좋겠어. 7만 원 이하로" 같은 요청을 받아, 외부 API Tool로 공연 후보·러닝타임·가격·공연장을 모으고 시간·예산 제약에 맞는 관람 계획을 제안한다. 2회차 Crate Digger(음악) 도메인을 이어 간다.

## 진행 상황

| 일차 | 범위 | 상태 |
|---|---|---|
| 1일차 | FastAPI 골격(`app/`, `index.html`), 기획·기획 검증(외부 API·LLM 호출, 설계 시험), Tool 3종 F3001~F3004 | 완료 (호출 한도·약관 재확인 남음) |
| 2일차 | 메인 Agent F3005~F3011, 로깅 F3012~F3014, 계획·서버·화면 F3015~F3019, API 명세서 | 예정 |
| 3일차 | 필수 보완, 심화 F3020~F3023, 4장 검증, 최종 제출 | 예정 |

기획 내용은 [docs/기획서.md](docs/기획서.md).

## 실행

```bash
python -m venv .venv
source .venv/Scripts/activate      # PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env               # 키 입력
```

| 확인 | 명령 |
|---|---|
| Tool 3종 (정상 · 빈 입력 · 키 없음) | `python tools.py` |
| Tool 단위 시험 (키 없이) | `python -m unittest discover -s tests -v` |
| 서버 (터미널 1) | `uvicorn app.main:app --reload` → http://localhost:8000/docs |
| 화면 (터미널 2) | `python -m http.server 5500` → http://localhost:5500 |

### 화면에서 관람 계획 목록 보기

화면(5500)은 목록을 서버(8000)에서 받아 온다. 저장소가 아직 메모리라서 서버를 켤 때마다 계획이 0건에서 시작하므로, 처음에는 제목("관람 계획")만 보이는 것이 정상이다.

1. 터미널 1에서 서버를 켜고 그대로 둔다: `uvicorn app.main:app --reload`
2. 터미널 2에서 화면을 켠다: `python -m http.server 5500`
3. http://localhost:8000/docs → `POST /api/plans` → Try it out → 아래 본문 → Execute (201이면 저장됨)
   ```json
   {"perf_nm": "밴드A 단독 공연", "watch_date": "2026-11-21", "start_time": "18:00"}
   ```
4. http://localhost:5500 을 새로고침하면 `2026-11-21 18:00 밴드A 단독 공연`이 보인다.

| 증상 | 원인 |
|---|---|
| 제목만 보이고 목록이 비어 있음 | 서버가 꺼져 있거나, 아직 계획을 저장하지 않음 |
| F12 콘솔에 CORS 오류 | 화면을 5500이 아닌 다른 주소로 열었음 (`app/main.py`는 `http://localhost:5500`만 허용) |
| 서버를 껐다 켜니 계획이 사라짐 | 저장소가 메모리라서 정상. SQLite로 바꾸면 남는다 |

## 구조

```
app/
├─ main.py        FastAPI 앱, CORS, 라우터 연결
├─ schemas.py     요청·응답 형식 (PlanIn, PlanOut)
├─ store.py       저장소 (지금은 메모리, 이후 SQLite)
└─ api/plans.py   관람 계획 CRUD  /api/plans
index.html        관람 계획 목록 화면 (fetch)
tools.py          외부 API Tool 3종 (F3001~F3004)
tests/            Tool 단위 시험
docs/기획서.md    기획 (2.1~2.7)
```

## API 키 발급

- KOPIS: kopis.or.kr → 공연예술통계 → OpenAPI → 회원가입·로그인 후 서비스키 신청 → `.env`의 `KOPIS_API_KEY`
- 카카오: developers.kakao.com → 애플리케이션 추가 → 앱 키의 REST API 키 → `KAKAO_REST_API_KEY` (카카오맵 사용 설정 ON)
- GMS: SSAFY GMS(gms.ssafy.io)에서 발급 → `GMS_API_KEY`. OpenAI 호환 주소 `https://gms.ssafy.io/gmsapi/api.openai.com/v1`

키는 `.env`에만 두고 코드·Git에 올리지 않는다.

## 외부 API 출처와 이용 조건

- KOPIS 공연예술통합전산망 오픈API: 공연목록, 공연상세 (비상업적 이용, 출처 표시)
- 카카오 로컬 API: 키워드로 장소 검색, 카테고리로 장소 검색 (카카오 개발자 운영정책)
