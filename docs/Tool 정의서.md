# Tool 정의서 — Concert Planner

구현: `tools.py`. 필수 Tool 3종은 모두 **외부 API 툴**이다. 실행: `python tools.py` (Tool마다 정상 · 빈 입력 · 키 없음 결과 출력).

## 1. 공통 약속

- 응답 모양: 성공 `{"ok": true, "data": {...}}`, 실패 `{"ok": false, "error": {"code": "...", "message": "..."}}`
- 예외를 밖으로 던지지 않는다. 인자가 규격과 다르면 `Tool.run`이 `BAD_ARGUMENT`로, 그 밖의 예외는 `UPSTREAM_ERROR`로 바꾼다.
- 응답 원본을 통째로 넘기지 않고 판단에 쓸 값만 뽑는다. 빈 값은 `""`나 `0`으로 채우지 않고 `null`로 두거나 실패 코드로 구분한다.
- 오류 메시지에 키가 든 요청 주소를 싣지 않는다 (NF3002).
- Agent에는 `catalog()`로 **이름 · 설명 · 입력 규격(JSON Schema)** 만 넘긴다. 설명에는 기능이 아니라 "언제 부르는지"를 적는다.

### 실패 코드

| 코드 | 언제 | Agent의 처리 |
|---|---|---|
| `BAD_ARGUMENT` | 빈 값 · 형식 틀림 · 모르는 인자 | 그 호출만 실패로 기록 |
| `INVALID_KEY` | 키 없음 · 틀림 · 카카오맵 미사용 설정 | 재계획하지 않고 키 확인 안내 (공연장 검색만 실패하면 도보 시간 없이 계속) |
| `NOT_FOUND` | 없는 공연 ID (KOPIS `returncode=04`) | 사실 조회에서 "찾지 못함" |
| `NO_DATA` | 목록 조회 결과 없음 | 재계획 대상 |
| `NO_RESULT` | 공연장 검색 결과 없음 | 도보 시간 없이 계속 |
| `NO_RUNTIME` | 공연은 있으나 러닝타임 없음 | 판단하지 않고 제외 사유에 표시 |
| `UPSTREAM_ERROR` | 시간 초과 · 서버 오류 · KOPIS `Request Blocked` | 2회 재시도(오류 0.5초·1초, 순간 차단 1.5초·3초 쉬고). 그래도 실패하면 목록은 재계획하지 않고 "잠시 후 다시", 상세 한 건이면 그 공연만 제외 |

## 2. search_performances — 후보 조회 (F3002)

| 항목 | 내용 |
|---|---|
| 설명(모델이 읽음) | 사용자가 볼 공연을 아직 정하지 않았을 때, 관람 기간·장르·지역에 맞는 후보 공연 목록(공연 ID·공연명·기간·공연장)을 얻으려고 부른다. 기간을 모르면 비워 두면 오늘부터 1주로 조회한다. |
| 출처 | KOPIS 공연예술통합전산망 오픈API 공연목록 `GET /openApi/restful/pblprfr` (XML) |
| 입력 | `start_date?` YYYY-MM-DD (기본 오늘) · `end_date?` (기본 시작+6일, 최대 31일) · `genre?` 대중음악·뮤지컬·연극·클래식·국악·무용·대중무용·서커스/마술·복합 (기본 대중음악) · `region?` (홍대·대학로·잠실 등 동네 → 구 코드, 시도 이름 → 시도 코드) · `keyword?` 공연명 · `rows?` 1 ~ 50 (기본 20) |
| 출력 | `requested{...}`, `queried{start_date, end_date, genre, region}`, `estimated: bool`, `notes[]`, `performances[{perf_id, name, period_from, period_to, venue_name, area, genre, state, poster}]` |
| 기준이 다를 때 | 31일 초과 기간을 잘라 조회, 세부 지역을 코드로 못 바꿔 시도 전체 또는 지역 없이 조회 → `estimated=true`와 `notes`로 밝힘 |
| 거르는 것 | `공연완료` 상태 |
| 실패 | BAD_ARGUMENT, INVALID_KEY, NO_DATA, UPSTREAM_ERROR |

## 3. get_performance_detail — 상세정보 조회 (F3003)

| 항목 | 내용 |
|---|---|
| 설명 | 시간 제약(몇 시 전에 끝나야 함)이나 예산을 따지려고 공연의 러닝타임·가격·요일별 시작 시각이 필요하거나, 출연진·관람 연령·예매처를 알려 줘야 할 때 부른다. search_performances 가 준 perf_id 를 넣는다. |
| 출처 | KOPIS 공연상세 `GET /openApi/restful/pblprfr/{perf_id}` |
| 입력 | `perf_id` (`PF`+숫자) |
| 출력 | `runtime_min`, `min_price`, `max_price`, `price_raw`, `schedule{요일: [HH:MM]}`, `schedule_raw`, `period_from/to`, `venue_name`, `cast`, `age`, `genre`, `state`, `poster`(포스터 이미지 주소, 화면용), `booking_links[{name, url}]` |
| 파싱 | 러닝타임 "1시간 40분"·"90분"·"2시간 (인터미션 15분 포함)" → 분 / 가격 "R석 99,000원, S석 77,000원"·"전석무료" → 최저·최고 / 시각 "화요일 ~ 금요일(20:00), 토요일(15:00,19:00), HOL(15:00)" → 요일별 목록. 못 읽으면 `null` + 원문 |
| 확인 못 한 값 | 러닝타임이 비면 `NO_RUNTIME` (값을 채우지 않음). 잔여석·매진 여부는 응답에 없다 (Agent가 "예매처에서 확인" 안내) |
| 재사용 | 성공·NOT_FOUND·NO_RUNTIME 결과를 10분간 메모리에 두고 다시 쓴다 |
| 실패 | BAD_ARGUMENT, INVALID_KEY, NOT_FOUND, NO_RUNTIME, UPSTREAM_ERROR |

## 4. search_venue — 보조 정보 검색 (F3004)

| 항목 | 내용 |
|---|---|
| 설명 | 추천할 공연의 공연장 주소·지도 링크와 가장 가까운 지하철역(거리·도보 시간)을 함께 알려 줘야 할 때 부른다. 공연 정보나 막차 시각은 알 수 없다. |
| 출처 | 카카오 로컬 키워드 검색 `GET /v2/local/search/keyword.json`, 카테고리 검색(SW8 지하철역, 반경 2km, 거리순) |
| 입력 | `venue_name` (목록·상세의 공연장 이름. `(롤링홀)`·`[홍대]` 같은 괄호 꼬리는 떼고 검색) |
| 출력 | `query`, `venue{name, address, phone, url}`, `name_matches: bool`, `nearest_station{name, distance_m, walk_min} \| null`, `note` |
| 지어내지 않는 것 | 막차 시각 (`note`로 안내). 검색 1순위 이름이 요청과 다르면 `name_matches=false` (예: 아스트라홀 → 아스트라 라이브스튜디오) |
| 결과 없음 | `NO_RESULT` / 역이 반경 안에 없거나 역 조회 실패 → `nearest_station=null` (공연장 결과는 유지) |
| 실패 | BAD_ARGUMENT, INVALID_KEY(카카오맵 사용 설정 꺼짐 포함), NO_RESULT, UPSTREAM_ERROR |

## 5. Tool 사이 값 전달

```
search_performances.performances[].perf_id    → get_performance_detail.perf_id
search_performances.performances[].venue_name → search_venue.venue_name
get_performance_detail (runtime, schedule, price) + search_venue.nearest_station.walk_min → 제약 판단 (코드)
```

관람 계획 저장처럼 사용자가 이미 정한 값을 다루는 일은 Tool로 두지 않고 서버(`app/db.py`)가 직접 한다.

## 6. 외부 API 호출 예절

- **KOPIS 이용제한: 1초당 10회 조회 시 서비스 중지, 출처 미기재 시 중단 가능, 인증키 1인 1개.** 호출 간격 계산을 잠가 두 요청이 같은 순간에 나가지 않게 했고, 8개 스레드가 몰아 불러도 어느 1초 구간이든 최대 3회다 (가짜 응답 실측, `RateLimitTests`). 잠그기 전에는 최대 6회였다.

- KOPIS는 짧은 시간에 몰아 부르면 `400 Request Blocked`로 거절한다. 2일차에는 한동안 완전히 막혔고, 3일차 화면 확인 중에는 한 요청의 상세 20건 중 7건이 순간적으로 거절됐다. Tool이 동시 2개 · 호출 간격 0.35초로 부르고, 거절되면 1.5초·3초 쉬고 다시 부른다 (수정 후 같은 요청에서 거절 0건).
- 3일차 화면 확인 중 다시 완전히 막혔다. 막힌 것을 확인하면 **2분 동안 KOPIS를 부르지 않고** 바로 `UPSTREAM_ERROR`("잠시 막았습니다")를 돌려준다. 막힌 상태에서 계속 부르면 차단이 길어지기 때문이다.
- 같은 조건의 목록, 같은 공연의 상세는 10분 동안 결과를 다시 써서 호출 수를 줄인다.
- 실측: 상세 8개를 동시에 부르면 절반이 실패, 4개까지는 정상.

## 7. 등록 및 확장 방법

1. `tools.py`에 함수를 만든다. 입력을 먼저 검사해 `fail("BAD_ARGUMENT", ...)`, 키가 없으면 `INVALID_KEY`, 외부 호출 예외는 `UPSTREAM_ERROR`로 바꾸고, 판단에 쓸 값만 `ok({...})`로 돌려준다.
2. `TOOLS` 목록에 `Tool(name, description, parameters, func, kind, source, fail_codes)`로 등록한다. `kind`는 외부 API면 `external`, 이 서버 기능(검색·일정)을 감싸면 `local`.
3. 설명에는 "언제 부르는지"를 쓴다. 메인 Agent의 계획 단계는 `catalog()`만 보고 Tool을 고르므로 코드 수정 없이 후보가 된다.
4. Tool 출력이 판단에 쓰이면 `agent/graph.py`의 `execute`(호출 순서·입력 연결)와 `agent/judge.py`(계산)에 반영한다.
5. `tests/test_tools.py`에 가짜 응답으로 정상·실패 시험을 추가한다.
