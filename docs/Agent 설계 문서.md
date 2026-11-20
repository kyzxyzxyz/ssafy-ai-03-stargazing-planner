# Agent 설계 문서 — Stargazing Planner

요청에서 조건을 뽑고, 외부 API Tool로 확인한 값만으로 "하늘이 어둡고 달이 지고 맑은 시간"을 계산해 별 관측 계획을 제안한다. 메인 Agent는 실행 과정을 이벤트로 외치고, 로깅 서브 Agent가 그것을 받아 기록·판정한다.

## 1. 전체 구조

```mermaid
flowchart LR
  U[화면 index.html] -->|POST /api/chat| API[FastAPI]
  API --> MA[메인 Agent<br>LangGraph]
  MA -->|Tool 호출| T[tools.py<br>카카오 · 천문연 · 기상청]
  MA -->|publish| BUS((이벤트 버스))
  BUS -->|subscribe| LA[로깅 서브 Agent]
  LA --> DB[(SQLite<br>run_logs · run_checks)]
  LA -. 이상 판정에만 .-> LLM2[LLM 진단]
  MA -->|1번 저장해 줘| PL[(SQLite plans)]
  MA -. 직전 판정 참조 .-> DB
```

| 모듈 | 역할 |
|---|---|
| `agent/graph.py` | 메인 Agent 그래프와 노드 |
| `agent/judge.py` | 제약 판단 계산 (코드) |
| `agent/prompts.py` | 프롬프트, LLM 출력 형식 `Analysis`, `Plan` |
| `agent/llm.py` | LLM 연결: SSAFY GMS(OpenAI 호환)를 거쳐 `gpt-4.1-mini`, LangChain `ChatOpenAI`(temperature 0). 구조화 출력은 `with_structured_output(Pydantic 모델)`. 실패하면 예외 → 기본 계획 · 템플릿 답변 |
| `agent/memory.py` | 대화 맥락 |
| `agent/events.py` | 이벤트 버스 |
| `agent/logging_agent.py`, `agent/monitor.py` | 로깅 서브 Agent, 이상 징후 판정 |
| `tools.py` | Tool 8종 — 필수 3종(관측지 · 어두운 시간 · 예보) + 보조 5종 (Tool 정의서 참고) |

## 2. 메인 Agent 실행 흐름 (F3005 ~ F3011)

LangGraph 그래프 (`StarAgent().graph.get_graph().draw_mermaid()` 출력):

```mermaid
graph TD;
  __start__ --> analyze;
  analyze -.-> plan;
  analyze -.-> respond;
  plan -.-> execute;
  plan -.-> respond;
  execute --> judge;
  judge -.-> replan;
  judge -.-> respond;
  replan --> execute;
  respond --> __end__;
```

### 단계별 입출력

| 단계 | 하는 일 | 입력 상태 | 출력 상태 | LLM |
|---|---|---|---|---|
| **analyze** (F3005) | 의도 분류와 조건 추출. 후속 요청이면 바뀐 조건만 덮어씀(날짜만 바꾸면 끝 날짜도 따라감). 출발지 · 날짜가 없으면 Tool 전에 되묻기. "2시간 안"은 이동 추정식을 거꾸로 써서 직선 반경으로 바꿈. **모델이 뽑은 시각 · 시간 · 거리가 메시지에 숫자로 없으면 코드가 비운다** (`agent/grounding.py`, 예: '밤새 있어도 돼'에서 지어낸 18:00 출발). 같은 '2시간'을 이동 · 관측 시간 둘 다로 쓰지 않도록 뒤따르는 말로 가른다. 비운 값은 `decision(conditions_dropped)`로 남긴다. LLM 사용 한도 초과(429)면 그렇다고 안내 | `message`, 메모리(직전 조건·추천) | `intent`, `intent_reason`, `conditions`, `choice`, (`status=need_info`) | O (`Analysis` 구조화 출력) |
| **plan** (F3006) | Tool 설명만 보고 필요한 Tool과 순서 선택. 판단에 꼭 필요한 Tool이 빠졌으면 코드가 보충하고 그 사실을 기록. 완화 단계 목록 준비 | `intent`, `conditions` | `plan[{tool, reason}]`, `search`, `relax_options` | O (`Plan` 구조화 출력) |
| **execute** (F3007) | 관측지 조회 → 관측지 좌표 × 밤마다 출몰시각 · 단기예보. 앞 Tool의 `lat/lon`을 다음 입력으로 사용. 실패는 사유를 남기고 계속 | `plan`, `search`, 캐시 | `origin`, `sites`, `darks`, `skies`, `site_results`, `tool_calls` | X |
| **judge** (F3008) | 계산식으로 충족·제외 판정. 충족한 추천에 그날 천문현상을 붙이고, 계획에 `get_visible_planets`가 있으면 상위 5건의 관측 시작 시각으로 보이는 행성을, `get_bright_stars`가 있으면 밝은 별 · 대표 별자리를, `get_site_amenities`가 있으면 주변 주차장 · 편의점을 조회해 붙인다. 관측 시간대의 기온 · 바람 · 습도로 준비물 안내(`prep`)를 만든다 (모두 판단에는 안 씀) | 위 결과, `conditions` | `fits`, `excluded` (사실 조회는 `facts`) | X |
| **replan** (F3009) | 완화 단계 하나 적용 | `relax_options`, `replans` | `search`, `replans+1`, `relaxed` | X |
| **respond** (F3011) | 상태별 답변. 추천·사실 조회는 JSON(코드 계산 결과)만 근거로 문장 생성. 메모리 갱신 | 전부 | `answer`, `status`, `saved` | O (문장만. 실패하면 템플릿) |

의도별 경로: `chat`·`save`·되묻기 → analyze → respond (Tool 없음). `fact` → 출발지 좌표로 출몰시각(필요하면 예보) → judge(facts) → respond. `event`("다음 유성우 언제 보면 좋아?") → analyze → **lookup**(이번 달 · 다음 달 `get_month_events`, 출발지 불필요, `decision(plan)`도 남겨 F3020 대조 가능) → respond. `plan` → 전체 경로.

추천 정렬: 점수(0~5) → 관측 시간 → 거리. 점수 = 관측 시간(4시간이면 만점) 40 · 그 시간 '맑음' 비율 25 · 습도(60% 이하 만점, 100% 0점) 15 · 이동(0분 만점, 2시간 0점) 20, 합을 20으로 나눔. 4.5 이상 '최고의 밤', 3.5 '좋음', 2.5 '보통', 그 아래 '아쉬움'. 항목별 점수는 `score_parts`로 함께 돌려준다 (`agent/judge.py`의 `score_fit`).

### 제약 판단 계산식 (코드, `agent/judge.py`)

- **어두운 시간** = 그날 저녁 천문박명 끝(`astro_dusk`) ~ 다음 날 새벽 천문박명 시작(`astro_dawn_next`)
- **달 없는 시간** = 어두운 시간 중 달이 지평선 아래인 구간. 그날 · 다음 날의 월출 · 월몰 사건을 시간순으로 따라가며 상태를 바꾼다. 창 이전에 사건이 없으면 창 뒤 첫 사건으로 거꾸로 추론(첫 사건이 월몰이면 그때까지 떠 있었음)
- **맑은 시간** = 단기예보 `SKY='1'`(완화 시 `'3'`까지) · `PTY='0'` · `POP ≤ 30`인 시간(1시간 단위, 이어지면 합침)
- **머무는 시간** = (출발 가능 시각 + 이동 추정) ~ 관측을 마쳐야 하는 시각(정오 전 시각은 다음 날 새벽)
- **이동 추정** = 직선거리 × 1.3 ÷ 시속 60km → 분
- **관측 가능 시간** = 네 구간의 교집합. 충족 = 합계 ≥ 원하는 시간(기본 60분) 그리고 이동 추정 ≤ 허용 시간
- 추천: 가장 긴 연속 구간을 관측 시작~끝으로, "늦어도 (시작 − 이동 추정) 출발"을 역산해 제시
- 확인할 수 없는 값은 지어내지 않는다
  - 천문박명 없음 → `NO_TIME`, 그 밤은 판단하지 않음
  - 예보 범위(약 3일) 밖 · 예보 없는 시간 → 맑다고 치지 않음 ("예보가 없어 판단하지 않음")
  - 이동 시간 → 길찾기 API 없이 추정, 응답과 화면에 추정이라고 표시

### 계획 수립과 재계획 조건

| 구분 | 조건 |
|---|---|
| Tool 보충 (코드) | 계산식에 필요한 `search_sites` · `get_dark_window`(계획이면 `get_sky_forecast`까지)가 빠졌으면 보충하고 `decision(plan).adjusted_by_code`로 남긴다 |
| 재계획 함 | `intent=plan`이고 충족 0건이며 남은 완화 단계가 있을 때 |
| 완화 순서 | ① 관측 날짜를 다음 날까지(예보 범위 안일 때만) ② 반경 1.5배 ③ '구름많음' 허용. 사용자가 말한 마침 시각 · 관측 시간은 완화하지 않는다 |
| 재계획 안 함 | `INVALID_KEY`(키 오류 · 미등록), `QUOTA_EXCEEDED`(공공데이터포털 하루 한도) → `tool_error`로 바로 안내. 출발지를 못 찾거나 외부 서비스가 응답하지 않아도 안내 |
| 상한 | 재계획 3회 (`MAX_REPLAN`). 도달하면 멈추고 관측 시간 · 거리 · 날짜 조정을 되묻는다 |
| 재사용 | 한 실행 안에서 같은 관측지 조회 · 같은 (관측지, 밤)의 출몰 · 예보는 다시 부르지 않는다. Tool은 출몰 · 월령 24시간(0.25° 격자 공유), 예보 3시간(같은 발표), 천문현상 24시간(월 단위), 행성 24시간(0.5° · 10분 단위), 관측지 1시간 재사용 |
| 호출 상한 | 가까운 관측지 6곳 × 최대 4밤, 행성 조회는 추천 5건. 공공데이터포털 0.22초 · 카카오 0.15초 · Visible Planets 1초 간격, 공공데이터포털 서비스별 하루 상한 |

## 3. 대화 맥락 (F3010)

| 보관 (세션별, `agent/memory.py`) | 보관하지 않음 |
|---|---|
| 직전 조건 (`conditions`) | Tool 원본 응답 |
| 직전 추천 요약 최대 5건 (`site_id, name, address, date, start_time, end_time, latest_depart`) — "1번 저장해 줘"용 | 제외 목록, 출몰 · 예보 원본 |
| 직전 요청·답변 앞부분 | |

갱신 방식: 분석 LLM이 `is_followup`을 판단하면 `merge_conditions`가 이번에 말한 값만 덮어쓴다 ("하루 뒤로" → 날짜만 바뀌고 출발지 · 마침 시각 유지). 추천은 `status=ok`인 계획 요청에서만 갱신한다.

저장(`save`)은 되돌리기 어려운 동작이라, LLM이 save로 분류해도 메시지에 저장을 뜻하는 말(저장·확정·n번으로 등)이 없으면 코드가 조건 변경으로 바로잡고 `decision(intent_corrected)` 이벤트를 남긴다 ("하루 뒤로" 같은 조건 변경이 저장으로 잘못 분류되는 것을 막음).

## 4. 메인 Agent와 로깅 서브 Agent (F3012 ~ F3014, F3020)

```mermaid
sequenceDiagram
  participant M as 메인 Agent
  participant B as 이벤트 버스
  participant L as 로깅 Agent
  participant D as SQLite
  M->>B: run_start / step_start / tool_call / tool_result / decision / replan / step_end / run_end
  B->>L: (구독자에게 전달 — 메인은 구독자를 모른다)
  L->>D: run_logs 에 즉시 추가 (LLM 없음)
  Note over L: run_end 를 받으면 그 실행의 이벤트로 규칙 판정
  L->>D: run_checks (verdict, rules, warnings)
  L-->>D: 이상(anomaly)일 때만 별도 스레드에서 LLM 진단 → diagnosis
  M->>D: 다음 요청 시작 때 같은 세션의 직전 판정을 읽음 (decision: previous_check)
```

- 분리 기준: 로깅 Agent를 빼도 메인 Agent는 그대로 동작해야 한다. `EventBus.publish`는 구독자 예외를 삼키고, 서버는 `LOGGING_AGENT=off`로 로깅 Agent 없이 켤 수 있다 (검증 결과 4.3).
- 이벤트 공통 필드: `session_id, run_id, seq(실행 안 순번), ts, type, payload`. 종류별 payload는 API 명세서 참고.
- LLM 판단 기록: 분석 단계는 `decision(what=intent, value, reason)`과 `step_end(analyze)`에 의도·이유·조건을, 계획 단계는 `decision(what=plan, value, reason, adjusted_by_code)`에 고른 Tool과 이유를 남긴다.

### 이상 징후 판단 (F3020, 심화)

| 규칙 | 판정 (코드) | 근거 이벤트가 없을 때 |
|---|---|---|
| `repeated_call` | 같은 `(tool, args)`의 `tool_call`이 2번 이상 | `run_start`·`run_end`가 없으면 판정 불가 |
| `excessive_replan` | `replan` 이벤트 수 ≥ 상한(3). `run_end.replans`와 수가 다르면 판정 불가 | `run_end`가 없으면 판정 불가 |
| `unplanned_tool` | `tool_call`의 Tool이 마지막 `decision(plan).value`에 없음 | 호출은 있는데 계획 이벤트가 없으면 판정 불가 |

- 종합: 경고가 하나라도 있으면 `anomaly`, 없지만 판정 불가 규칙이 있으면 `unknown`, 모두 통과면 `normal`.
- 진단: `anomaly`일 때만 LLM이 이벤트 요약을 읽고 원인(어느 단계·Tool 쪽 문제인지, 무엇을 고칠지)을 세 문장 이내로 쓴다. `diagnosis`는 판정(`rules`, `warnings`)과 다른 칸에 저장하고, 진단이 실패해도 판정과 로그는 남는다 (`diagnosis_status=failed`).
- 메인 Agent의 참조: 다음 요청 시작 때 `db.latest_check(session_id)`를 읽어 `previous_check`로 응답에 싣고 이벤트로 남긴다. 직전 실행에 반복 호출 경고가 있었으면 상세 결과 캐시를 비우고 새로 시작한다.
- 검증용 결함 주입: `AGENT_FAULT=repeat`(같은 관측지 조회를 한 번 더), `AGENT_FAULT=unplanned`(사실 조회에서 계획에 없는 예보 조회). 평소에는 꺼져 있다.

## 5. LLM을 호출하는 조건과 호출하지 않는 조건

| 주체 | 호출함 | 호출 안 함 |
|---|---|---|
| 메인 Agent | 요청 분석(1회), 작업 계획(1회, `chat`·`save`·되묻기면 생략), 답변 문장(1회, 되묻기·키 없음·Tool 오류·저장은 고정 문장) | Tool 인자 채우기, 계산·판단·재계획·저장 |
| 로깅 Agent | `anomaly` 판정 실행의 원인 진단 | 이벤트 수집·저장, 규칙 판정, 정상·판정 불가 실행 |

요청당 LLM 호출: 계획 요청 3회, 인사 2회, 저장·되묻기 1회 (검증 결과의 `llm_calls`).
