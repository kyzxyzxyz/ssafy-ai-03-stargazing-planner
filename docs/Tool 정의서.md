# Tool 정의서 — Stargazing Planner

구현: `tools.py`. 필수 Tool 3종은 모두 **외부 API 툴**이다. 로컬 서버 API 툴(서버 기능을 감싼 Tool)은 심화 F3022(RAG) · F3023(캘린더)를 고르지 않아 두지 않았다. 등록부의 `kind` 값(`external` / `local`)으로 두 종류를 구분하며, 지금 등록된 8종은 모두 `external`이다. 실행: `python tools.py` (Tool마다 정상 · 빈 입력 · 키 없음).

## 1. 공통 약속

- 응답 모양: 성공 `{"ok": true, "data": {...}}`, 실패 `{"ok": false, "error": {"code", "message"}}`
- 예외를 밖으로 던지지 않는다 (`Tool.run`이 인자 오류는 `BAD_ARGUMENT`, 그 밖은 `UPSTREAM_ERROR`로).
- 판단에 쓸 값만 뽑고, 빈 값은 `null`이나 실패 코드로 구분한다.
- 오류 메시지에 키가 든 주소를 싣지 않는다.
- Agent에는 `catalog()`로 이름 · 설명 · 입력 스키마만 넘긴다. 설명에는 "언제 부르는지"를 적는다.

### 실패 코드

| 코드 | 언제 | Agent의 처리 |
|---|---|---|
| `BAD_ARGUMENT` | 빈 값 · 형식 틀림 · 범위 밖 좌표 · 모르는 인자 | 그 호출만 실패로 기록 |
| `INVALID_KEY` | 키 없음 · 틀림 · 미등록(공공데이터포털 30번대) · 카카오맵 꺼짐 | 재계획하지 않고 키 확인 안내 |
| `NOT_FOUND` | 출발지 위치를 못 찾음 | 출발지를 다시 묻는다 |
| `NO_RESULT` | 반경 안에 관측지 없음 | 재계획(반경 넓히기) |
| `NO_DATA` | 그 날짜 자료 없음, 예보 범위(약 3일) 밖 | 그 밤은 판단하지 않음 |
| `NO_TIME` | 천문박명 시각이 비어 있음 | 그 밤은 판단하지 않음 |
| `UPSTREAM_ERROR` | 시간 초과 · 서버 오류 · 포털 일시 장애(01 · 04 · 05) | Tool 안에서 1초 · 2초 쉬고 최대 2번 더 부름. 그래도 실패하면 그 조회만 제외하고 진행 |
| `QUOTA_EXCEEDED` | 공공데이터포털 하루 호출 상한(`DATA_GO_KR_DAILY_LIMIT`)에 닿음 · 포털 한도 초과(22) | 재계획하지 않고 내일 다시 시도하라고 안내 (그날은 그 서비스를 더 부르지 않음) |

## 2. search_sites — 후보 조회 (F3002)

| 항목 | 내용 |
|---|---|
| 설명 | 별을 보러 갈 곳이 정해지지 않았을 때, 출발지에서 갈 만한 거리 안의 천문대 · 별 관측지 후보(이름 · 주소 · 좌표 · 직선거리)를 얻으려고 부른다. |
| 출처 | 카카오 로컬 키워드 검색 "천문대" (출발지 좌표 기준 거리순, 쪽당 15건 최대 3쪽, 반경 밖이 나오면 다음 쪽은 부르지 않음) |
| 관측지 판단 | **카카오맵의 업종 분류가 `천문대`인 곳만** (`category_name`의 마지막 단계). 키워드 검색은 분류도 함께 찾아 이름에 천문대가 없는 곳(예: 아이우주교실)도 나오고, 이름만 같은 곳('천문대유통' 마트, '천문대식당')은 분류가 달라 빠진다. 이름 · 업종 목록을 코드에 두지 않는다. 카카오가 다르게 분류한 곳(예: 제주별빛누리공원 = 과학관)은 나오지 않는다 |
| 입력 | `origin`(필수), `max_km`(1~400, 기본 100), `rows`(1~15, 기본 8) |
| 출력 | `origin{query,name,address,lat,lon}`, `max_km`, `notes[]`, `sites[{site_id,name,address,lat,lon,distance_km,category,url}]`(가까운 순), `note`(직선거리 안내) |
| 기준이 다를 때 | 반경을 안 말하면 기본 100km로 조회했다고, 출발지를 다른 이름의 장소로 찾았으면 그 이름으로 계산했다고 `notes`에 밝힌다 |
| 재사용 | 같은 (출발지, 반경, 개수)는 1시간 |

## 3. get_dark_window — 상세정보 (F3003)

| 항목 | 내용 |
|---|---|
| 설명 | 그 장소 · 날짜에 하늘이 완전히 어두운 시간(저녁 천문박명 끝 ~ 새벽 천문박명 시작)과 달이 뜨고 지는 시각을 알아야 할 때 부른다. |
| 출처 | 한국천문연구원 출몰시각 정보 `getLCRiseSetInfo` (위경도 기준, 그날과 다음 날 두 번) + 월령 정보 `getLunPhInfo` (그날 월령) |
| 입력 | `lat`, `lon`(대한민국 범위), `night`(YYYY-MM-DD) |
| 출력 | `date, basis, sunset, astro_dusk, astro_dawn_next, moon{rise, set, rise_next, set_next, age}` (시각은 `HH:MM` 또는 `null`, `basis`는 천문연이 계산한 기준 지점, `age`는 월령) |
| 확인 못 한 값 | 천문박명이 비면 `NO_TIME`. 월출 · 월몰이 없는 날은 `null` 그대로 (판단에서 달 상태를 앞뒤 사건으로 추론) |
| 재사용 | 위경도를 0.25° 격자로 묶어 24시간 (약 25km 안 관측지는 시각 차이 1분 안팎이라 같은 결과를 씀). 월령은 날짜별 24시간 |
| 응답 필드 | `RISESET_FIELDS`에 모아 둠 (`sunset · aste · astm · moonrise · moonset`). 실제 응답으로 확인함 (2026-11-19, 시각 뒤 공백 제거) |

## 4. get_sky_forecast — 보조 정보 (F3004)

| 항목 | 내용 |
|---|---|
| 설명 | 그날 밤 그 장소에 구름이 끼는지, 비가 오는지 시간대별로 알아야 할 때 부른다. 예보는 약 3일 뒤까지만 있다. |
| 출처 | 기상청 단기예보 `getVilageFcst` |
| 입력 | `lat`, `lon`, `night` |
| 처리 | 위경도 → 기상청 격자(공개 Lambert 변환식, 서울시청 60·127 확인), 지금 조회 가능한 최신 발표(02·05·…·23시 + 10분) |
| 출력 | `date, grid{nx,ny}, base, ultra_hours, hours[{time, sky('1'맑음·'3'구름많음·'4'흐림), sky_label, pty, pop, temp(°C), wind(m/s), humidity(%), source('단기'·'초단기')}]` (그날 18시 ~ 다음 날 05시), `notes` |
| 초단기예보 | 관측하는 밤이 6시간 안에 들어오면 같은 서비스의 `getUltraSrtFcst`(매시 30분 발표, 1시간 단위 6시간 앞)로 그 시간의 하늘 · 강수 · 기온 · 바람 · 습도를 덮어쓴다. 강수확률이 없으면 단기예보 값을 둔다. 초단기예보를 못 가져와도 실패로 돌리지 않고 단기예보로 판단한다고 `notes`에 밝힘 |
| 준비물 안내 | 기온 · 바람 · 습도는 판단(충족 여부)에 쓰지 않고, 관측 시간대의 최저 기온 ≤ 0°C(핫팩) · ≤ 5°C(겉옷), 바람 ≥ 7m/s(망원경 흔들림), 습도 ≥ 85%(김서림 · 이슬)이면 `prep`으로 안내 (`agent/judge.py`의 `prep_info`) |
| 확인 못 한 값 | 예보 범위 밖이면 `NO_DATA` (맑다고 치지 않음). 일부 시간이 비면 그 시간은 판단하지 않는다고 `notes`에 밝힘 |
| 재사용 | 같은 격자 · 같은 발표는 3시간 (발표 시각이 키에 들어 있어 새 발표가 나오면 새로 부른다). 초단기예보는 30분 |

## 4.1 get_astro_events — 보조 정보 (볼거리)

| 항목 | 내용 |
|---|---|
| 설명 | 그날 밤에 유성우 극대 · 행성과 달의 근접 · 월식 같은 볼거리가 있는지 함께 알려 줄 때 부른다. 판단에는 쓰지 않는다. |
| 출처 | 한국천문연구원 천문현상 정보 `getAstroEventInfo` |
| 입력 | `night` |
| 출력 | `night, events[{date, time, event}]` — 그날 12시 이후 ~ 다음 날 06시 전 사건 |
| 확인 못 한 값 | 그날 사건이 없으면 빈 목록 (지어내지 않음). `locdate`가 `YYYYMM`인 항목은 그달 별자리 소개라 뺀다 |
| 재사용 | 한 달 치를 한 번에 받아 24시간 |

## 4.2 get_visible_planets — 보조 정보 (보이는 행성)

| 항목 | 내용 |
|---|---|
| 설명 | 관측을 시작하는 시각에 하늘에 떠 있는 행성 · 달(별자리 · 방향 · 고도 · 밝기)을 함께 알려 줄 때 부른다. 판단에는 쓰지 않는다. |
| 출처 | Visible Planets API `api.visibleplanets.dev/v3` (키 없음, 개인 운영. 공식 문서 · 호출 한도는 확인하지 못함) |
| 입력 | `lat`, `lon`, `night`, `at`(HH:MM, 12시 전이면 다음 날 새벽, 기본 22:00) |
| 처리 | 한국 시각 → UTC로 바꿔 조회. 시각은 10분 단위로 내리고 위경도는 0.5° 격자로 묶는다 (고도 차이 2° 안팎) |
| 출력 | `night, at, objects[{name, constellation, altitude, direction, magnitude, naked_eye, low}], notes` — 이름 · 별자리는 한국어 |
| 거르는 것 | 해, 지평선 아래, 고도 5° 미만(사실상 안 보임), 9등급보다 어두운 천체(명왕성). 고도 10° 미만은 `low`로 표시 |
| 실패 | `BAD_ARGUMENT`, `UPSTREAM_ERROR` (응답이 없거나 형식이 다를 때) |
| 재사용 | 같은 격자 · 같은 10분은 24시간 |
| Agent | 관측 시작 시각이 정해져야 물을 수 있어 judge 뒤에, 계획에 들어 있을 때만 추천 상위 5건에 대해 부른다 |

## 4.3 get_bright_stars — 보조 정보 (밝은 별 · 대표 별자리)

| 항목 | 내용 |
|---|---|
| 설명 | 관측을 시작하는 시각에 높이 떠 있는 밝은 별 · 성단 · 은하와 대표 별자리를 함께 알려 줄 때 부른다. 판단에는 쓰지 않는다. |
| 출처 | **외부 API 없음, 코드 계산.** 밝은 별 18개 + 플레이아데스 성단 · 안드로메다은하의 고정 좌표(J2000 적경 · 적위)와 항성시 계산 (`alt_az`). 별 정보를 주는 무료 API를 찾지 못해 계산으로 구함 |
| 검증 | 같은 시각 · 장소에서 Visible Planets API가 준 행성의 적경 · 적위를 넣으면 고도 · 방위가 0.01° 안에서 일치 (`test_alt_az_matches_visible_planets_api`). 북극성 고도 ≈ 위도 |
| 입력 | `lat`, `lon`, `night`, `at`(HH:MM, 12시 전이면 다음 날 새벽, 기본 22:00) |
| 출력 | `night, at, stars[{name, constellation, kind(별·성단·은하), altitude, direction, magnitude}], constellations[], notes` |
| 거르는 것 | 별은 고도 15° 미만, 성단 · 은하는 30° 미만을 뺀다. 별은 밝은 순 7개, 성단 · 은하는 따로 |
| 은하수 | 출력에 `milky_way{visible, best_time, altitude, direction, note}` — 관측 시작(`at`)부터 새벽 6시까지 30분 간격으로 은하수 중심(궁수자리 방향)의 고도를 계산해 가장 높을 때. 고도 10° 이상이면 보인다고 안내 (한국은 4~9월이 제철, 남중 고도 약 23°) |
| 실패 | `BAD_ARGUMENT`만 (외부 호출이 없음) |

## 4.4 get_site_amenities — 보조 정보 (주변 주차장 · 편의점)

| 항목 | 내용 |
|---|---|
| 설명 | 추천한 관측지 가까이에 주차장 · 편의점이 있는지 함께 알려 줄 때 부른다. 판단에는 쓰지 않는다. |
| 출처 | 카카오 로컬 카테고리 검색 `category.json` (주차장 `PK6`, 편의점 `CS2`), 반경 3km · 거리순 1건씩 |
| 입력 | `lat`, `lon` |
| 출력 | `parking{name, distance_m, url, kind, lat, lon} \| null`, `store{...} \| null`, `radius_m`, `notes` |
| 확인 못 한 값 | 반경 안에 없으면 `null`과 `notes` (지어내지 않음) |
| 재사용 | 같은 좌표(소수 셋째 자리)는 24시간 |
| Agent | 계획에 들어 있을 때만 judge 뒤에 추천 상위 5건에 대해 부른다 |

## 4.5 get_month_events — 이번 달 볼거리 (대화의 천문현상 질문 · 홈 캘린더)

Tool `get_month_events(month: YYYY-MM)`. 대화에서 `event` 의도일 때 Agent가 이번 달 · 다음 달을 부른다. 출발지가 필요 없다.

`tools.month_events(year, month)` — 천문현상 한 달 치(캐시 공유)에 그날 월령으로 계산한 달의 위상을 붙인다. 서버 `GET /api/events?month=YYYY-MM`, 홈 화면 캘린더가 쓴다. 날짜별 월령은 한 번만 부르고 24시간 재사용.

## 5. Tool 사이 값 전달

```
search_sites.sites[].lat/lon ─┬─▶ get_dark_window(lat, lon, night)
                              └─▶ get_sky_forecast(lat, lon, night)
요청 분석의 날짜 · 기간 ───────────▶ night (밤마다), get_astro_events(night)
판단 결과의 관측 시작 시각 ─────────▶ get_visible_planets(lat, lon, night, at), get_bright_stars(lat, lon, night, at)
세 결과 + 요청의 제약 ─────────────▶ 관측 가능 시간 계산 (agent/judge.py)
```

## 6. 외부 API 호출 예절

외부 API를 몰아 불러 차단되지 않도록 처음부터 넣었다.
- 공공데이터포털 0.22초(초당 5회 이하, 타이머 오차 여유), 카카오 0.15초, Visible Planets 1초 간격. 간격 계산을 잠가 여러 스레드가 동시에 불러도 지킨다 (`RateLimitTests`: 8스레드 동시 호출에도 1초 구간 최대 5회).
- 공공데이터포털은 서비스별 하루 호출 수를 `data/api_usage.json`에 남긴다 (서버를 다시 켜도 이어 셈, 날짜가 바뀌면 0). 상한(`DATA_GO_KR_DAILY_LIMIT`, 기본 1000)에 닿거나 포털이 한도 초과(코드 22)를 주면 그날은 그 서비스를 더 부르지 않고 `QUOTA_EXCEEDED`로 실패한다 (Agent는 재계획하지 않음).
- 같은 조회 결과 재사용(위 표). Agent도 한 실행 안에서 같은 관측지 · 밤 조회를 다시 부르지 않는다.
- 한 번에 판단하는 관측지는 6곳, 밤은 최대 4일 → 한 요청의 외부 호출 상한이 정해진다.
- 공공데이터포털 키 오류(20 · 30 · 31 · 32) · 한도 초과(22)는 다시 부르지 않는다. 포털 일시 장애(01 어플리케이션 에러 · 04 HTTP 에러 · 05 시간 초과, XML 이든 HTTP 500 + JSON 이든) · 연결 오류는 1초 · 2초 쉬고 최대 2번 더 부른다.
- 실제로 잰 호출 수: 재계획 3회까지 간 요청 1건이 공공데이터포털 20회(출몰 10 · 예보 6 · 월령 3 · 천문현상 1). 같은 지역을 다시 물으면 0회.

## 7. 등록 및 확장 방법

1. `tools.py`에 함수를 만든다. 입력 검사 → `BAD_ARGUMENT`, 키 없음 → `INVALID_KEY`, 외부 호출은 `_kakao_get` · `_datagokr_get`(간격 · 오류 변환 포함)을 쓰고, 판단에 쓸 값만 `ok({...})`.
2. `TOOLS`에 `Tool(name, description, parameters, func, kind, source, fail_codes)`로 등록. 설명에는 "언제 부르는지".
3. 판단에 쓰이면 `agent/graph.py`의 `execute`와 `agent/judge.py`에 반영.
4. `tests/test_tools.py`에 가짜 응답 시험 추가 (실제 API를 부르지 않는다).
