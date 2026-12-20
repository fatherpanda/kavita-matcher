# kavita-matcher — DONE (v3)

로컬 만화/코믹스 시리즈를 **한국 도서 API(네이버/국립중앙도서관) + AniList + 로컬 LLM**과 매칭하고
Kavita 호환 `ComicInfo.xml`을 생성하는 Python CLI + 로컬 웹 대시보드.
스펙: `kavita-matcher-spec-v3.md` (2026-12-20). 상태: **완료 — pytest 104/104 통과 (완전 오프라인)**.

## 사용법

의존성: Python 3.11+ 표준 라이브러리만 사용(`urllib`/`http.server`/`json`). 테스트는 `pytest`.

### CLI

```bash
# 스캔 (항상 dry-run; 설정 파일의 API 키 자동 사용)
python3 -m src.cli scan /경로/라이브러리 --no-llm
python3 -m src.cli scan /경로/라이브러리 --llm-url http://127.0.0.1:1234/v1

# 옵션: --limit N, --only <부분문자열>, --resume, --volume-as-number,
#       --overrides overrides.json, --output output

# 리포트만 다시 그리기
python3 -m src.cli report --report output/report.json

# 적용 (MATCHED 시리즈만, 원자적 재작성 + 백업; 기본 dry-run 아님 — 주의)
python3 -m src.cli apply --report output/report.json --backup-dir /경로/백업 [--force]

# 웹 대시보드 (기본 127.0.0.1:8765, 로컬 전용 바인딩)
python3 -m src.cli serve [--host 127.0.0.1] [--port 8765] [--output output] [--config config/settings.json]
```

### 웹 UI / API 키 설정

1. `python3 -m src.cli serve` 실행 → 브라우저에서 `http://127.0.0.1:8765/`
2. **설정 탭**: 라이브러리 폴더(여러 개), 백업 폴더, 네이버 `Client ID`/`Client Secret`,
   국립중앙도서관 `인증키`, LLM URL/모델 입력 후 저장.
   - 키는 `config/settings.json`(0600)에 저장, `.gitignore` 대상.
   - 환경변수 `NAVER_CLIENT_ID`/`NAVER_CLIENT_SECRET`/`NL_CERT_KEY` 폴백 지원
     (파일 값이 우선).
   - UI에 마스킹 값(`****abcd`)이나 빈 값이 되돌아와도 저장된 비밀은 절대 덮어쓰이지 않음.
     명시적 "비밀 키 삭제" 체크에서만 제거.
3. **전체 스캔** 버튼 → 백그라운드 작업(dry-run) → 시리즈 테이블에서 상태/출처 배지/점수 확인.
4. 시리즈 **정보 갱신** → 선택 소스만 재조회(bypass_cache 옵션) → `updated_at`/`sources`/`field_sources` 갱신.
5. 상세 패널에서 AniList ID **수동 오버라이드** 저장 + 즉시 갱신.
6. `apply`는 웹에서도 `dry_run` 기본값으로 실행되며, `library_dirs` 외부 경로는 거부.
   실제 반영은 1차 안전 규칙(백업/원자적 교체/페이지 검증)을 그대로 따름.

### REST API (`src/web.py`)

`GET/POST /api/settings`, `GET /api/libraries`, `GET /api/report?status=&source=&q=`,
`POST /api/scan`, `POST /api/series/refresh`, `POST /api/refresh-all`,
`GET /api/jobs/<job_id>`, `POST /api/series/override`, `POST /api/apply`.
모든 백그라운드 작업은 `JobManager`(state/current/total/message/logs)로 진행률 조회 가능.

## 구조

| 파일 | 역할 |
|---|---|
| `src/parser.py` | 재귀 스캐너 + 정규식 파일명 파서(시리즈 그룹핑) |
| `src/llm.py` | OpenAI 호환 로컬 LLM 클라이언트 (temperature 0, JSON 1회 재시도) |
| `src/anilist.py` | AniList GraphQL 클라이언트 — 2.4s 페이싱(25 req/min), 429 처리, 캐싱 |
| `src/naver.py` | 네이버 도서 검색 API (stdlib, 캐싱, transport 주입) |
| `src/nl.py` | 국립중앙도서관 Open API (서지정보/ISBN, 캐싱, transport 주입) |
| `src/settings.py` | `config/settings.json` 저장소 — 마스킹, env 폴백, 원자적 저장(0600) |
| `src/matcher.py` | AniList 점수 + 한국 도서 후보 점수/선택 + 오버라이드 |
| `src/comicinfo.py` | ComicInfo.xml 생성/병합, 한자·가나 오염 검증 |
| `src/archive.py` | cbz/zip 페이지 수, 원자적 재작성, 백업(충돌 방지 해시 접미사) |
| `src/pipeline.py` | 시리즈 오케스트레이션 + 멀티소스 병합 + `refresh_series`/`apply_series` |
| `src/web.py` | 로컬 웹 서버 + REST API + 잡 관리 (ThreadingHTTPServer) |
| `src/static/index.html` | 한국어 대시보드 UI (단일 페이지) |
| `src/cli.py` | `scan` / `apply` / `report` / `serve` |

## 설계 결정

1. **멀티소스 병합 우선순위** (스펙 §4.1): `Summary` = 네이버 한국어 줄거리 → LLM 번역 AniList →
   AniList 영문. `Publisher` = 네이버 → 국립중앙도서관(보강). `Year/Month/Day` = 한국 출간일 우선,
   없으면 AniList `startDate`. `Writer/Penciller` = AniList 스태프 우선, 없으면 도서 저자 폴백.
   `Web` = AniList `siteUrl` 우선. `Genre/Tags/Count/SeriesSort` = AniList.
2. **출처(provenance)**: 리포트의 시리즈 객체에 `sources`(프로바이더별 HIT/MISS/DISABLED/ERROR/OVERRIDE),
   `field_sources`(필드별 채택 출처), `book`(병합 결과), `updated_at`, `source_library` 기록.
   enrich로 채워진 필드는 실제 보강한 소스를 추적(`_field_sources`).
3. **한국 도서 매칭 점수**: 제목 50 + 저자 25 + 만화/권 마커 15, 50점 미만이면 채택 거부(MISS).
   제목 끝 권 번호("3권", "v3", 독립 숫자 "1")는 비교 전 제거.
4. **AniList 무매칭 + 도서 매칭** = `REVIEW`로 생성(자동 apply 불가, 사람 검토 후 처리).
5. **안전**: 웹 스캔/갱신은 항상 dry-run. apply는 `library_dirs` 내부 경로만, 기본 `dry_run=true`.
   비밀 키는 리포트/XML/캐시/로그 어디에도 기록하지 않음(테스트로 검증).
6. **캐싱**: `output/cache/`에 모든 소스 응답 해시 키 저장. 캐시 키에 API 시크릿/cert_key 미포함
   → 키를 바꿔도 캐시 재사용, 시크릿 유출 없음. 갱신 시 `bypass_cache`로 우회.
7. **1차 버그 수정 포함**: `DEFAULT_PACE = 60/25`(2.4s), `--only` 필터가 `--limit`보다 먼저,
   직계 부모 폴더 기준 그룹핑, `[Korean]` 언어 힌트, 백업 파일명 충돌(소스 경로 해시 접미사),
   `countryOfOrigin` 정합성 점수(15점 내 year/format/country 3분할).

## 알려진 한계

- `.cbr`(RAR)은 리포트/XML 생성만 지원, apply 불가 (스펙대로).
- 국립중앙도서관 API 응답 스키마가 버전에 따라 달라 `docs/records/data` 등 여러 형태를 관대하게 처리 —
  실데이터 검증 전까지 필드 매핑 오인 가능성 있음.
- 네이버/국립도서관 제목 점수는 `difflib` 기반 fuzzy — 동명이인 다중 후보 시 오선택 가능(50점 게이트로 완화).
- LLM 번역 검증은 한자/가나 문자 범위 체크만; 문장 품질은 보장하지 않음.
- AniList 검색어당 상위 20건만 조회(페이징 미구현).
- 웹 인증 없음 — 로컬(`127.0.0.1`) 전용 전제. `--host`로 외부 바인딩 시 주의.
- 동시 작업은 `write_lock`으로 직렬화(단일 프로세스 내). 다중 프로세스 동시 실행 미지원.

## 테스트

`python3 -m pytest tests/ -v` — **104개 전부 오프라인**(모든 HTTP/LLM transport 주입).

- `test_settings.py` — env 폴백, 원자적 저장(0600), 마스킹, 마스킹 재전송 보호, 명시적 삭제
- `test_naver.py` / `test_nl.py` — 파싱/HTML 제거, 캐시 히트, 캐시 키에 시크릿 미포함, 429 재시도, 우아한 실패
- `test_merge_sources.py` — 네이버+국립도서관+AniList 병합, `field_sources` 정확성,
  네이버 실패 시 AniList 폴백, 도서 단독 REVIEW, 리포트/XML/캐시에 키 미노출
- `test_web.py` — 임시 포트 기동, 마스킹 응답, 설정 저장/재조회, 리포트 필터, 스캔 잡,
  시리즈 갱신, 오버라이드, `library_dirs` 외부 apply 거부
- 기존 1차 테스트(파일명 파싱, 랭커, AniList 429, ComicInfo, apply 안전성) + 회귀 테스트 유지