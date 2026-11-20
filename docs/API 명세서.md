# Stargazing Planner API 명세서

- 서버: FastAPI, `uvicorn app.main:app --reload` → `http://localhost:8000`
- 자동 문서: `http://localhost:8000/docs` (요청·응답 형식은 `app/schemas.py`의 Pydantic 모델)
- CORS: `http://localhost:5500`, `http://127.0.0.1:5500` 만 허용 (화면 `index.html`)
- 공통 오류: 형식이 틀리면 `422` (`detail[].loc`, `msg`로 어느 칸이 왜 틀렸는지), 없는 대상은 `404` (`{"detail": "..."}`)
- 화면과 응답에 API 키와 외부 API 오류 원문을 싣지 않는다 (NF3002)

| 구분 | 메서드·경로 | 설명 | 성공 |
|---|---|---|---|
| 대화 | `POST /api/chat` | 메인 Agent 실행 | 200 |
| 관측 계획 | `POST /api/plans` | 저장 (겹침 알림) | 201 |
| | `GET /api/plans` | 목록 | 200 |
| | `GET /api/plans/{plan_id}` | 상세 | 200 / 404 |
| | `PUT /api/plans/{plan_id}` | 수정 (겹침 알림) | 200 / 404 |
| | `DELETE /api/plans/{plan_id}` | 삭제 | 204 / 404 |
| 실행 로그 | `GET /api/logs` | 세션 목록 | 200 |
| | `GET /api/logs/{session_id}` | 세션 상세 (발생 순서) | 200 / 404 |
| | `GET /api/logs/{session_id}/checks` | 실행별 이상 징후 판정·진단 (F3020) | 200 |
| | `DELETE /api/logs/{session_id}` | 세션 삭제 (판정 포함) | 204 / 404 |
| 상태 | `GET /api/health` | 키 설정 여부·로깅 Agent 상태 | 200 |

실행 로그에는 수정(`PUT`·`PATCH`) 경로가 없다. 보내면 `405`.

---

## POST /api/chat — 대화 요청 (F3005 ~ F3011)

요청 `ChatIn`

| 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `session_id` | string (1 ~ 64) | O | 대화 세션. 같은 값이면 직전 조건·추천을 기억한다 (F3010) |
| `message` | string (1 ~ 500) | O | 사용자 메시지 |

```json
{"session_id": "s-ab12cd34", "message": "내일 밤 강남역에서 출발, 2시간 안에 갈 수 있는 곳에서 새벽 1시까지 별 보고 싶어"}
```

응답 `ChatOut` (200)

| 필드 | 타입 | 설명 |
|---|---|---|
| `run_id` | string | 이번 실행 ID (실행 로그의 `run_id`) |
| `intent` | string | `plan` 계획 수립 · `fact` 사실 조회 · `event` 천문현상 질문(`facts`에 현상 목록) · `save` 관측 계획 확정 · `chat` 그 밖의 대화 |
| `intent_reason` | string | LLM이 그렇게 분류한 이유 |
| `status` | string | 아래 표 |
| `answer` | string | 최종 답변 (Tool 결과와 코드 계산만 근거로 작성) |
| `conditions` | object | 추출한 조건 `date_from, date_to, origin, max_km, max_travel_min, depart_after, end_by, min_minutes` (말하지 않은 값은 없음) |
| `origin` | object \| null | 출발지 `{query, name, address, lat, lon}` |
| `plan` | `[{tool, reason}]` | 작업 계획 (실행 순서) |
| `steps` | `[{step, status, round, info}]` | 실행 단계 순서. `step`: analyze · plan · execute · judge · replan · respond, `round`: 재계획 회차 |
| `tool_calls` | `[{tool, args, ok, code, elapsed_ms, round}]` | Tool 호출 이력 |
| `replans` | int | 재계획 횟수 (상한 3) |
| `relaxed` | string[] | 재계획에서 넓힌 조건 |
| `recommendations` | `[{site_id, name, address, url, date, start_time, end_time, observe_min, windows[], latest_depart, distance_km, travel_min_est, astro_dusk, astro_dawn, sunset, moon_free_min, clear_min, sky_summary, moon_age, moon_note, events[], planets[], stars[], constellations[], weather{temp_min, temp_max, wind_max, humidity_max}, prep[], amenities{parking, store}, ultra, score, grade, score_parts, milky_way}]` | 조건을 충족한 관측 계획 (관측 시간이 긴 순, 최대 5). `weather` · `prep`: 관측 시간대의 기온 · 바람 · 습도와 준비물 안내, `amenities`: 주변 주차장 · 편의점, `ultra`: 초단기예보 반영 여부. `events`: 그날 밤 천문현상 `{date, time, event}`, `planets`: 관측 시작 시각에 보이는 행성 · 달 `{name, constellation, altitude, direction, magnitude, naked_eye, low}`, `stars`: 관측 시작 시각에 높이 뜬 밝은 별 · 성단 · 은하 `{name, constellation, kind, altitude, direction, magnitude}`, `constellations`: 대표 별자리 (계획에 해당 Tool이 있을 때만) |
| `excluded` | `[{site_id, name, date, reason, ...}]` | 제외한 관측지 · 밤과 사유 (최대 10) |
| `facts` | object[] | 사실 조회 결과 (`intent=fact`) |
| `notices` | string[] | 추정·확인 불가·도보 시간 계산 방식 등 안내 |
| `saved` | `PlanSaved \| null` | `intent=save`일 때 저장된 관측 계획과 겹침 |
| `previous_check` | `{run_id, verdict, warnings, rules[]} \| null` | 같은 세션 직전 실행의 이상 징후 판정 (로깅 Agent 결과 참조) |
| `llm_calls`, `elapsed_ms` | int | 요청당 LLM 호출 수, 처리 시간 |

`status`

| 값 | 뜻 | 화면 안내 |
|---|---|---|
| `ok` | 정상 | — |
| `need_info` | 날짜 등 필수 조건이 없어 Tool 호출 전에 되물음 | 되묻는 문장 |
| `no_key` | `GMS_API_KEY` 없음 | 키 설정 안내 |
| `tool_error` | 외부 API 키 오류, 공공데이터포털 하루 한도 초과(`QUOTA_EXCEEDED`) 또는 일시 장애 (재계획하지 않음) | 키 확인 / 내일 · 잠시 후 다시 |
| `no_fit` | 더 넓힐 조건이 없어 멈춤 | 조건 조정 요청 |
| `replan_limit` | 재계획 3회 후에도 충족 0건 | 조건 조정 요청 |
| `error` | 그 밖의 오류 | 잠시 후 다시 |

---

## 관측 계획 (F3015 · F3016)

추가 필드: `PlanIn`에 `lat`, `lon`(선택). 대화에서 추천을 저장하면 관측지 좌표가 함께 저장된다. 예전 DB는 서버를 켤 때 열을 덧붙인다.

| 메서드 · 경로 | 설명 |
|---|---|
| `GET /api/plans/recheck` | 예보 범위(오늘 ~ 3일 뒤) 안이고 시작 시각이 있는 계획마다 예보를 다시 조회해 `{plan_id, status(good · worse · bad · unknown), saved_min, now_min, windows, note}`. 좌표가 없으면(직접 추가) 이름 · 주소로 위치를 찾고 그렇다고 밝힘. note 는 원인을 나눠 적는다 (달 · 박명 / 구름 · 비) |
| `GET /api/plans/export.ics?plan_id=` | 캘린더 파일(text/calendar). plan_id 를 빼면 전체. 시각은 Asia/Seoul, 자정을 넘기면 다음 날로, 시작 1시간 전 알림 |

## GET /api/sites — 주변 관측지 (홈 지도)

`?lat=37.49&lon=127.49&km=100` 또는 `?origin=서울시청` → `{"ok": true, "data": {"center": {lat, lon, name}, "max_km": 100, "sites": [{site_id, name, address, lat, lon, distance_km, url}]}}` (가까운 순 최대 12곳). 화면은 '📍 내 위치'를 눌렀을 때만 브라우저에 위치를 묻고, 위치를 저장하지 않는다.

## GET /api/outlook — 앞으로 3일 밤

`?origin=서울시청` 또는 `?lat=..&lon=..`(현재 위치) → `{"ok": true, "data": {"origin": {...}, "best": "2026-11-20", "nights": [{"date", "ok", "observe_min", "windows", "astro_dusk", "astro_dawn", "moon_free_min", "moon", "sky_summary"}]}}` — 출발지 자리의 어둡고 · 달이 지고 · 맑은 시간 (머무는 시간 조건 없음). 홈 화면이 쓴다.

`PlanIn` (저장·수정 요청)

| 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `title` | string | O | 관측지 이름 |
| `plan_date` | date `YYYY-MM-DD` | O | 관측하는 밤의 날짜 (새벽까지 이어져도 시작한 밤) |
| `start_time` | `HH:MM` | | 관측 시작. 모르면 비워 둔다 |
| `end_time` | `HH:MM` | | 관측 끝. 자정을 넘기면 새벽 시각 (예: `02:00`). 밤 기준으로 시작보다 늦어야 함, 아니면 422 |
| `place_id` | string | | 카카오 장소 ID |
| `place` | string | | 주소 |
| `note` | string ≤ 200 | | 메모 (예: 늦어도 19:10 출발) |

`PlanOut` = `PlanIn` + `plan_id: int`, `created_at: string(KST ISO)`

`PlanSaved` (POST 201, PUT 200)

```json
{
  "plan": {"plan_id": 2, "title": "○○천문대", "plan_date": "2026-11-21", "start_time": "19:10",
           "end_time": "01:00", "place_id": "12345", "place": "경기 ○○군 ...", "note": "늦어도 17:58 출발 (이동 추정)",
           "created_at": "2026-11-19T17:20:00+09:00"},
  "overlaps": [{"plan_id": 1, "title": "...", "plan_date": "2026-11-21", "start_time": "23:00", "end_time": "02:00", "...": "..."}]
}
```

겹침 규칙: 같은 `plan_date`(밤)에서 `[start_time, end_time)` 구간이 겹치면 `overlaps`에 담는다. 정오 전 시각은 그 밤의 다음 날 새벽으로 보고 비교한다 (21:00~02:00과 01:00~03:00은 겹침). 저장은 막지 않는다. 시작 시각이 없으면 겹침을 판단하지 않고, 종료 시각이 없으면 시작 시각 한 점으로 본다. 한 계획이 끝나는 시각에 다른 계획이 시작하면 겹치지 않는다.

---

## 실행 로그 (F3013 · F3014)

`GET /api/logs` → `[LogSession]`

| 필드 | 설명 |
|---|---|
| `session_id` | 세션 |
| `events` | 이벤트 수 |
| `runs` | 실행(요청) 수 |
| `first_ts`, `last_ts` | 처음·마지막 이벤트 시각 |

`GET /api/logs/{session_id}` → `[LogEvent]` (저장 순서 = 발생 순서)

| 필드 | 설명 |
|---|---|
| `run_id`, `seq` | 실행 ID, 실행 안 순번 |
| `ts` | 발생 시각 (KST, ms) |
| `type` | `run_start` · `step_start` · `step_end` · `tool_call` · `tool_result` · `decision` · `replan` · `run_end` |
| `payload` | 아래 표 |

| type | payload |
|---|---|
| `run_start` | `message` |
| `step_start` / `step_end` | `step`, `round`, (`end`) `status` 와 단계별 정보. analyze 종료에는 `intent`, `reason`, `conditions` |
| `tool_call` | `tool`, `args`, `round` |
| `tool_result` | `tool`, `ok`, `code`, `elapsed_ms`, `round` |
| `decision` | `what` (`intent` · `intent_corrected` · `plan` · `save_plan` · `previous_check`), `value`, `reason` — LLM 판단과 이유, 코드가 보정한 내용, 직전 판정 참조 |
| `replan` | `count`, `relaxed`, `reason`, `reused_details` |
| `run_end` | `status`, `replans`, `llm_calls`, `elapsed_ms` |

`GET /api/logs/{session_id}/checks` → `[LogCheck]` (F3020)

| 필드 | 설명 |
|---|---|
| `run_id`, `session_id` | 판정한 실행 |
| `verdict` | `normal` 이상 없음 · `anomaly` 이상 · `unknown` 근거 이벤트가 없어 판정 불가 |
| `rules` | `{repeated_call, excessive_replan, unplanned_tool}` 각각 `{status: ok·warn·unknown, detail, evidence: [seq]}` |
| `warnings` | 경고 수 |
| `diagnosis_status` | `null`(진단 안 함) · `pending` · `done` · `failed` |
| `diagnosis` | 이상 판정에만 붙는 LLM 원인 진단 (판정과 따로) |

---

## GET /api/events — 이번 달 볼거리

`?month=YYYY-MM` (생략하면 이번 달)

```json
{"ok": true, "data": {"month": "2026-11", "events": [
  {"date": "2026-11-24", "time": "20:18", "event": "달과 플레이아데스 성단의 근접(0.9°)",
   "moon": {"age": 14.6, "name": "보름달", "illumination": 1.0, "waxing": true}}]}}
```

천문연 천문현상(한 달 치)과 그날 월령으로 계산한 달의 위상. 홈 화면은 오늘 이후 현상만 보이고 달 밝기 50% 이상이면 "달 밝음"으로 표시한다.

---

## GET /api/moon — 오늘 달의 위상

```json
{"date": "2026-11-20", "ok": true, "age": 11.2, "name": "차오르는 달", "illumination": 0.86, "waxing": true}
```

천문연 월령(`LunPhInfoService`)을 하루 한 번 조회해 재사용하고, 위상 이름 · 밝은 부분 비율(`(1 − cos(2π·월령/29.53)) / 2`) · 차오르는지는 코드로 계산한다. 화면의 오늘 밤 카드가 이 값으로 달 모양을 그린다. 조회에 실패하면 `ok: false`와 `error`.

---

## GET /api/health

```json
{"keys": {"DATA_GO_KR_API_KEY": true, "KAKAO_REST_API_KEY": true, "GMS_API_KEY": true},
 "logging_agent": true, "model": "gpt-4.1-mini", "fault_injection": null,
 "data_go_kr_usage": {"date": "2026-11-19", "limit": 1000, "calls": {"RiseSetInfoService": 10, "VilageFcstInfoService_2.0": 6}}}
```

키 값은 돌려주지 않고 설정 여부만 알린다. `data_go_kr_usage`는 오늘 공공데이터포털 서비스별 호출 수와 상한. 화면은 이 값으로 키 누락 안내를 띄운다 (F3019).
