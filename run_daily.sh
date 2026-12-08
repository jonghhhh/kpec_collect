#!/usr/bin/env bash
# 서약사 전날 게시 기사 URL 일일 수집. Windows 작업 스케줄러(또는 cron)로 매일 아침 1회 실행.
#   인자 없이: 전날(KST)분 + 최근 CATCHUP_DAYS 일 중 결과 파일이 없는 날(PC 가 꺼져 있던 날)을 함께 수집
#   ./run_daily.sh 2026-11-20 : 그날만 재수집(다시 돌려도 URL은 중복 저장되지 않음)
# 결과(날짜마다): data/urls_날짜.xlsx · data/urls_날짜.json · data/report_날짜.md · docs/data/days/날짜.json.gz
# 보관: KEEP_DAYS(기본 30)일보다 오래된 게시일의 DB 행·파일은 자동 삭제
# 끝으로 publish_pages.sh 가 웹 페이지·데이터를 GitHub Pages(gh-pages)로 올린다
set -euo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python
KEEP_DAYS="${KEEP_DAYS:-30}"
CATCHUP_DAYS="${CATCHUP_DAYS:-3}"   # 하루 넘게 늦으면 목록·사이트맵에서 기사가 빠지므로 너무 멀리는 보지 않는다
mkdir -p data/logs

# 같은 시각에 두 번 돌지 않게 (전 실행이 길어진 경우)
exec 9>data/.run.lock
if ! flock -n 9; then
    echo "$(date '+%F %T') 이전 실행이 아직 진행 중 — 건너뜀" >> data/logs/skipped.log
    exit 0
fi

collect() {
    local DAY="$1" LOG="data/logs/crawl_$1.log"
    {
        echo "=== $(date '+%F %T') 대상일 $DAY 시작"
        # 경로 점검 결과는 7일마다 자동 갱신(--probe-days). 매체 동시 25곳, 서버 IP당 1초 간격
        $PY -W ignore crawler.py crawl --day "$DAY" --concurrency 25
        $PY -W ignore crawler.py status --day "$DAY" > "data/logs/status_${DAY}.txt"
        # 제목이 빈 URL 은 기사 페이지를 열어 보완(서버 IP당 1초 간격)
        $PY -W ignore crawler.py titles --day "$DAY"
        $PY -W ignore crawler.py export --day "$DAY" --format xlsx
        $PY -W ignore crawler.py export --day "$DAY" --format json
        $PY -W ignore crawler.py report --day "$DAY"
        $PY -W ignore docs/build_data.py --day "$DAY"
        head -1 "data/logs/status_${DAY}.txt"
        echo "=== $(date '+%F %T') 끝"
    } >> "$LOG" 2>&1
}

if [ $# -ge 1 ]; then
    collect "$1"
else
    # 놓친 날(결과 json 없음)을 오래된 순으로 먼저, 마지막에 어제
    for k in $(seq "$CATCHUP_DAYS" -1 2); do
        D=$(TZ=Asia/Seoul date -d "$k days ago" +%F)
        [ -f "data/urls_${D}.json" ] || collect "$D"
    done
    collect "$(TZ=Asia/Seoul date -d yesterday +%F)"
fi

{
    $PY -W ignore crawler.py prune --keep-days "$KEEP_DAYS"
    # 웹 단일 파일판(docs/dist/kpec_articles.html) 갱신 — 보관 기간과 같은 범위
    $PY -W ignore docs/build_data.py --bundle-only --bundle-days "$KEEP_DAYS"
    # GitHub Pages(gh-pages 브랜치) 갱신 — 다른 PC 사용자는 Pages 주소에서 바로 내려받는다
    ./publish_pages.sh || echo "$(date '+%F %T') Pages 업로드 실패"
} >> data/logs/daily.log 2>&1

# 90일 지난 실행 로그 정리
find data/logs -name '*.log' -mtime +90 -delete 2>/dev/null || true
