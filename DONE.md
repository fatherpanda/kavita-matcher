# kavita-matcher — DONE (v4)

로컬 만화/코믹스 시리즈를 **한국 도서 API(국립중앙도서관) + AniList + 로컬 LLM**과 매칭하고
Kavita 호환 `ComicInfo.xml`을 생성하는 Python CLI + 로컬 웹 대시보드.
스펙: `kavita-matcher-spec-v3.md` + v4 보안/안전/폐지 프로바이더 제거 요청(2026-12-20).
상태: **완료 — `python3 -m pytest tests/ -q` → `131 passed` (완전 오프라인)**.

## v4 수정 내역 (항목별 1줄)

1. **웹 보안** — Host/Origin 허용목록(루프백 + `serve --host` 값) 외 403, 모든 POST는
   `Content-Type: application/json` + `X-Kavita-Matcher: 1` 헤더 필수(누락 403/타입 오류 415),
   정적 파일 경로는 `realpath`+`commonpath`로 검사(`../`/형제 프리픽스 차단),
   `--host`가 루프백이 아니면 `--allow-remote` 없으면 기동 거부.
2. **스캔 범위** — `/api/scan`의 `dirs`는 `library_dirs` 내부(realpath 비교)만 허용(외부 400),
   `dirs` 생략 시 전체 스캔, `use_llm`(기본 false)을 `run_scan`에 전달 + UI에 "LLM 사용" 체크박스.
3. **`rewrite_archive` 스트리밍** — 엔트리를 하나씩 `zf.open`+`shutil.copyfileobj`로 복사(전체를
   메모리에 올리지 않음), 엔트리 순서/개수를 정렬 없이 정확히 검증(허용 차이는 말미에 추가되는
   ComicInfo 하나뿐), 중복 이름 엔트리는 `ZipInfo`별 보존, 각 엔트리의 `compress_type` 유지,
   ComicInfo.xml을 바이트 단위로 재검증, temp파일/원자적 교체/백업(해시 접미사)/`testzip` 유지.
4. **설정 시크릿 보존** — 환경변수에서 온 시크릿 값은 파일에 절대 저장하지 않음(파일 존재 값 또는
   명시적 업데이트만 기록), `clear` dict는 값이 truthy인 키만 삭제, 마스킹/재전송 보호/0600 유지.
5. **apply 동시성/검증** — `POST /api/apply` 핸들러 전체를 `state.write_lock` 안에서 실행,
   `anilist_id`가 정수가 아니면 400(예외 없음), overrides 파일 읽기+쓰기를 잠금 안에서
   temp파일+원자적 교체로 수행.
6. **CLI apply 안전 기본값** — `apply`는 기본적으로 dry-run(미리보기/개수 출력 + `--execute` 안내),
   실제 반영은 `--execute` 지정 시. 도움말/리포트 텍스트 갱신.
7. **네이버 프로바이더 제거** — 네이버 도서 검색 API가 2026-07-31 종료되어 NAVER API HUB로
   이관되지 않았으므로 `src/naver.py`/`tests/test_naver.py` 삭제, `naver_transport` 파라미터와
   프로바이더 루프/교차 보강 블록 제거, 한국 도서 출처는 국립중앙도서관(NL) 단독으로 단순화
   (`sources`는 `nl`+`anilist`만, Notes에 `naver:` 없음, `field_sources`에 `"naver"` 없음),
   설정에서 네이버 키/폴백/기본값 제거(`provider_priority` 기본 `["nl", "anilist"]`),
   레거시 설정 마이그레이션(네이버 키 로드 시 제거 + 첫 저장 시 파일에서 영구 소멸,
   우선순위에서 알 수 없는 프로바이더 드롭/중복 제거/빈 결과 시 기본값 폴백, 레거시 키 `clear`
   항목은 오류가 아닌 무시), UI에서 네이버 입력란/배지/필터/우선순위 옵션 제거
   (비밀 키 삭제는 `nl_cert_key`만; 구 리포트의 네이버 배지는 원본 이름으로 폴백 렌더).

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

# 적용 (MATCHED 시리즈만). 기본은 DRY-RUN 미리보기 — 아카이브를 건드리지 않음.
python3 -m src.cli apply --report output/report.json --backup-dir /경로/백업 [--force]
# 실제 반영은 --execute 필요:
python3 -m src.cli apply --report output/report.json --backup-dir /경로/백업 --execute [--force]

# 웹 대시보드 (기본 127.0.0.1:8765, 로컬 전용 바인딩)
python3 -m src.cli serve [--host 127.0.0.1] [--port 8765] [--output output] [--config config/settings.json]
# 루프백 이외 호스트로 바인딩하려면 --allow-remote 필수 (없으면 기동 거부):
python3 -m src.cli serve --host 0.0.0.0 --allow-remote
```

### 웹 UI / API 키 설정

1. `python3 -m src.cli serve` 실행 → 브라우저에서 `http://127.0.0.1:8765/`
2. **설정 탭**: 라이브러리 폴더(여러 개), 백업 폴더, 국립중앙도서관 `인증키`, LLM URL/모델
   입력 후 저장.
   - 키는 `config/settings.json`(0600)에 저장, `.gitignore` 대상.
   - 환경변수 `NL_CERT_KEY` 폴백 지원(파일 값이 우선). **환경변수 값은 파일에 절대 기록되지 않음.**
   - UI에 마스킹 값(`****abcd`)이나 빈 값이 되돌아와도 저장된 비밀은 절대 덮어쓰이지 않음.
     명시적 "비밀 키 삭제" 체크에서만 제거(체크박스 dict 값이 falsy면 삭제되지 않음).
   - 구버전 설정의 네이버 키는 로드 시 무시되고 다음 저장 시 파일에서 영구 제거된다.
3. **전체 스캔** 버튼 → 백그라운드 작업(dry-run) → 시리즈 테이블에서 상태/출처 배지/점수 확인.
   - 헤더의 **"LLM 사용"** 체크박스를 켜면 스캔 시 LLM 번역 파이프라인 사용(기본 꺼짐).
4. 시리즈 **정보 갱신** → 선택 소스만 재조회(bypass_cache 옵션) → `updated_at`/`sources`/`field_sources` 갱신.
5. 상세 패널에서 AniList ID **수동 오버라이드** 저장 + 즉시 갱신(정수가 아니면 거부).
6. `apply`는 웹에서도 `dry_run` 기본값으로 실행되며, `library_dirs` 외부 경로는 거부.
   실제 반영은 1차 안전 규칙(백업/원자적 교체/페이지 검증)을 그대로 따름.

### REST API (`src/web.py`)

`GET/POST /api/settings`, `GET /api/libraries`, `GET /api/report?status=&source=&q=`,
`POST /api/scan`, `POST /api/series/refresh`, `POST /api/refresh-all`,
`GET /api/jobs/<job_id>`, `POST /api/series/override`, `POST /api/apply`.
모든 백그라운드 작업은 `JobManager`(state/current/total/message/logs)로 진행률 조회 가능.

**보안 가드(v4)**: 모든 요청은 Host 허용목록 검사(외부 Host → 403). 모든 POST는
`Content-Type: application/json` + `X-Kavita-Matcher: 1` 헤더 + (있는 경우) 허용목록 내 Origin
필수. UI의 모든 fetch POST는 이 헤더를 자동으로 첨부한다.

## 구조

| 파일 | 역할 |
|---|---|
| `src/parser.py` | 재귀 스캐너 + 정규식 파일명 파서(시리즈 그룹핑) |
| `src/llm.py` | OpenAI 호환 로컬 LLM 클라이언트 (temperature 0, JSON 1회 재시도) |
| `src/anilist.py` | AniList GraphQL 클라이언트 — 2.4s 페이싱(25 req/min), 429 처리, 캐싱 |
| `src/nl.py` | 국립중앙도서관 Open API (서지정보/ISBN, 캐싱, transport 주입) — 유일한 한국 도서 소스 |
| `src/settings.py` | `config/settings.json` 저장소 — 마스킹, env 폴백(파일 미기록), 레거시 네이버 키 마이그레이션, 원자적 저장(0600) |
| `src/matcher.py` | AniList 점수 + 한국 도서 후보 점수/선택 + 오버라이드 |
| `src/comicinfo.py` | ComicInfo.xml 생성/병합, 한자·가나 오염 검증 |
| `src/archive.py` | cbz/zip 페이지 수, 스트리밍 원자적 재작성(순서/중복/압축 보존), 백업 |
| `src/pipeline.py` | 시리즈 오케스트레이션 + NL/AniList 병합 + `refresh_series`/`apply_series` |
| `src/web.py` | 로컬 웹 서버 + REST API + 잡 관리 + Host/Origin/POST 가드 (ThreadingHTTPServer) |
| `src/static/index.html` | 한국어 대시보드 UI (단일 페이지, POST 헤더 자동 첨부) |
| `src/cli.py` | `scan` / `apply`(dry-run 기본) / `report` / `serve`(--allow-remote 게이트) |

## 설계 결정

1. **멀티소스 병합 우선순위**: `Summary` = 국립중앙도서관 한국어 줄거리 → LLM 번역 AniList →
   AniList 영문 (`_fill_summary`가 도서 줄거리 존재 시 LLM을 호출하지 않음). `Publisher` =
   국립중앙도서관. `Year/Month/Day` = 한국 출간일 우선, 없으면 AniList `startDate`.
   `Writer/Penciller` = AniList 스태프 우선, 없으면 도서 저자 폴백. `Web` = AniList `siteUrl`
   우선. `Genre/Tags/Count/SeriesSort` = AniList.
2. **출처(provenance)**: 리포트의 시리즈 객체에 `sources`(`nl`/`anilist`만:
   HIT/MISS/DISABLED/ERROR/OVERRIDE), `field_sources`(필드별 채택 출처), `book`(병합 결과),
   `updated_at`, `source_library` 기록.
3. **한국 도서 매칭 점수**: 제목 50 + 저자 25 + 만화/권 마커 15, 50점 미만이면 채택 거부(MISS).
4. **AniList 무매칭 + 도서 매칭** = `REVIEW`로 생성(자동 apply 불가, 사람 검토 후 처리).
5. **안전**: 웹 스캔/갱신은 항상 dry-run. apply는 `library_dirs` 내부 경로만, 기본 `dry_run=true`.
   CLI `apply`는 `--execute` 전까지 dry-run. 비밀 키는 리포트/XML/캐시/로그/설정 파일(환경 유래)에
   기록하지 않음(테스트로 검증).
6. **캐싱**: `output/cache/`에 모든 소스 응답 해시 키 저장. 캐시 키에 API 시크릿/cert_key 미포함.
7. **v4 방어심 layers**: Host/Origin 허용목록(DNS rebinding/CSRF), 커스텀 헤더(CSRF 토큰),
   정적 경로 realpath 검사, 스캔 범위 제한, apply 직렬화(`write_lock`), 아카이브 스트리밍 재작성
   (메모리 안전 + 무결성 검증).
8. **네이버 제거 배경**: 네이버 도서 검색 API가 2026-07-31 종료되었고 NAVER API HUB로 이관되지
   않아 유효한 키로도 다시 동작할 수 없었음. 알라딘/카카오 도서 검색도 종료/종료 예정이라
   대안으로 채택하지 않음. 한국 서지 데이터는 국립중앙도서관 API가 단독 제공.

## 알려진 한계

- `.cbr`(RAR)은 리포트/XML 생성만 지원, apply 불가 (스펙대로).
- 국립중앙도서관 API 응답 스키마가 버전에 따라 달라 관대하게 처리 — 실데이터 검증 전까지
  필드 매핑 오인 가능성 있음. 네이버 종료로 한국 도서 출처가 NL 단독이 되어, NL 매칭 실패 시
  보강 소스가 없음(이전에는 교차 보강이 있었으나 제거됨).
- 국립중앙도서관 제목 점수는 `difflib` 기반 fuzzy — 동명이인 다중 후보 시 오선택 가능(50점 게이트로 완화).
- LLM 번역 검증은 한자/가나 문자 범위 체크만; 문장 품질은 보장하지 않음.
- AniList 검색어당 상위 20건만 조회(페이징 미구현).
- 웹 인증(비밀번호/토큰)은 없음 — Host/Origin/헤더 가드로 로컬 악용을 차단하지만,
  `--allow-remote`로 외부 노출 시에는 반드시 리버스 프록시/방화벽 뒤의 인증을 권장.
- 동시 작업은 `write_lock`으로 직렬화(단일 프로세스 내). 다중 프로세스 동시 실행 미지원.
- `rewrite_archive`는 스트리밍으로 복사하지만 압축 엔트리는 디코드→재압축하므로 CPU 집약적
  (무결성 검증 우선, 최대 처리 속도는 아님).
- 구 리포트(`output/report.json`)에 네이버 출처가 남아 있으면 UI는 라벨을 원본 이름(`naver`)으로
  폴백 렌더한다(크래시 없음). 새 리포트에는 네이버 출처가 생성되지 않는다.

## 테스트

`python3 -m pytest tests/ -q` → **`131 passed`** — 전부 오프라인(모든 HTTP/LLM transport 주입).

테스트 수 변화: v3 기준선 104 → v4 보안 패치 후 132(+28) → **네이버 제거 후 131**.
네이버 제거분: `test_naver.py` 7개 삭제, 신규 6개 추가(병합 재작성 +1, 설정 마이그레이션 +4,
웹 설정 필드 검증 +1).

- `test_settings.py` — env 폴백, **env 시크릿 파일 미기록**, 원자적 저장(0600), 마스킹,
  마스킹 재전송 보호, 명시적 삭제, clear dict truthy 판별,
  **레거시 네이버 키 로드/저장 시 소멸, 우선순위 마이그레이션(드롭/중복제거/폴백),
  레거시 키 clear 무시**
- `test_nl.py` — 파싱/HTML 제거, 캐시 히트, 캐시 키에 시크릿 미포함, 429 재시도, 우아한 실패
- `test_merge_sources.py` — **NL+AniList 병합 재작성**: NL 적중 시 Publisher/Year/Month/Day/Summary
  와 `field_sources="nl"`, NL 실패 시 AniList 영문 폴백, NL 키 없음 → DISABLED,
  **NL 줄거리가 LLM 호출 없이 Summary 채택**, 도서 단독(NL 적중+AniList 무매칭)은 REVIEW이면서
  자동 apply 제외, 리포트/XML/캐시에 키 미노출, 리포트 전체에 naver 미포함
- `test_web.py` — 임시 포트 기동, 마스킹 응답, 설정 저장/재조회, **설정 응답에 네이버 필드 없음**,
  리포트 필터, 스캔 잡(**리포트에 naver 출처/Notes 없음**), 시리즈 갱신, 오버라이드,
  `library_dirs` 외부 apply 거부
- `test_web_security.py` — **Host 403, POST 헤더/콘텐츠 타입 가드, Origin 검사, 정적 경로
  탐색 차단, 스캔 범위 제한, `use_llm` 전달, `anilist_id` 정수 검증, serve `--host` 게이트**
- `test_apply.py` — dry-run 불변성, 원자적 재작성, 병합, cbr/range 거부,
  **아카이브 순서/중복 이름/압축 보존/대용량 스트리밍, CLI apply dry-run 기본 + `--execute`**
- 기존 1차 테스트(파일명 파싱, 랭커, AniList 429, ComicInfo, apply 안전성) 유지