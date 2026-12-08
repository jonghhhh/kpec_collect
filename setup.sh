#!/usr/bin/env bash
# 처음 설치(또는 새 PC로 옮긴 뒤) 1회 실행: .venv 생성 → 패키지 → 브라우저(Chromium) → 동작 확인
#   ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10 이상 필요"'

[ -d .venv ] || "$PYTHON" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

# render: 매체(한국일보·매일경제·코리아타임스·뉴스핌 등)용 헤드리스 크롬.
# 리눅스에서 시스템 라이브러리가 없다고 나오면: sudo .venv/bin/python -m playwright install-deps chromium
.venv/bin/python -m playwright install chromium

mkdir -p data/logs
chmod +x run_daily.sh

.venv/bin/python -W ignore crawler.py --help > /dev/null
echo "설치 완료. 시험 실행: ./run_daily.sh   (전날분, 평일 약 45분)"
echo "매일 자동 실행(cron): 10 6 * * * $(pwd)/run_daily.sh"
