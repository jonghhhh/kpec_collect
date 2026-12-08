# 신문윤리위 서약사 당일 게시 기사 URL 전수 수집기

서약사 147개 사이트(일간 124, 주간 13, 온라인 전용 10)가 **대상일에 자기 웹사이트에 게시한 기사 URL 전부**를 모은다.
언론사가 골라 보내는 RSS는 쓰지 않는다. 언론사 웹의 **전체기사 목록**을 기본 경로로 삼고, 게시일로 거른다.
하루 한 번, 다음 날 새벽에 전날분을 돌리는 것을 전제로 한다.

## 설치 (.venv)
```bash
./setup.sh      # .venv 생성 → requirements.txt → Playwright Chromium → 동작 확인 (Python 3.10 이상)
```
수동 설치: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m playwright install chromium`

## 실행
```bash
.venv/bin/python crawler.py probe                    # 1) 매체별 수집 경로 점검 (주 1회, --reprobe 로 강제)
.venv/bin/python crawler.py crawl                    # 2) 전날 게시분 수집 (--day 2026-11-20 | today)
.venv/bin/python crawler.py status                   # 3) 매체별 건수·경로별 대조
.venv/bin/python crawler.py titles                   # 4) 제목 빈 URL 은 기사 페이지 열어 제목 보완
.venv/bin/python crawler.py export                   # 5) data/urls_날짜.csv (--format jsonl | xlsx)
.venv/bin/python crawler.py report                   # 6) data/report_날짜.md 매체별 현황 표
.venv/bin/python crawler.py testlist --only hani.co.kr "/arti?page={page}"   # 목록 URL 후보 점검
.venv/bin/python crawler.py testlist --only hani.co.kr                       # 메뉴의 목록 후보 나열
```
### 매일 자동 실행 (`run_daily.sh`)
**반드시 다음 날 새벽에 전날분을 돌린다.** 뉴스 사이트맵은 최근 약 이틀치만 담고, 웹 목록도 새 기사에 밀려 내려간다. 하루 넘게 지나 돌리면 일부가 빠진다. 실측으로는 대상일 이튿날 01시 재수집에서 경북매일이 103건에서 64건으로 줄었다.

`run_daily.sh`가 하는 일:
- 전날(KST) 게시분을 crawl한다.
- 결과를 `data/logs/status_날짜.txt`, `data/urls_날짜.csv`, `data/urls_날짜.jsonl`로 남긴다.
- 실행 로그는 `data/logs/crawl_날짜.log`에 쌓는다.
- 이전 실행이 아직 끝나지 않았으면 건너뛴다(flock).
- 경로 점검 결과가 7일을 넘으면 crawl이 자동으로 다시 점검한다(`--probe-days`). 접속에 실패한 매체는 다음 날 다시 점검한다.

```bash
./run_daily.sh               # 전날분
./run_daily.sh 2026-11-20    # 특정일 다시 받기(중복 저장 없음)
crontab -e                   # 10 6 * * * /home/jh/vscode/press_ethics_collect/run_daily.sh
```
WSL에서는 cron 서비스가 켜져 있어야 한다(`sudo service cron start`). 꺼져 있으면 Windows 작업 스케줄러로 `wsl -e /home/jh/vscode/press_ethics_collect/run_daily.sh`를 실행한다.
전체 실행에는 평일 약 45분, 토요일 약 13분이 걸린다(2026-11-22 실측, 147곳). 서버 IP당 1초 간격을 지키고 뉴시스·파이낸셜뉴스처럼 섹션 목록이 많은 매체가 있기 때문이다.

## 수집 경로 (매체마다 probe가 판별, 결과를 모두 합친다)
| 경로 | 내용 | 비고 |
|---|---|---|
| **list** | 웹 전체기사 목록을 대상일보다 오래된 기사가 나올 때까지 넘김 | 기본. 엔디소프트 계열은 `/news/articleList.html?page=N&view_type=sm` |
| **render** | Playwright로 '더보기'·스크립트 페이지 번호를 눌러 펼침 | `sites.csv` 에 `render:` 로 지정한 매체만 |
| **idscan** | 기사 ID가 순번인 매체: 이진 탐색으로 대상일 ID 구간을 찾아 전부 확인 | 전체 목록이 없을 때만. 빈 번호 = 삭제·비공개 후보 |
| **sitemap** | 뉴스 사이트맵(게시일 기준) | 대조·보완용. 목록이 막힌 매체는 주 경로 |
| **home** | 첫 화면·섹션 첫 쪽 | 부분 수집 |

게시일 판정 순서: URL 속 날짜 → 목록에 표시된 날짜 → 뉴스 사이트맵 publication_date → 기사 페이지(meta, JSON-LD, "입력 2026.11.20", `<time>`).

`status` 의 수집 방식
- **전수**: 웹 목록 또는 ID 구간으로 그날 전체를 훑음
- **사이트맵 의존**: 웹 목록을 끝까지 넘길 수 없어 사이트맵이 주 경로
- **부분**: 첫 화면·섹션 첫 쪽만
- `sitemap만=N`: 사이트맵에는 있고 웹 목록에는 없던 건수, `빈번호=N`: ID 구간 안의 빈 번호

## sites.csv `start` 열 (자동 탐지가 틀린 매체를 고정)
| 값 | 뜻 |
|---|---|
| (빈칸) | probe 자동 탐지 사용 |
| `/news/List?p={page:20:1}` | `{page:STEP:BASE}` = BASE + (쪽-1)×STEP 오프셋 |
| `/arti?page={page}` | 쪽 번호 |
| `a?page={page} \| b?page={page}` | 여러 목록을 합침 |
| `/{sec:politics,society}/all/{page}` | 섹션마다 하나씩 펼침 |
| `render:https://…` | 브라우저로 펼침 |
| `-` | 자동 탐지 목록을 쓰지 않음(섹션 목록 오탐 등) → idscan·사이트맵 |
| `URL @post:a=1&page={page}` | 쪽 넘김이 POST(부산일보) |
| `URL @js:정규식=>기사URL` · `URL @attr:data-id=>기사URL` | 링크가 스크립트 호출·속성·JSON 키(`@attr:"aid"=>…`)에만 있음(이데일리·새전북신문·일간스포츠) |
| `@pubtime …` | URL 날짜 대신 기사 페이지의 게시 시각으로 판정 |
| `@capped …` | 웹 목록이 몇 쪽에서 끊김 → 보고서에 사이트맵 의존으로 표시 |

## 예의·안전
- robots.txt를 지킨다. `--ignore-robots` 는 해당 언론사의 서면 동의가 있을 때만 쓴다.
- 서버 IP 단위로 요청 간격 1초를 둔다(여러 매체가 한 서버를 공유함). 엔디소프트 계열은 동시 3곳까지만 처리한다.
- UA는 `KPEC-Monitor/0.3 (press-ethics review; +https://www.ikpec.or.kr)` 로 신원을 밝힌다. 방화벽 차단은 우회하지 않는다.

## 현재 가능한 수준 (2026-11-22)
**147곳 중 141곳이 정상 수집된다.** 매체별 상세와 수집되지 않는 매체 명단은 `GUIDE.md`에 있다.

| 수준 | 매체 수 | 내용 |
|---|---:|---|
| 웹 전수 | 139 | 웹 전체기사 목록 또는 ID 구간을 전날 기사가 나올 때까지 훑고 사이트맵과 합친다 |
| 사이트맵 의존 | 2 | 한국경제(목록 2쪽부터 방화벽 403, 우회하지 않음), 파이낸셜뉴스(목록이 서버에서 5쪽으로 끊김) |
| 부분 | 0 | |
| 수집 불가 | 6 | robots.txt 차단 4곳(내일신문·대한경제·아시아경제·아시아일보), 비즈엠(서버 503), 수도일보(도메인 만료) |

실측:
- 2026-11-20(금): 124곳, 25,080건, 웹 확인 74%. 이때는 사이트맵 의존 5곳, 수집 불가 15곳이었다.
- 2026-11-21(토): `run_daily.sh`로 실제 실행했다. 현재 설정으로 115곳 7,754건, 웹 확인 75%, 13분 걸렸다.

- 웹 전수 139곳은 목록을 끝까지 넘겨 그날 웹에 실린 기사를 사실상 모두 잡는다.
  - 그래도 어떤 목록에도 노출되지 않은 기사는 원리상 알 수 없다.
- 공유 서버 8곳(경남도민일보·경인매일·기호일보·남도일보·전남일보·백세시대·법률신문·약사공론)과 수도권일보는 2026-11-22에 차단이 풀려 복구됐다.
  - 경남도민일보는 서버가 중간 인증서를 빠뜨려 `certs/intermediates.pem`으로 보완했다. TLS 검증은 그대로 유지한다.
- 파이낸셜뉴스는 하루 약 3,500건이 실제로 게시된다(표본 검증). 웹 목록은 1~2시간 분량만 보여 준다.
- **`@pubtime` 매체**(국민일보·메트로경제·영남일보·국제신문): URL 날짜가 입력일이나 지면일이라 기사 페이지의 게시 시각으로 판정한다.
- **웹 목록이 사이트맵보다 많은 매체가 많다.** 사이트맵만으로는 게시분 전체를 대신할 수 없다.

  | 매체 | 웹 목록 | 사이트맵 |
  |---|---:|---:|
  | 뉴스1 | 1,138 | 398 |
  | 매일일보 | 287 | 66 |
  | 한스경제 | 220 | 53 |
  | 신아일보 | 202 | 65 |
  | 뉴스핌 | 599 | 542 |
- 반대로 머니투데이·동아일보는 목록을 끝까지 넘겨도 사이트맵에만 있는 기사가 있다. 그래서 두 경로를 합쳐 쓴다.

## 파일
- `setup.sh`: 설치(1회)
- `crawler.py`: 전체 코드(매체별 코드 없음)
- `GUIDE.md`: 종합 안내서(취지, 구축 과정 전체 기록, 실행 파일 설명, 매일 사용법, 언론사별 상황, 문제 해결)
- `run_daily.sh`: 일일 실행(cron용)
- `sites.csv`: 서약사 목록·고정 목록 URL
- `certs/intermediates.pem`: 중간 인증서를 빠뜨린 서버용 공개 CA 중간 인증서
- `data/kpec.sqlite`: 저장소
  - `profile`: 매체별 경로
  - `url`: 기사 URL·게시일·출처
  - `idstate`: 순번 ID 구간
  - `runlog`: 실행 기록
- `data/urls_YYYY-MM-DD.csv`: export 결과
- `data/urls_YYYY-MM-DD.xlsx`: 시트 '요약'(매체별 수준·건수·제목 수·경로) + '기사'(전체 URL·제목, 필터)
