#!/usr/bin/env bash
# 웹 페이지(docs/index.html·lib·data)를 GitHub 의 gh-pages 브랜치로 올린다(매일 run_daily.sh 끝에서 호출).
# 이력 없이 한 커밋으로 덮어쓰기(--force) 때문에 30일 지난 데이터가 저장소에 쌓이지 않는다.
# 필요: .env 의 GITHUB_TOKEN(저장소 쓰기 권한), KPEC_WEB_PASSWORD(웹 접속 비밀번호, 8자 이상).
#   데이터는 비밀번호로 암호화해서만 올린다(docs/encrypt_data.py). 비밀번호가 없으면 올리지 않는다.
# 저장소는 PAGES_REPO 로 바꿀 수 있다.
# GitHub 설정: Settings → Pages → Deploy from a branch → gh-pages / (root)
set -euo pipefail
cd "$(dirname "$0")"
REPO="${PAGES_REPO:-jonghhhh/kpec_collect}"
envval() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | sed -e 's/\r$//' -e 's/^["'"'"']//' -e 's/["'"'"']$//' || true; }
TOKEN=$(envval GITHUB_TOKEN)
[ -n "$TOKEN" ] || { echo "publish_pages: .env 에 GITHUB_TOKEN 이 없음" >&2; exit 1; }

W=data/.pages
rm -rf "$W"
mkdir -p "$W"
cp docs/index.html "$W/"
cp -r docs/lib "$W/"
KPEC_WEB_PASSWORD="$(envval KPEC_WEB_PASSWORD)" .venv/bin/python docs/encrypt_data.py docs/data "$W/data"
touch "$W/.nojekyll"   # Jekyll 처리 끄기(그대로 서비스)

G=(git -C "$W" -c user.name="kpec-bot" -c user.email="kpec-bot@users.noreply.github.com")
"${G[@]}" init -q -b gh-pages
"${G[@]}" add -A
"${G[@]}" commit -q -m "data $(TZ=Asia/Seoul date '+%F %H:%M')"
AUTH=$(printf 'x-access-token:%s' "$TOKEN" | base64 -w0)
"${G[@]}" -c http.extraHeader="Authorization: Basic $AUTH" push -q --force "https://github.com/$REPO.git" gh-pages
echo "publish_pages: $(du -sh --exclude=.git "$W" | cut -f1) → $REPO gh-pages"
rm -rf "$W"
