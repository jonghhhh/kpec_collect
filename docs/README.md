# 서약사 기사 내려받기 (docs/)

서약사(유형별·개별 선택)와 게시일 범위(최근 30일 안)를 고르면 수집된 기사 정보·URL 을 xlsx 로 내려받는 정적 웹 페이지.
서버 프로그램 없이 HTML + 데이터 파일만으로 동작하고, 엑셀은 브라우저에서 만든다(ExcelJS, `lib/` 에 포함).

```
docs/
  index.html             페이지 (사용자는 이것만 연다)
  lib/exceljs.min.js     엑셀 생성 라이브러리
  build_data.py          data/kpec.sqlite → docs/data/ 변환
  data/index.json        서약사 전체(유형·수집 상태)·날짜별 매체 건수        ← git 에 넣지 않음
  data/days/날짜.json.gz  그날 기사 전체(평일 약 1.7MB)                     ← git 에 넣지 않음
  dist/kpec_articles.html 데이터까지 넣은 단일 파일(오프라인 배포용)          ← git 에 넣지 않음
```

## 운영 흐름 (수집 PC)

```
06:10 Windows 작업 스케줄러(register_task.ps1) → WSL run_daily.sh
  ├ crawler.py crawl·titles   전날(+놓친 날) 수집          평일 약 2시간, 주말 15분 안팎
  ├ export xlsx·json           data/urls_날짜.xlsx / .json
  ├ docs/build_data.py         docs/data/ 갱신
  ├ crawler.py prune           30일 지난 날짜 삭제
  └ publish_pages.sh           docs/index.html·lib·data → GitHub gh-pages 브랜치(덮어쓰기)
```

gh-pages 는 매번 이력 없이 한 커밋으로 덮어써서 저장소 용량이 쌓이지 않는다.

**접속 비밀번호**: Pages 에는 데이터를 `.env` 의 `KPEC_WEB_PASSWORD`(8자 이상)로 암호화해서만 올린다
(`docs/encrypt_data.py`, PBKDF2-SHA256 60만 회 → AES-256-GCM). 페이지는 비밀번호를 받아 브라우저에서 푼다.
비밀번호가 없으면 publish_pages.sh 는 업로드하지 않는다. 비밀번호를 바꾸면 다음 업로드부터 새 비밀번호만 통한다.
로컬 `docs/data/` 와 단일 파일판 `docs/dist/` 는 암호화하지 않으므로 밖으로 내보낼 때 주의.
GitHub 설정: **Settings → Pages → Deploy from a branch → `gh-pages` / `(root)`**

## 로컬에서 보기

```bash
.venv/bin/python docs/build_data.py         # 전체 날짜 재생성
python3 -m http.server 8000 -d docs         # http://localhost:8000
```

index.html 을 파일로 직접 열면(file://) 데이터를 못 읽는다. 서버 없이 열 파일이 필요하면
`docs/dist/kpec_articles.html`(데이터 포함 단일 파일, 매일 갱신)을 쓴다.

## xlsx 구성

- **요약**: 매체 × 날짜별 건수, 수집 상태(전수·사이트맵 의존·수집 불가), 수집 경로·사유
- **기사**: 매체, 유형, 도메인, 제목, URL(링크), 게시일, 발견 경로, 최초 수집 시각
