#!/usr/bin/env python3
"""수집 DB(data/kpec.sqlite) → 웹 페이지용 정적 데이터(docs/data/).

  docs/data/index.json              서약사 전체(유형·수집 상태)·날짜별 매체 건수
  docs/data/days/YYYY-MM-DD.json.gz 그날 기사 전체(매체·제목·URL·발견 경로·최초 수집 시각)

사용법
  .venv/bin/python docs/build_data.py                  # DB 의 모든 날짜를 다시 만든다
  .venv/bin/python docs/build_data.py --day 2026-11-26 # 그날 파일만 새로 쓰고 index.json 갱신
  .venv/bin/python docs/build_data.py --bundle-only --bundle-days 30
      # docs/dist/kpec_articles.html: 데이터·엑셀 라이브러리를 모두 넣은 단일 파일(서버 없이 더블클릭으로 열림)
정적 파일만 만들기 때문에 로컬(python -m http.server)이나 GitHub Pages 에 그대로 올려 쓸 수 있다.
"""
import argparse
import base64
import csv
import gzip
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
sys.path.insert(0, str(ROOT))
from crawler import GROUP_KO, clean_title, site_rows  # noqa: E402

KST = timezone(timedelta(hours=9))
GROUP_ORDER = ["daily_member", "daily_nonmember", "weekly", "online_only"]
SCHEDULE = {"time": "06:10", "keep_days": 30}  # run_daily.sh·register_task.ps1 과 맞출 것


def build_day(db, day, out_dir):
    rows, counts = [], Counter()
    for dom, site, title, url, sources, first_seen in db.execute(
            "SELECT domain, site, title, url, sources, first_seen FROM url WHERE pub_day=? ORDER BY domain, url",
            (day,)):
        rows.append([dom, clean_title(title, site) or "", url, sources or "", (first_seen or "")[:16]])
        counts[dom] += 1
    data = {"day": day, "cols": ["domain", "title", "url", "sources", "first_seen"], "rows": rows}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    # mtime=0: 내용이 같으면 파일도 같게
    (out_dir / f"{day}.json.gz").write_bytes(gzip.compress(raw, 9, mtime=0))
    return dict(counts)


def all_sites(path):
    """sites.csv 전체(비활성 포함)."""
    with open(path, encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def site_list(db, sites, last_counts):
    """매체별 유형·수집 상태(전수/사이트맵 의존/부분/수집 불가/제외)·사유."""
    active = [s for s in sites if (s.get("enabled") or "1").strip() == "1"]
    info = {st["domain"] + "|" + st["name"]: (lvl, why) for lvl, st, why, _ in
            site_rows(db, active, Counter(last_counts))}
    out = []
    for s in sites:
        key = s["domain"] + "|" + s["name"]
        lvl, why = info.get(key, ("제외", (s.get("note") or "").strip() or "수집 대상에서 제외"))
        why = re.sub(r"\s*\([^)]*--[^)]*\)", "", why)  # 운영자용 명령 안내는 공개 페이지에서 뺀다
        out.append({"domain": s["domain"], "name": s["name"], "group": s.get("group") or "etc",
                    "level": lvl, "why": why, "id": key})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", help="이 날짜만 다시 만든다(YYYY-MM-DD). 없으면 전체")
    ap.add_argument("--db", default=str(ROOT / "data" / "kpec.sqlite"))
    ap.add_argument("--sites", default=str(ROOT / "sites.csv"))
    ap.add_argument("--out", default=str(WEB / "data"))
    ap.add_argument("--bundle", action="store_true", help="데이터 생성 후 단일 HTML 파일도 만든다")
    ap.add_argument("--bundle-only", action="store_true", help="이미 만든 docs/data 로 단일 HTML 만 만든다")
    ap.add_argument("--bundle-days", type=int, default=30, help="단일 파일에 넣을 최근 날짜 수(달력 기준, 0=전체)")
    ap.add_argument("--bundle-out", default=str(WEB / "dist" / "kpec_articles.html"))
    args = ap.parse_args()
    out = Path(args.out)
    if args.bundle_only:
        return bundle(out, Path(args.bundle_out), args.bundle_days)

    days_dir = out / "days"
    days_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(args.db)

    idx_path = out / "index.json"
    old = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {}
    day_counts = old.get("days", {}) if args.day else {}
    day_counts = {d: c for d, c in day_counts.items() if (days_dir / f"{d}.json.gz").exists()}  # prune 된 날 제외
    todo = [args.day] if args.day else [d for (d,) in db.execute(
        "SELECT DISTINCT pub_day FROM url WHERE pub_day IS NOT NULL ORDER BY pub_day")]
    for day in todo:
        c = build_day(db, day, days_dir)
        if c:
            day_counts[day] = c
        print(f"{day}: {sum(c.values()):,}건 · 매체 {len(c)}곳")
    if not args.day:  # 전체 재생성이면 DB 에 없는 날 파일은 지운다
        for f in days_dir.glob("*.json.gz"):
            if f.name[:10] not in day_counts:
                f.unlink()

    sites = all_sites(args.sites)
    last = day_counts[max(day_counts)] if day_counts else {}
    groups = [{"key": g, "label": GROUP_KO.get(g, g)} for g in GROUP_ORDER]
    extra = sorted({s.get("group") or "etc" for s in sites} - set(GROUP_ORDER))
    groups += [{"key": g, "label": "기타" if g == "etc" else g} for g in extra]
    index = {
        "generated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "schedule": SCHEDULE,
        "groups": groups,
        "sites": site_list(db, sites, last),
        "days": dict(sorted(day_counts.items())),
    }
    idx_path.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{idx_path} · 날짜 {len(day_counts)}일 · 매체 {len(index['sites'])}곳")
    if args.bundle:
        bundle(out, Path(args.bundle_out), args.bundle_days)


def bundle(data_dir, dest, n_days):
    """index.html + ExcelJS + 데이터(gzip→base64)를 한 파일로. file:// 로 열어도 동작한다."""
    index = json.loads((data_dir / "index.json").read_text(encoding="utf-8"))
    days = sorted(index["days"])
    if n_days and days:
        last = datetime.fromisoformat(days[-1])
        days = [d for d in days if (last - datetime.fromisoformat(d)).days < n_days]
    index["days"] = {d: index["days"][d] for d in days}
    emb = {"index": index,
           "days": {d: base64.b64encode((data_dir / "days" / f"{d}.json.gz").read_bytes()).decode() for d in days}}
    js = "window.KPEC_EMBED=" + json.dumps(emb, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + ";"
    lib = (WEB / "lib" / "exceljs.min.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    page = (WEB / "index.html").read_text(encoding="utf-8")
    tag = '<script src="lib/exceljs.min.js"></script>'
    assert "<!--EMBED-->" in page and tag in page
    page = page.replace("<!--EMBED-->", f"<script>{js}</script>", 1).replace(tag, f"<script>{lib}</script>", 1)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(page, encoding="utf-8")
    print(f"{dest} · {len(days)}일({days[0] if days else '-'} ~ {days[-1] if days else '-'}) · "
          f"{dest.stat().st_size / 1e6:.1f}MB")


if __name__ == "__main__":
    main()
