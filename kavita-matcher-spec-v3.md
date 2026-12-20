# kavita-matcher 2차 개발 지시문 (v3) — 한국 도서 API 연동 & 로컬 웹 UI

기존 1차 구현(`src/`, `tests/`, `DONE.md`) 위에서 **diff 기반의 최소 수정**으로 2차 기능을 추가한다. 전체 파일을 불필요하게 재작성하지 말고, 신규 모듈은 추가하고 기존 모듈은 필요한 부분만 수정한다.

---

## 0. 목표 요약

1. **한국 도서 메타데이터 API 2종 연동**
   - **네이버 도서 검색 API** (`https://openapi.naver.com/v1/search/book.json`)
   - **국립중앙도서관 Open API** (서지정보 / ISBN 검색 API: `https://www.nl.go.kr/seoji/SearchApi.do`)
   - 기존 **AniList** + **로컬 LLM**과 결합하여, **한국어 출판 정보(제목/작가/출판사/발간일/줄거리/ISBN)** + **만화 특화 정보(장르/태그/원제/완결 여부/총 권수/읽기 방향)**를 통합한다.
2. **로컬 웹 서버 & 대시보드 UI (`src/web.py`, `src/static/`)**
   - 지정된 라이브러리 폴더 목록과 시리즈별 현재 제목, 매칭 상태, **데이터 출처(provenance)** 확인
   - 개별/일괄 **메타데이터 갱신(re-fetch)** 실행 및 진행 상태 표시
   - 웹 설정 화면에서 **API 키(네이버 Client ID/Secret, 국립중앙도서관 인증키)** 및 라이브러리 폴더 목록 입력·저장
3. **1차 버그 수정 포함(선행 점검)**
   - `src/anilist.py`: `DEFAULT_PACE = 60.0 / 25` (`2.4초` 간격, 최대 25 req/min)
   - `src/parser.py`: `--only` 필터 후 `--limit` 적용, 직계 부모 폴더 기준 그룹핑, `_LANG_HINT_RE`의 `' Korean'` 공백 오타 수정
   - `src/archive.py`: 백업 파일명 충돌 방지(상대 경로 유지 또는 해시 접미사)

---

## 1. 안전 및 보안 규칙 (필수)

- **로컬 전용 바인딩**: 웹 서버 기본 바인딩은 `127.0.0.1:8765`. 명시적으로 `--host`를 지정하지 않으면 외부 노출 금지.
- **API 키 보호**:
  - 저장 경로: `config/settings.json` (생성 시 권한 `0600` 권장, `.gitignore`에 `config/settings.json` 및 `output/` 추가).
  - 환경변수(`NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`, `NL_CERT_KEY`)가 있으면 기본값으로 읽되, 사용자가 웹 UI에서 저장한 값이 있으면 설정 파일 값을 우선(또는 UI에 우선순위 명시).
  - `GET /api/settings` 응답에는 **비밀 키 원문을 절대 반환하지 않는다.** 대신 `configured: true/false`와 마스킹 문자열(예: `****abcd`)만 반환한다.
  - `POST /api/settings`에서 마스킹 문자열이나 빈 값이 그대로 돌아오면 기존 저장 키를 덮어쓰지 않고 유지한다(명시적 `clear: true`일 때만 삭제).
  - `output/report.json`, `output/report.md`, `ComicInfo.xml`, 캐시 파일, 로그에 API 키를 절대 기록하지 않는다.
- **원본 아카이브 안전**:
  - 웹에서 실행하는 **스캔/갱신(refresh)** 은 항상 dry-run이며, `output/report.json`, `output/report.md`, `output/xml/...`만 갱신한다.
  - 실제 `.cbz`/`.zip` 반영(`apply`)은 사용자가 UI에서 확인 후 명시적으로 실행할 때만 수행하며, 기존 1차 안전 규칙(원자적 교체, 페이지 수/순서 검증, `--backup-dir` 백업, `.cbr`/range/변경 파일 스킵)을 그대로 따른다.
- **오프라인 테스트**: 모든 테스트는 네트워크/LLM 호출을 mock 처리하여 완전 오프라인으로 동작해야 한다.

---

## 2. 설정 저장소 (`src/settings.py`)

`config/settings.json` 구조를 관리한다.

```json
{
  "library_dirs": ["/path/to/manga"],
  "backup_dir": "output/backups",
  "naver_client_id": "",
  "naver_client_secret": "",
  "nl_cert_key": "",
  "provider_priority": ["naver", "nl", "anilist"],
  "llm_url": "http://127.0.0.1:1234/v1",
  "llm_model": ""
}
```

필수 함수:
- `load_settings(path="config/settings.json") -> dict`: 파일이 없으면 기본값 + 환경변수 반환.
- `save_settings(updates: dict, path="config/settings.json") -> dict`: 원자적 저장(임시 파일 → `os.replace`), 비밀 키는 마스킹 값/빈 문자열 무의미 업데이트 방지.
- `public_settings(settings: dict) -> dict`: 비밀 키를 마스킹 처리한 API 응답용 dict 생성 (`naver_client_id_masked`, `naver_configured`, `nl_configured` 등).
- `mask_secret(value: str) -> str`: 길이가 4 초과면 마지막 4글자만 남기고 마스킹, 짧으면 전부 `*`.

---

## 3. 한국 도서 API 클라이언트

외부 패키지 추가 없이 Python 표준 라이브러리(`urllib.request`, `urllib.parse`, `json`)만 사용한다. 모든 응답은 기존 `src/cache.py`에 해시 키로 캐싱한다.

### 3.1 네이버 도서 검색 API (`src/naver.py`)
- 엔드포인트: `GET https://openapi.naver.com/v1/search/book.json?query=<encoded>&display=10`
- 헤더:
  - `X-Naver-Client-Id: <naver_client_id>`
  - `X-Naver-Client-Secret: <naver_client_secret>`
- 캐시 네임스페이스: `naver_book` (키에 API 시크릿을 절대 포함하지 말 것)
- 정규화 반환 스키마(공통 도서 dict):
  ```python
  {
      "source": "naver",
      "source_id": item.get("isbn", ""),
      "title": strip_html(item.get("title", "")),
      "author": item.get("author", "").replace("^", ", "),
      "publisher": item.get("publisher", ""),
      "pubdate": item.get("pubdate", ""),  # YYYYMMDD
      "description": strip_html(item.get("description", "")),
      "isbn": item.get("isbn", ""),
      "image": item.get("image", ""),
      "url": item.get("link", ""),
  }
  ```
- 에러/한도 처리:
  - 키 미설정 시 `ProviderUnavailable` 발생 또는 빈 결과 + 상태 메시지 반환(전체 스캔 중단 금지).
  - HTTP 429/5xx 시 짧은 백오프 후 제한된 재시도(최대 2회).

### 3.2 국립중앙도서관 Open API (`src/nl.py`)
- 엔드포인트: `GET https://www.nl.go.kr/seoji/SearchApi.do`
- 주요 쿼리 파라미터:
  - `cert_key=<nl_cert_key>`
  - `result_style=json`
  - `page_no=1`, `page_size=10`
  - `title=<검색어>` (ISBN 직접 조회 시 `isbn=<isbn>`)
- 캐시 네임스페이스: `nl_seoji` (키에 `cert_key`를 절대 포함하지 말 것)
- 정규화 반환 스키마(네이버와 동일한 공통 dict 구조):
  - `source`: `"nl"`
  - `source_id`: `EA_ISBN` 또는 `SET_ISBN` 또는 `TITLE_URL`
  - `title`: `TITLE`
  - `author`: `AUTHOR`
  - `publisher`: `PUBLISHER`
  - `pubdate`: `REAL_PUBLISH_DATE` 또는 `PUBLISH_PREDATE`
  - `description`: `BOOK_INTRODUCTION_URL` 제외, 응답에 요약 필드가 있으면 사용(없으면 빈 문자열)
  - `isbn`: `EA_ISBN` / `SET_ISBN`
  - `url`: `TITLE_URL` (존재 시)
- 키 미설정 또는 API 오류 시 전체 스캔을 중단하지 않고 `source_status`에 에러 사유만 기록한다.

---

## 4. 멀티 소스 매칭 & 출처(Provenance) 병합 (`src/matcher.py`, `src/pipeline.py`, `src/comicinfo.py`)

### 4.1 조회 및 병합 전략
시리즈당 1회 실행하며, **수동 오버라이드(`overrides.json`)는 항상 최우선**이다.

1. **한국어 도서 정보 조회 (설정된 키가 있는 소스만 호출)**
   - **네이버 도서 API**: 한국어 제목 검색 → 점수 산출(제목 유사도 + 저자 일치 + 만화/권 정보 가중) → 최상위 후보 선택.
   - **국립중앙도서관 API**: 제목 또는 네이버 결과의 ISBN으로 조회 → 출판사/발간일/ISBN/서지정보 보강.
2. **AniList 조회 (기존 로직 유지)**
   - 장르(`Genre`), 태그(`Tags`), 원제(`SeriesSort`), 완결 여부 및 총 권수(`Count`), 읽기 방향(`Manga`), 영문 줄거리(한국어 줄거리가 없을 때 LLM 번역 폴백).
3. **필드별 병합 우선순위 (기본 규칙)**
   - `Series` / `LocalizedSeries`: 한국어 정제 제목 (또는 한국 도서 매칭 제목)
   - `SeriesSort`: AniList `romaji`
   - `Publisher`: 네이버 → 국립중앙도서관
   - `Summary`: 네이버 한국어 줄거리 → (없으면) LLM 번역한 AniList 줄거리 → (실패 시) AniList 영문 줄거리
   - `Writer` / `Penciller`: AniList 스태프 역할 매핑 우선, 없으면 네이버/국립중앙도서관 저자
   - `Year` / `Month` / `Day`: 한국 출간일(네이버/국립중앙도서관) 우선, 없으면 AniList `startDate`
   - `Genre` / `Tags` / `Count` / `Manga`: AniList
   - `Web`: AniList `siteUrl` 우선, 없으면 네이버/국립중앙도서관 `url`
   - `Notes`: 사용된 소스 요약 포함 (예: `kavita-matcher anilist:30001 naver:979... nl:979... score:95`)

### 4.2 리포트 출처(Provenance) 스키마 확장
`output/report.json`의 각 시리즈 객체에 아래 필드를 추가한다.

```json
{
  "sources": {
    "naver": { "status": "HIT", "id": "97911...", "title": "...", "url": "...", "error": null },
    "nl": { "status": "HIT", "id": "97911...", "title": "...", "publisher": "...", "error": null },
    "anilist": { "status": "HIT", "id": 30001, "title": "...", "url": "...", "error": null }
  },
  "field_sources": {
    "Series": "naver",
    "Summary": "naver",
    "Publisher": "nl",
    "Genre": "anilist",
    "Tags": "anilist",
    "SeriesSort": "anilist",
    "Writer": "anilist",
    "Year": "naver"
  },
  "updated_at": "2026-12-20T04:10:00",
  "source_library": "/path/to/manga"
}
```
- `status` 값: `HIT` | `MISS` | `DISABLED`(키 없음) | `ERROR` | `OVERRIDE`
- 기존 필드(`key`, `folder`, `clean_title`, `status`, `anilist_id`, `score`, `files` 등)는 하위 호환을 위해 그대로 유지한다.

---

## 5. 로컬 웹 서버 & UI (`src/web.py`, `src/static/index.html`)

### 5.1 CLI 진입점 (`src/cli.py`)
```bash
python3 -m src.cli serve [--host 127.0.0.1] [--port 8765] [--output output] [--config config/settings.json]
```
- 의존성 없이 Python 표준 라이브러리 `http.server.ThreadingHTTPServer` 사용.
- 정적 파일은 `src/static/`에서 서빙(`index.html`, 필요 시 `app.js`, `style.css`).

### 5.2 REST API 엔드포인트

| 메서드 | 경로 | 역할 |
|---|---|---|
| `GET` | `/api/settings` | 설정 조회 (비밀 키는 마스킹 + `configured` boolean만 반환) |
| `POST` | `/api/settings` | 라이브러리 폴더 목록, 백업 폴더, API 키, LLM 설정 저장 |
| `GET` | `/api/libraries` | 설정된 폴더 목록 및 폴더 존재 여부/파일 수 요약 |
| `GET` | `/api/report` | 현재 `output/report.json` 조회 (필터 쿼리: `status`, `source`, `q`) |
| `POST` | `/api/scan` | 지정 폴더(또는 전체 등록 폴더) 스캔 + 멀티 소스 매칭 백그라운드 작업 시작 |
| `POST` | `/api/series/refresh` | 특정 시리즈(`key`)만 API 재조회하여 메타데이터·XML·리포트 갱신 (body: `{"key": "...", "providers": ["naver", "nl", "anilist"], "bypass_cache": true}`) |
| `POST` | `/api/refresh-all` | 현재 리포트의 전체 시리즈 메타데이터 일괄 재조회 백그라운드 작업 시작 (`bypass_cache` 옵션) |
| `GET` | `/api/jobs/<job_id>` | 백그라운드 스캔/갱신 작업 진행률(`running`/`done`/`error`, `current`, `total`, `message`, `logs`) |
| `POST` | `/api/series/override` | 특정 시리즈의 `overrides.json` 항목 지정(AniList ID 등) |
| `POST` | `/api/apply` | 사용자가 선택한 `MATCHED` 시리즈(또는 특정 `key` 목록)에 `ComicInfo.xml` 안전 적용 (`backup_dir` 사용, `dry_run` 옵션 지원) |

- 동시 쓰기 방지: `report.json` / `settings.json` 갱신 및 백그라운드 작업은 `threading.Lock`으로 보호한다.
- 경로 검증: `/api/series/refresh`와 `/api/apply`에서 요청된 파일/폴더가 등록된 `library_dirs` 내부인지 확인한다(임의 경로 조작 방지).

### 5.3 웹 화면 구성 (단일 페이지, 한국어 UI)

1. **상단 요약 바**
   - 등록 폴더 수, 전체 시리즈 수, `MATCHED` / `REVIEW` / `UNMATCHED` 카운트
   - 연동 상태 배지: 네이버 API (`연결됨`/`미설정`), 국립중앙도서관 API (`연결됨`/`미설정`), AniList (`활성`), LLM (`활성`/`미연결`)
   - 버튼: `전체 스캔`, `전체 메타데이터 갱신`
2. **시리즈 목록 테이블 (메인 화면)**
   - 검색어 입력 + 상태 필터(`전체`/`MATCHED`/`REVIEW`/`UNMATCHED`) + 출처 필터(`naver`/`nl`/`anilist`)
   - 표시 컬럼:
     - **라이브러리 폴더**
     - **현재 제목** (정제 제목 / 원제)
     - **매칭 상태 & 점수**
     - **데이터 출처 배지** (`네이버`, `국립도서관`, `AniList`, `수동` — 각 `HIT`/`MISS`/`DISABLED`/`ERROR` 색상 구분)
     - **파일 수**
     - **갱신 시각**
     - **액션**: `상세 보기`, `정보 갱신`, `적용(cbz)`
3. **시리즈 상세 패널(드로어 또는 모달)**
   - 필드별 실제 값과 **출처 표시** (예: `Summary` ← `네이버`, `Publisher` ← `국립도서관`, `Genre` ← `AniList`)
   - 각 소스별 매칭 후보/원본 링크/에러 사유
   - 포함 파일 목록 (`.cbz`/`.cbr`/range 표시)
   - 수동 오버라이드(AniList ID 입력) 저장 + 즉시 `정보 갱신(캐시 무시)` 버튼
4. **설정 탭**
   - **라이브러리 폴더 목록** 추가/삭제 (여러 폴더 지원)
   - **백업 폴더** 경로 입력
   - **네이버 도서 검색 API**: `Client ID`, `Client Secret` 입력 (마스킹 표시 + 설정 여부 배지 + 삭제 체크)
   - **국립중앙도서관 Open API**: `인증키(Cert Key)` 입력 (마스킹 표시 + 설정 여부 배지 + 삭제 체크)
   - **로컬 LLM URL / 모델** 설정
   - `설정 저장` 버튼 및 `API 연결 테스트` 버튼(선택: 각 API에 가벼운 테스트 쿼리 1건 실행)

---

## 6. 테스트 (`tests/`, pytest, 완전 오프라인)

기존 56개 테스트를 모두 유지하고 아래 테스트를 추가한다.

- `tests/test_settings.py`
  - 환경변수 폴백, 파일 저장/로드, 원자적 저장
  - `public_settings`에서 비밀 키 원문이 노출되지 않음
  - 마스킹 문자열 재전송 시 기존 비밀 키가 유지됨
- `tests/test_naver.py`
  - 정상 검색 응답 파싱 및 HTML 태그 제거
  - 캐시 히트 시 2회차 요청 생략, 캐시 키에 API 시크릿 미포함
  - 429/5xx 재시도 및 키 미설정 시 우아한 실패
- `tests/test_nl.py`
  - 정상 JSON 응답(`docs` 등) 파싱 및 ISBN/출판사/저자 매핑
  - 캐시 히트, 캐시 키에 `cert_key` 미포함
  - 키 미설정/오류 시 우아한 실패
- `tests/test_merge_sources.py`
  - 네이버(줄거리) + 국립중앙도서관(출판사) + AniList(장르/태그/총권수) 병합 결과 검증
  - `field_sources`가 실제 채택된 출처를 정확히 기록하는지 검증
  - 네이버 실패 시 AniList + LLM 번역으로 폴백되는지 검증
  - `report.json` 및 `ComicInfo.xml`에 API 키가 포함되지 않는지 검증
- `tests/test_web.py`
  - 임시 포트(`port=0`)로 `ThreadingHTTPServer` 기동 후 `urllib`로 API 호출
  - `GET /api/settings` 마스킹 검증, `POST /api/settings` 저장 및 재조회 검증
  - `GET /api/report` 필터링(`status`, `source`, `q`) 검증
  - `POST /api/series/refresh` 실행 후 `report.json`의 `updated_at`, `sources`, `field_sources` 갱신 검증
  - `POST /api/apply`가 `library_dirs` 외부 경로 요청을 거부하는지 검증
- 1차 회귀 테스트 추가
  - `DEFAULT_PACE == 2.4`
  - `--only` + `--limit 1` 순서 검증
  - 중첩 폴더(`category/series_a`, `category/series_b`) 분리 그룹핑 검증
  - `[Korean]` 언어 힌트 파싱 검증
  - 동일 파일명/크기 서로 다른 폴더 백업 충돌 방지 검증

---

## 7. 완료 기준

1. `python3 -m pytest tests/ -v` 전체 통과.
2. `config/settings.json` 및 `output/`이 `.gitignore`에 포함됨.
3. 실제 라이브러리 폴더에 `apply`를 실행하지 않음(테스트 fixture만 사용).
4. `DONE.md`에 2차 기능 사용법(`serve`, API 키 설정, 웹 갱신 흐름), 설계 결정, 알려진 한계를 추가한 뒤 종료.
5. 동일한 오류가 3회 연속 발생하면 원인과 시도 내용을 `BLOCKED.md`에 기록하고 중단.
