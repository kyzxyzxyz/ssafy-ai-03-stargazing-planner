# Tool 정의서 — Stargazing Planner

구현: `tools.py`. 필수 Tool 3종은 모두 **외부 API 툴**이다. 실행: `python tools.py` (Tool마다 정상 · 빈 입력 · 키 없음).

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
| `UPSTREAM_ERROR` | 시간 초과 · 서버 오류 · 호출 한도 초과 | 1회 재시도, 그 조회만 제외 |

## 2. search_sites — 후보 조회 (F3002)

| 항목 | 내용 |
|---|---|
| 설명 | 별을 보러 갈 곳이 정해지지 않았을 때, 출발지에서 갈 만한 거리 안의 천문대 · 별 관측지 후보(이름 · 주소 · 좌표 · 직선거리)를 얻으려고 부른다. |
| 출처 | 카카오 로컬 키워드 검색 (출발지 1건 + "천문대", "별 관측" 각 최대 3쪽) |
| 입력 | `origin`(필수), `max_km`(1~400, 기본 100), `rows`(1~15, 기본 8) |
| 출력 | `origin{query,name,address,lat,lon}`, `max_km`, `notes[]`, `sites[{site_id,name,address,lat,lon,distance_km,category,url}]`(가까운 순), `note`(직선거리 안내) |
| 기준이 다를 때 | 반경을 안 말하면 기본 100km로 조회했다고, 출발지를 다른 이름의 장소로 찾았으면 그 이름으로 계산했다고 `notes`에 밝힌다 |
| 재사용 | 같은 (출발지, 반경, 개수)는 1시간 |

## 3. get_dark_window — 상세정보 (F3003)

| 항목 | 내용 |
|---|---|
| 설명 | 그 장소 · 날짜에 하늘이 완전히 어두운 시간(저녁 천문박명 끝 ~ 새벽 천문박명 시작)과 달이 뜨고 지는 시각을 알아야 할 때 부른다. |
| 출처 | 한국천문연구원 출몰시각 정보 `getLCRiseSetInfo` (위경도 기준). 그날과 다음 날 두 번 조회 |
| 입력 | `lat`, `lon`(대한민국 범위), `night`(YYYY-MM-DD) |
| 출력 | `date, sunset, astro_dusk, astro_dawn_next, moon{rise, set, rise_next, set_next}` (모두 `HH:MM` 또는 `null`) |
| 확인 못 한 값 | 천문박명이 비면 `NO_TIME`. 월출 · 월몰이 없는 날은 `null` 그대로 (판단에서 달 상태를 앞뒤 사건으로 추론) |
| 재사용 | 위경도를 0.25° 격자로 묶어 24시간 (약 25km 안 관측지는 시각 차이 1분 안팎이라 같은 결과를 씀) |
| 응답 필드 | `RISESET_FIELDS`에 모아 둠 (`sunset · aste · astm · moonrise · moonset`). **키 발급 후 실제 응답으로 확정** |

## 4. get_sky_forecast — 보조 정보 (F3004)

| 항목 | 내용 |
|---|---|
| 설명 | 그날 밤 그 장소에 구름이 끼는지, 비가 오는지 시간대별로 알아야 할 때 부른다. 예보는 약 3일 뒤까지만 있다. |
| 출처 | 기상청 단기예보 `getVilageFcst` |
| 입력 | `lat`, `lon`, `night` |
| 처리 | 위경도 → 기상청 격자(공개 Lambert 변환식, 서울시청 60·127 확인), 지금 조회 가능한 최신 발표(02·05·…·23시 + 10분) |
| 출력 | `date, grid{nx,ny}, base, hours[{time, sky('1'맑음·'3'구름많음·'4'흐림), sky_label, pty, pop}]` (그날 18시 ~ 다음 날 05시), `notes` |
| 확인 못 한 값 | 예보 범위 밖이면 `NO_DATA` (맑다고 치지 않음). 일부 시간이 비면 그 시간은 판단하지 않는다고 `notes`에 밝힘 |
| 재사용 | 같은 격자 · 같은 발표는 30분 |

## 5. Tool 사이 값 전달

```
search_sites.sites[].lat/lon ─┬─▶ get_dark_window(lat, lon, night)
                              └─▶ get_sky_forecast(lat, lon, night)
요청 분석의 날짜 · 기간 ───────────▶ night (밤마다)
세 결과 + 요청의 제약 ─────────────▶ 관측 가능 시간 계산 (agent/judge.py)
```

## 6. 외부 API 호출 예절

KOPIS를 몰아 불러 IP가 차단된 경험을 바탕으로 처음부터 넣었다.
- 공공데이터포털 0.2초, 카카오 0.15초 간격. 간격 계산을 잠가 여러 스레드가 동시에 불러도 지킨다 (`RateLimitTests`: 8스레드 동시 호출에도 1초 구간 최대 5회).
- 같은 조회 결과 재사용(위 표). Agent도 한 실행 안에서 같은 관측지 · 밤 조회를 다시 부르지 않는다.
- 한 번에 판단하는 관측지는 6곳, 밤은 최대 4일 → 한 요청의 외부 호출 상한이 정해진다.
- 공공데이터포털 키 오류 · 한도 초과는 재시도하지 않는다.

## 7. 등록 및 확장 방법

1. `tools.py`에 함수를 만든다. 입력 검사 → `BAD_ARGUMENT`, 키 없음 → `INVALID_KEY`, 외부 호출은 `_kakao_get` · `_datagokr_get`(간격 · 오류 변환 포함)을 쓰고, 판단에 쓸 값만 `ok({...})`.
2. `TOOLS`에 `Tool(name, description, parameters, func, kind, source, fail_codes)`로 등록. 설명에는 "언제 부르는지".
3. 판단에 쓰이면 `agent/graph.py`의 `execute`와 `agent/judge.py`에 반영.
4. `tests/test_tools.py`에 가짜 응답 시험 추가 (실제 API를 부르지 않는다).
