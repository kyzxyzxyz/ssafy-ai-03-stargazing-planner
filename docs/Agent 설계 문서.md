# Agent 설계 문서 — Concert Planner

요청에서 조건을 뽑고, 외부 API Tool로 확인한 값만으로 시간·예산 제약을 계산해 공연 관람 계획을 제안한다. 메인 Agent는 실행 과정을 이벤트로 외치고, 로깅 서브 Agent가 그것을 받아 기록·판정한다.

## 1. 전체 구조

```mermaid
flowchart LR
  U[화면 index.html] -->|POST /api/chat| API[FastAPI]
  API --> MA[메인 Agent<br>LangGraph]
  MA -->|Tool 호출| T[tools.py<br>KOPIS · 카카오]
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
| `agent/memory.py` | 대화 맥락 |
| `agent/events.py` | 이벤트 버스 |
| `agent/logging_agent.py`, `agent/monitor.py` | 로깅 서브 Agent, 이상 징후 판정 |
| `tools.py` | 외부 API Tool 3종 (Tool 정의서 참고) |

## 2. 메인 Agent 실행 흐름 (F3005 ~ F3011)

LangGraph 그래프 (`ConcertAgent().graph.get_graph().draw_mermaid()` 출력):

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
| **analyze** (F3005) | 의도 분류와 조건 추출. 후속 요청이면 바뀐 조건만 덮어씀. 날짜가 없으면 Tool 전에 되묻기 | `message`, 메모리(직전 조건·추천) | `intent`, `intent_reason`, `conditions`, `choice`, (`status=need_info`) | O (`Analysis` 구조화 출력) |
| **plan** (F3006) | Tool 설명만 보고 필요한 Tool과 순서 선택. 판단에 꼭 필요한 Tool이 빠졌으면 코드가 보충하고 그 사실을 기록. 완화 단계 목록 준비 | `intent`, `conditions` | `plan[{tool, reason}]`, `search`, `relax_options` | O (`Plan` 구조화 출력) |
| **execute** (F3007) | 목록 → 상세 → 공연장 순으로 호출. 앞 Tool의 `perf_id`·`venue_name`을 다음 입력으로 사용. 실패는 사유를 남기고 계속 | `plan`, `search`, 캐시 | `candidates`, `details`, `venues`, `searches`, `tool_calls` | X |
| **judge** (F3008) | 계산식으로 충족·제외 판정 | 위 결과, `conditions` | `fits`, `excluded` (사실 조회는 `facts`) | X |
| **replan** (F3009) | 완화 단계 하나 적용 | `relax_options`, `replans` | `search`, `replans+1`, `relaxed` | X |
| **respond** (F3011) | 상태별 답변. 추천·사실 조회는 JSON(코드 계산 결과)만 근거로 문장 생성. 메모리 갱신 | 전부 | `answer`, `status`, `saved` | O (문장만. 실패하면 템플릿) |

의도별 경로: `chat`·`save`·되묻기 → analyze → respond (Tool 없음). `fact` → 목록(공연명) 또는 상세(공연 ID) → judge(facts) → respond. `plan` → 전체 경로.

### 제약 판단 계산식 (코드, `agent/judge.py`)

- 시작 시각 = 관람 요일의 `schedule[요일]` 중 `start_after` 이후 첫 회차
- 종료 시각 = 시작 시각 + `runtime_min`
- 시간 충족: 종료 시각 + 가까운 역까지 도보 시간(`walk_min`, 분속 67m) ≤ 끝나야 하는 시각
- 예산 충족: `min_price` ≤ 예산
- 확인할 수 없는 값은 지어내지 않는다
  - 러닝타임 없음 → `NO_RUNTIME`, 판단하지 않고 제외
  - 요일별 시작 시각 없음 → 추천하지 않고 "늦어도 (기한 − 러닝타임 − 도보) 시작"을 역산해 제외 사유에 제시
  - 가격 없음 → 예산 판단을 하지 않고 안내를 붙임
  - 도보 시간 없음 → 0으로 계산하고 "반영하지 않음" 표시
  - 잔여석·매진 여부 → KOPIS가 주지 않고 예매처는 공개 API가 없어 판단에 넣지 않는다. 추천·사실 조회 응답에 "예매처에서 확인" 안내를 붙이고, 화면 카드에도 표시

### 계획 수립과 재계획 조건

| 구분 | 조건 |
|---|---|
| Tool 보충 (코드) | 공연 ID가 없으면 `search_performances`, 판단에 러닝타임·가격이 필요하면 `get_performance_detail`, 끝나야 하는 시각이 있으면 `search_venue` (도보 시간이 계산식에 들어감). 보충한 Tool은 `decision(plan).adjusted_by_code`로 남긴다 |
| 재계획 함 | `intent=plan`이고 충족 0건이며 남은 완화 단계가 있을 때 |
| 완화 순서 | ① 세부 지역 → 시도 전체 (예: 홍대 → 서울) ② 날짜 앞뒤 하루 ③ 장르 → 전체 장르 (사용자가 장르를 말하지 않았을 때만). 사용자가 말한 끝나는 시각·예산은 완화하지 않는다 |
| 재계획 안 함 | `INVALID_KEY`·`UPSTREAM_ERROR` (다시 해도 같거나 일시 장애) → `tool_error`로 바로 안내 |
| 상한 | 재계획 3회 (`MAX_REPLAN`). 도달하면 멈추고 예산·시각 조정을 되묻는다 (`replan_limit`) |
| 재사용 | 같은 실행 안에서 목록(같은 인자)·상세·공연장 결과를 다시 부르지 않는다. 상세는 Tool이 10분간 재사용 |
| 호출 상한 | 단계마다 새 상세 조회 20건, 공연장 10건. 요청 날짜에 공연하는 후보를 먼저 본다 |

## 3. 대화 맥락 (F3010)

| 보관 (세션별, `agent/memory.py`) | 보관하지 않음 |
|---|---|
| 직전 조건 (`conditions`) | Tool 원본 응답 |
| 직전 추천 요약 최대 5건 (`perf_id, name, date, start_time, end_time, min_price, venue_name`) — "1번 저장해 줘"용 | 제외 목록, 상세 정보 전체 |
| 직전 요청·답변 앞부분 | |

갱신 방식: 분석 LLM이 `is_followup`을 판단하면 `merge_conditions`가 이번에 말한 값만 덮어쓴다 ("예산만 3만 원으로" → 날짜·지역·시각 유지). 추천은 `status=ok`인 계획 요청에서만 갱신한다.

저장(`save`)은 되돌리기 어려운 동작이라, LLM이 save로 분류해도 메시지에 저장을 뜻하는 말(저장·확정·n번으로 등)이 없으면 코드가 조건 변경으로 바로잡고 `decision(intent_corrected)` 이벤트를 남긴다 (2일차 검증에서 "예산만 바꿔 줘"가 저장으로 분류된 사례를 막음).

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
- 검증용 결함 주입: `AGENT_FAULT=repeat`(같은 목록 조회를 한 번 더), `AGENT_FAULT=unplanned`(계획에 없는 공연장 검색). 평소에는 꺼져 있다.

## 5. LLM을 호출하는 조건과 호출하지 않는 조건

| 주체 | 호출함 | 호출 안 함 |
|---|---|---|
| 메인 Agent | 요청 분석(1회), 작업 계획(1회, `chat`·`save`·되묻기면 생략), 답변 문장(1회, 되묻기·키 없음·Tool 오류·저장은 고정 문장) | Tool 인자 채우기, 계산·판단·재계획·저장 |
| 로깅 Agent | `anomaly` 판정 실행의 원인 진단 | 이벤트 수집·저장, 규칙 판정, 정상·판정 불가 실행 |

요청당 LLM 호출: 계획 요청 3회, 인사 2회, 저장·되묻기 1회 (검증 결과의 `llm_calls`).
