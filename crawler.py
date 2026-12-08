#!/usr/bin/env python3
"""신문윤리위원회 서약사 — 하루 동안 웹에 게시된 기사 URL 전수 수집기.

언론사가 골라 보내는 RSS 대신, 각 사이트가 웹에 게시한 '전체기사 목록'을 대상 날짜가 끝날 때까지
넘겨 모든 기사 URL을 모은다. 기사 ID가 순번인 매체는 그날의 ID 구간을 전부 확인한다.
사이트맵은 대조용 보조 경로로만 쓴다. 날짜는 기사 페이지·목록에 표시된 게시일로 판정한다.

사용법
  python crawler.py probe                       # 매체별 전체기사 목록·페이지 규칙 자동 탐지(주 1회)
  python crawler.py crawl                       # 어제(KST) 게시 기사 전수 수집 (매일 아침 1회)
  python crawler.py crawl --day 2026-11-21      # 특정 날짜 (당일 밤에 돌리면 그때까지 게시분)
  python crawler.py crawl --only kado.net,hani.co.kr --fetch   # 원본 HTML·본문까지 저장
  python crawler.py status [--day YYYY-MM-DD]   # 매체별 건수·경로별 건수·사이트맵에만 있던 건수
  python crawler.py titles [--day YYYY-MM-DD]   # 제목이 빈 URL 은 기사 페이지를 열어 제목 보완
  python crawler.py export [--day YYYY-MM-DD] [--format csv|jsonl|json|xlsx]
  python crawler.py prune [--keep-days 30]      # 보관 기간 지난 날짜의 DB 행·파일 삭제

발견 경로 (probe 가 판별, 가능한 것은 모두 병행하고 합집합을 낸다)
  listing  웹의 전체기사 목록. 엔디소프트 계열은 고정 경로, 그 외는 자동 탐지 또는 sites.csv start 열
  idscan   순번 ID 매체: 이진 탐색으로 그날의 첫·끝 ID를 찾아 구간 전체를 확인
  sitemap  대조용. 목록에 없던 기사가 사이트맵에만 있으면 status 에 따로 집계
  home     위가 모두 없을 때 첫 화면·섹션 링크 (전수 아님, status 에 '부분'으로 표시)
"""
import argparse
import asyncio
import csv
import gzip
import hashlib
import html as htmllib
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib import robotparser
from urllib.parse import parse_qsl, urldefrag, urlencode, urljoin, urlparse

import httpx
from lxml import etree

KST = timezone(timedelta(hours=9))
DEBUG = bool(__import__("os").environ.get("KPEC_DEBUG"))
# 헤더는 ASCII만 가능. 운영 시 기관 연락처를 덧붙일 것.
UA = "KPEC-Monitor/0.3 (press-ethics review; +https://www.ikpec.or.kr)"
ROOT = Path(__file__).resolve().parent
NDS_RE = re.compile(r"articleView\.html\?idxno=(\d+)")
ARTICLE_HINT = re.compile(
    r"(idxno=\d+|/article/|/articles/|/view/|/arti/|/news/.*\d{5,}|\d{8,}|/20\d\d/\d\d/\d\d/\w|"
    r"(?-i:/(?=[A-Z0-9]*\d)[A-Z0-9]{20,}/?$)|/\d{5,}(?:[/.?]|$)|"
    r"[?&](no|id|idx|uid|aid|seq|newsid|artid|ncd|code|key)=\w*\d{4,})", re.I)
LIST_PAGE = re.compile(r"((?:^|/)[\w-]*list[\w-]*\.(?:asp|php|html?|jsp)|section\.php|/article/list(?:/|$)|/newsList(?:/|$)|/section/\d+(?:\?|$)|/news/List\?)", re.I)
SKIP_HINT = re.compile(r"(login|member|subscribe|/tag/|/search|/rss|/ad_|ad_?view|adlink|banner|"
                       r"\.(jpe?g|png|gif|webp|svg|ico|pdf|zip|hwp|mp[34]|css|js|json|woff2?)(\?|$))", re.I)
SITEMAP_GUESS = ["/sitemap.xml", "/news-sitemap.xml", "/sitemap_news.xml",
                 "/sitemap-news.xml", "/sitemap/news.xml", "/sitemap_index.xml"]
ID_RE = re.compile(r"(?<![\d])(\d{4,12})(?![\d])")
# 전체기사 목록 탐지
LIST_TEXT = re.compile(r"(전체\s*기사|전체\s*뉴스|기사\s*전체|뉴스\s*전체|최신\s*기사|최신\s*뉴스|실시간\s*뉴스|"
                       r"실시간\s*기사|전체\s*보기|^전체$|^최신$|^실시간$|^속보$|all\s*news|latest\s*news|^latest$)", re.I)
LIST_HREF = re.compile(r"(articlelist|all-?news|allarticle|/all(?:/|\?|$)|latest|realtime|recent|"
                       r"newslist|news_list|flash|sokbo)", re.I)
LIST_GUESS = ["/news/list.php", "/list.php", "/news/list", "/latest", "/news/latest", "/realtime",
              "/news/realtime", "/all", "/news/all", "/all-news", "/allnews", "/allArticle", "/article/list",
              "/news/article_list_all.html", "/news/newsList.php", "/newsflash", "/news"]
PAGE_KEYS = ["page", "p", "pg", "pageNo", "page_no", "cpage", "pageIndex", "curPage", "nPage"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile(domain TEXT PRIMARY KEY, data TEXT, probed_at TEXT);
CREATE TABLE IF NOT EXISTS url(
  url TEXT PRIMARY KEY, domain TEXT, site TEXT, title TEXT, published TEXT, pub_day TEXT,
  sources TEXT, date_from TEXT, first_seen TEXT);
CREATE INDEX IF NOT EXISTS ix_url_day ON url(pub_day, domain);
CREATE INDEX IF NOT EXISTS ix_url_dom ON url(domain);
CREATE TABLE IF NOT EXISTS article(
  url TEXT PRIMARY KEY, domain TEXT, title TEXT, author TEXT, published TEXT,
  text TEXT, text_hash TEXT, raw_path TEXT, status TEXT, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS idstate(domain TEXT, day TEXT, first_id INT, last_id INT,
  PRIMARY KEY(domain, day));
CREATE TABLE IF NOT EXISTS runlog(run_at TEXT, day TEXT, domain TEXT, site TEXT, found INT,
  kept INT, resolved INT, gaps INT, note TEXT);
"""


# ---------------------------------------------------------------- 공통 도구
def now():
    return datetime.now(KST)


def kst(d):
    return d.astimezone(KST) if d.tzinfo else d.replace(tzinfo=KST)


def pdate(s):
    """날짜 문자열 → KST datetime (실패 시 None)."""
    if not s:
        return None
    s = s.strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            d = parsedate_to_datetime(s)
        except Exception:
            m = re.match(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})(?:\D+(\d{1,2}):(\d{2}))?", s)
            if not m:
                return None
            try:
                d = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 0), int(m[5] or 0))
            except ValueError:
                return None
    return kst(d)


def decode(resp):
    b = resp.content
    try:  # 실제 UTF-8 이면 그대로(메타에 euc-kr 이라 잘못 적은 사이트가 있다). EUC-KR 본문은 엄격한 UTF-8 해독에 실패한다
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb"charset=[\"']?([\w-]+)", b[:4000], re.I)
    enc = (m.group(1).decode("ascii", "ignore") if m else None) or resp.encoding or "utf-8"
    try:
        return b.decode(enc, errors="replace")
    except LookupError:
        return b.decode("utf-8", errors="replace")


def norm_url(u):
    u = urldefrag(u.strip().replace("&amp;", "&"))[0]
    u = re.sub(r"([?&])(utm_[^&]+|fbclid=[^&]+)&?", r"\1", u)
    u = re.sub(r"(?<=[?&])[\w.-]+=(?:&|$)", "", u)  # 빈 파라미터(&search=) 제거
    if re.search(r"/[A-Z]{0,4}\d{6,}[^/?]*\?", u):  # 경로에 기사 ID가 있으면 추적용 쿼리(?section=…, ?trc=…)는 버린다
        u = re.sub(r"([?&])(section|from|ref|rc|input|site|cid|type|trc|dtypecode|OutUrl|gclid|ref_src|t)=[^&]*", r"\1", u)
        u = re.sub(r"&{2,}", "&", u).replace("?&", "?")
    return u.rstrip("?&")


def host_of(u):
    return urlparse(u).netloc.lower().split(":")[0].removeprefix("www.")


def same_site(url, base_host):
    h, b = host_of(url), base_host.lower().removeprefix("www.")
    return h == b or h.endswith("." + b)  # view.asiae.co.kr ⊂ asiae.co.kr


def is_article(u, info=None):
    p = urlparse(u)
    if p.path in ("", "/") and not p.query:
        return False
    if SKIP_HINT.search(u) or LIST_PAGE.search(p.path):
        return False
    if info and info.get("news"):  # 뉴스 사이트맵 항목: ID·슬러그 형태만 있으면 기사로 본다
        return bool(re.search(r"\d{5,}|[\w-]{16,}", p.path + p.query))
    return bool(ARTICLE_HINT.search(u))


URL_DATE = [re.compile(r"/(20\d\d)/([01]\d)/([0-3]\d)(?:/|$)"),
            re.compile(r"(?<![\d])(20\d\d)([01]\d)([0-3]\d)(?=\d{0,12}(?:\D|$))")]


def url_date(u):
    """URL에 박힌 날짜(/2026/11/21/, 20261121…) → date. 없으면 None."""
    for rx in URL_DATE:
        for m in rx.finditer(u):
            try:
                d = date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                continue
            if date(2000, 1, 1) <= d <= now().date() + timedelta(days=1):
                return d
    # 광주일보·광남일보·전남매일 계열: aid=1795234980805568006 의 앞 10자리가 유닉스 시각
    m = re.search(r"(?:[?&]aid=|\.(?:kr|com)/)(1[6-9]\d{8})\d{6,9}(?:&|$|[/?#])", u)
    if m:
        d = datetime.fromtimestamp(int(m[1]), KST).date()
        if date(2020, 1, 1) <= d <= now().date() + timedelta(days=1):
            return d
    return None


def url_template(u):
    """기사 URL → 숫자 ID 자리를 {N}으로 바꾼 틀. ID가 하나일 때만."""
    p = urlparse(u)
    tail = p.path + ("?" + p.query if p.query else "")
    ids = ID_RE.findall(tail)
    if len(ids) != 1:
        return None, None
    return f"{p.scheme}://{p.netloc}" + ID_RE.sub("{N}", tail), int(ids[0])


def page_links(html, page_url):
    out = []
    for href in re.findall(r"href=[\"']([^\"'#]+)[\"']", html):
        if href.startswith(("javascript:", "mailto:", "tel:")):
            continue
        out.append(urljoin(page_url, href.replace("&amp;", "&")))
    return out


def anchors(html, base):
    for href, txt in re.findall(r"<a\s[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.S | re.I):
        if href.startswith(("javascript:", "mailto:", "tel:")):
            continue
        yield urljoin(base, href.replace("&amp;", "&")), re.sub(r"<[^>]+>|\s+", " ", txt).strip()


def articles_on(html, page_url, host):
    return [u for u, _, _ in list_items(html, page_url, host, now().date())]


# ---------------------------------------------------------------- 날짜 판정
def _metas(h):
    for tag in re.findall(r"<meta\s[^>]*>", h[:200000], re.I):
        # 여는 따옴표와 같은 따옴표로 닫는다: content="LG전자, '악시움'…" 이 작은따옴표에서 잘리던 문제 수정
        a = {k.lower(): v1 or v2 for k, v1, v2 in
             re.findall(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", tag)}
        yield (a.get("property") or a.get("name") or a.get("itemprop") or "").lower(), a.get("content")


META_KEYS = ("article:published_time", "og:article:published_time", "datepublished", "pubdate",
             "publishdate", "publish_date", "article.published", "dc.date.issued", "dc.date",
             "og:regdate", "article:published")
KOR_LABEL = re.compile(
    r"(?:입력|등록|기사\s*입력|최초\s*입력|게재|발행|승인|작성|송고|글쓴날|Posted|Published)\s*(?:일시|일자|시간)?\s*[:：]?"
    r"\s*(?:<[^>]+>\s*){0,3}(20\d\d|\[\d\d)\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})"
    r"(?:\D{1,8}(\d{1,2}):(\d{2}))?", re.I)


def article_date(h):
    """기사 페이지가 표시하는 게시 시각. meta → JSON-LD → '입력 2026.11.21' → <time>."""
    for k, v in _metas(h):
        if k in META_KEYS and v and (d := pdate(v)):
            return d
    m = re.search(r"\"datePublished\"\s*:\s*\"([^\"]+)\"", h)
    if m and (d := pdate(m.group(1))):
        return d
    for m in KOR_LABEL.finditer(h):  # 하단의 '등록일자 : 2014년 3월 3일'(정기간행물 등록) 같은 오래된 날짜는 건너뛴다
        try:
            y = int(m[1].lstrip("[")) + (2000 if m[1].startswith("[") else 0)  # '글쓴날 : [26-11-20 16:46]'
            d = datetime(y, int(m[2]), int(m[3]), int(m[4] or 0), int(m[5] or 0), tzinfo=KST)
        except ValueError:
            continue
        if re.search(r"today|오늘", m.group(0), re.I):  # 머리의 '오늘 날짜' 위젯
            continue
        if now() - timedelta(days=3 * 365) < d < now() + timedelta(days=1):
            return d
    m = re.search(r"<time[^>]+datetime=[\"']([^\"']+)", h, re.I)
    if m and (d := pdate(m.group(1))):
        return d
    # 마지막 수단: 표시 없이 기자명 바로 뒤에 '2026.11.19 13:02:05' 만 적는 사이트(기자협회보 등)
    m = re.search(r"기자\s*(?:<[^>]+>\s*|[\w.@-]+\s*){0,8}?(20\d\d)[.-](\d\d)[.-](\d\d)\s+(\d\d):(\d\d)", h)
    if m:
        try:
            return datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), tzinfo=KST)
        except ValueError:
            pass
    return None


def page_title(h):
    for k, v in _metas(h):
        if k == "og:title" and v:
            return v.strip()
    m = re.search(r"<title[^>]*>(.*?)</title>", h, re.S | re.I)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else None


CTX_FULL = re.compile(r"(20\d\d)\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})(\s*일?\s*(?:까지|부터|~)|\s+\d{1,2}:\d{2})?")


def ctx_full_date(seg):
    """목록 항목 주변 글에서 표시일을 고른다. 요약문 속 날짜('2027년 1월 31일까지', '지난 2026년 11월 5일')를
    표시일로 오인해 기사를 열어 보지도 않고 버리던 문제(대전일보 12/1) 수정:
    미래 날짜·'까지/부터' 날짜는 버리고, 시각이 붙은 날짜(2026.12.01 10:04)를 우선하며,
    시각 없는 날짜가 여럿이면 판단을 미룬다(→ 기사 페이지로 확인)."""
    timed, plain = [], set()
    for m in CTX_FULL.finditer(seg):
        tail = m[4] or ""
        if tail and ":" not in tail:  # 기간 표현
            continue
        try:
            d = date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            continue
        if d > now().date() + timedelta(days=1):
            continue
        (timed.append(d) if ":" in tail else plain.add(d))
    if timed:
        return timed[0]
    return plain.pop() if len(plain) == 1 else None
CTX_MD = re.compile(r"(?<![\d.])(\d{1,2})[-./](\d{1,2})\s+(\d{1,2}):(\d{2})")
CTX_REL = re.compile(r"(\d+)\s*(분|시간)\s*전")


# HTML 링크 + JSON API 응답 속 URL 필드("url":"https:\/\/...")
LINK_RE = re.compile(r"href=[\"']([^\"'#]+)[\"']|\"(?:url|link|href|linkUrl|articleUrl|share_url|canonical_url|website_url)\"\s*:\s*\"([^\"]+)\"",
                     re.I)


def fill(tpl, p):
    """{page} → p, {page:STEP:BASE} → BASE + (p-1)*STEP (오프셋형 목록: 동아 p=1,21,41…)."""
    tpl = re.sub(r"\{page:(\d+):(\d+)\}", lambda m: str(int(m[2]) + (p - 1) * int(m[1])), tpl)
    return tpl.replace("{page}", str(p))


def list_items(html, page_url, host, ref_day):
    """목록 페이지 → [(url, 목록에 표시된 날짜 또는 None, 연도까지 있는지)], 게시 순서대로."""
    hits = []
    if not same_site(page_url, host) or re.match(r"(rest|api)\d*\.", urlparse(page_url).netloc):
        page_url = f"https://{host}/"  # rest.news1.kr 같은 API 응답의 상대 경로는 기사 사이트 기준
    for m in LINK_RE.finditer(html):
        href = (m.group(1) or m.group(2)).replace("\\/", "/")
        if href.startswith(("javascript:", "mailto:")):
            continue
        u = norm_url(urljoin(page_url, href.replace("&amp;", "&")))
        if same_site(u, host) and is_article(u):
            hits.append((u, m.end()))
    out, seen = [], {}
    for k, (u, pos) in enumerate(hits):
        nxt = next((p for v, p in hits[k + 1:] if v != u), pos + 600)
        seg = re.sub(r"<[^>]+>", " ", html[pos:min(nxt, pos + 600)])
        d, full = None, False
        if CTX_FULL.search(seg):
            if d := ctx_full_date(seg):
                full = True
        elif m := CTX_MD.search(seg):
            try:
                d = date(ref_day.year, int(m[1]), int(m[2]))
                if d > ref_day + timedelta(days=1):
                    d = date(ref_day.year - 1, int(m[1]), int(m[2]))
                full = abs((d - ref_day).days) <= 7  # 연도 없는 표시는 가까운 날짜일 때만 신뢰
            except ValueError:
                pass
        elif m := CTX_REL.search(seg):
            d, full = (now() - timedelta(minutes=int(m[1]) * (60 if m[2] == "시간" else 1))).date(), True
        if u in seen:
            if d and not out[seen[u]][1]:
                out[seen[u]] = (u, d, full)
            continue
        seen[u] = len(out)
        out.append((u, d, full))
    return out


# ---------------------------------------------------------------- HTTP
def tls_context():
    """기본 신뢰 저장소 + certs/intermediates.pem.
    중간 인증서를 빠뜨린 서버(경남도민일보 등)를 위해 공개 CA의 중간 인증서만 보탠다. 검증은 끄지 않는다."""
    import ssl
    import certifi
    ctx = ssl.create_default_context(cafile=certifi.where())
    extra = ROOT / "certs" / "intermediates.pem"
    if extra.exists():
        ctx.load_verify_locations(str(extra))
    return ctx


class Fetcher:
    """도메인별 요청 간격과 robots.txt 를 지키는 HTTP 클라이언트.

    impersonate=True 이면 403/429/503·연결 오류 때 curl_cffi(브라우저 TLS 지문)로 한 번 더 시도한다.
    UA 는 그대로 정직하게 보낸다.
    """

    def __init__(self, delay=1.0, timeout=20, respect_robots=True, impersonate=False):
        self.delay, self.respect = delay, respect_robots
        self.client = httpx.AsyncClient(
            # Accept 를 text/html 로 보내야 1쪽 캐시 대신 요청한 쪽을 주는 CMS가 있다(엔디소프트)
            headers={"User-Agent": UA, "Accept-Language": "ko,en;q=0.5",
                     "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
            follow_redirects=True, timeout=timeout, verify=tls_context(),
            limits=httpx.Limits(max_connections=80, max_keepalive_connections=40))
        self.cffi = None
        if impersonate:
            from curl_cffi.requests import AsyncSession
            self.cffi = AsyncSession(impersonate="chrome", timeout=timeout, headers={"User-Agent": UA})
        self.locks, self.last, self.robots, self.ips = {}, {}, {}, {}
        self.count = 0

    async def _key(self, host):
        """요청 간격은 서버 IP 단위로 지킨다(한 서버에 여러 매체가 올라간 공유 호스팅 보호)."""
        if host not in self.ips:
            try:
                info = await asyncio.get_running_loop().getaddrinfo(host.split(":")[0], 443)
                self.ips[host] = info[0][4][0]
            except Exception:
                self.ips[host] = host
        return self.ips[host]

    async def _raw(self, url, data=None):
        host = await self._key(urlparse(url).netloc)
        lock = self.locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self.delay - (time.monotonic() - self.last.get(host, 0))
            if wait > 0:
                await asyncio.sleep(wait)
            self.count += 1
            try:
                r = await (self.client.post(url, data=data) if data is not None else self.client.get(url))
            except Exception:
                r = None
            if self.cffi and data is None and (r is None or r.status_code in (403, 429, 503)):
                try:
                    r = _CffiResp(await self.cffi.get(url, allow_redirects=True))
                except Exception:
                    pass
            self.last[host] = time.monotonic()
            return r

    async def robots_for(self, url):
        p = urlparse(url)
        key = f"{p.scheme}://{p.netloc}"
        if key not in self.robots:
            rp = robotparser.RobotFileParser()
            r = await self._raw(key + "/robots.txt")
            text = r.text if r is not None and r.status_code == 200 else ""
            if "<html" in text[:300].lower():
                text = ""
            rp.parse(text.splitlines())
            self.robots[key] = (rp, text)
        return self.robots[key]

    async def allowed(self, url):
        if not self.respect:
            return True
        rp, _ = await self.robots_for(url)
        return rp.can_fetch(UA, url)

    async def get(self, url):
        if not await self.allowed(url):
            return None
        return await self._raw(url, None)

    async def post(self, url, data):
        """목록이 POST 로만 넘어가는 사이트(부산일보 frontPaging.php)용. robots·간격 규칙은 같다."""
        if not await self.allowed(url):
            return None
        return await self._raw(url, data)

    async def close(self):
        await self.client.aclose()
        if self.cffi:
            await self.cffi.close()


class _CffiResp:
    def __init__(self, r):
        self.status_code, self.content, self.url = r.status_code, r.content, r.url
        self.encoding, self.text = r.encoding, r.text


class Resolver:
    """기사 페이지를 열어 게시일·제목을 읽는다(요청은 URL당 1회, 결과 캐시)."""

    def __init__(self, f, home_title=None, raw_dir=None, dom=None):
        self.f, self.home_title, self.raw_dir, self.dom = f, home_title, raw_dir, dom
        self.cache, self.n = {}, 0

    async def __call__(self, url):
        if url in self.cache:
            return self.cache[url]
        self.n += 1
        r = await self.f.get(url)
        res = (None, None, False)
        if r is not None and r.status_code == 200 and len(r.content) > 2000:
            h = decode(r)
            title = page_title(h)
            if title and title != self.home_title:
                res = (article_date(h), title, True)
                if self.raw_dir is not None:
                    path = self.raw_dir / self.dom / now().strftime("%Y%m%d")
                    path.mkdir(parents=True, exist_ok=True)
                    (path / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".html.gz")).write_bytes(
                        gzip.compress(r.content))
        self.cache[url] = res
        return res


# ---------------------------------------------------------------- 사이트맵(대조용)
def parse_xml(content):
    if content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except OSError:
            return None
    content = content.lstrip()
    if not content.startswith(b"<"):
        return None
    try:
        return etree.fromstring(content, parser=etree.XMLParser(
            recover=True, huge_tree=True, resolve_entities=False, no_network=True))
    except Exception:
        return None


def lname(el):
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def parse_sitemap(content):
    """→ (종류 'sitemapindex'|'urlset'|'', [{loc, date, title, news}]). 하위가 RSS여도 urlset 으로."""
    root = parse_xml(content)
    if root is None:
        return "", []
    kind, out = lname(root), []
    if kind in ("sitemapindex", "urlset"):
        for el in root:
            d = {"loc": None, "date": None, "title": None, "news": False, "lastmod": False}
            for c in el.iter():
                n, t = lname(c), (c.text or "").strip()
                if n == "loc" and d["loc"] is None:
                    d["loc"] = t
                elif n == "news":
                    d["news"] = True
                elif n == "publication_date" and t:
                    d["date"], d["lastmod"] = t, False
                elif n == "lastmod" and t and not d["date"]:
                    d["date"], d["lastmod"] = t, True
                elif n == "title" and t:
                    d["title"] = t
            if d["loc"]:
                out.append(d)
        return kind, out
    for it in root.iter():  # RSS/Atom (news1 사이트맵 인덱스 하위)
        if lname(it) not in ("item", "entry"):
            continue
        d = {"loc": None, "date": None, "title": None, "news": False, "lastmod": False}
        for c in it:
            n = lname(c)
            if n == "link":
                d["loc"] = (c.text or "").strip() or c.get("href")
            elif n in ("pubDate", "published", "date") and not d["date"]:
                d["date"] = c.text
            elif n == "title":
                d["title"] = (c.text or "").strip()
        if d["loc"]:
            out.append(d)
    return ("urlset" if out else ""), out


OLD_YEAR = re.compile(r"(?<!\d)(20[0-2]\d)(?!\d)")


def stale(loc, day):
    ys = [int(y) for y in OLD_YEAR.findall(loc)]
    return bool(ys) and max(ys) < day.year


async def discover_sitemap(f, sitemaps, day, cap=30000):
    """대상 날짜 전후 항목. lastmod 는 수정일일 수 있어 날짜 힌트로만 쓴다."""
    lo = datetime(day.year, day.month, day.day, tzinfo=KST) - timedelta(days=1)
    found, queue, seen = {}, list(sitemaps), set()
    while queue and len(seen) < 40:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        r = await f.get(sm)
        if r is None or r.status_code != 200:
            continue
        kind, items = parse_sitemap(r.content)
        if kind == "sitemapindex":
            fresh = []
            for it in items:
                dt = pdate(it["date"])
                if (dt is not None and dt < lo) or (dt is None and stale(it["loc"], day)):
                    continue
                low = it["loc"].lower()
                if not any(k in low for k in ("image", "photo", "video", "graphic", "section", "tag")):
                    fresh.append((0 if ("news" in low or "latest" in low) else 1, it["loc"]))
            queue.extend(loc for _, loc in sorted(fresh)[:30])
        elif kind == "urlset":
            for it in items:
                dt = pdate(it["date"])
                if (dt and dt >= lo) or (dt is None and it["news"]):
                    trusted = dt is not None and not it["lastmod"]
                    found[it["loc"]] = {"date": dt.date() if trusted else None,
                                        "hint": dt.date() if dt else None,
                                        "title": it["title"], "news": it["news"]}
                    if len(found) >= cap:
                        return found
    return found


# ---------------------------------------------------------------- 전체기사 목록
def page_template_from_links(html, base):
    """목록 페이지의 '2' 페이지 링크 → {page} 템플릿."""
    keys = {k.lower() for k in PAGE_KEYS}
    for u, t in anchors(html, base):
        p = urlparse(u)
        q = parse_qsl(p.query, keep_blank_values=True)
        for i, (k, v) in enumerate(q):
            if k.lower() in keys and v == "2":
                q[i] = (k, "{page}")
                return f"{p.scheme}://{p.netloc}{p.path}?" + urlencode(q, safe="{}")
        m = re.search(r"/(page/)?2/?$", p.path)
        if m and t == "2":
            return f"{p.scheme}://{p.netloc}" + p.path[:m.start()] + "/" + (m.group(1) or "") + "{page}"
    return None


def with_page(url, key, n):
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != key] + [(key, str(n))]
    return f"{p.scheme}://{p.netloc}{p.path}?" + urlencode(q)


async def check_template(f, tpl, page1, host):
    """2페이지가 1페이지와 다른 기사 8건 이상을 보여 주면 유효한 페이지 규칙."""
    r = await f.get(fill(tpl, 2))
    if r is None or r.status_code != 200:
        return False
    return len(set(articles_on(decode(r), str(r.url), host)) - set(page1)) >= 8


async def page_rule(f, ru, h, arts, host):
    """목록 1쪽 → {page} 규칙. 페이지 링크 → 흔한 파라미터 대입 → /2 순으로 시도."""
    ru = re.sub(r"(?<=[?&])[\w-]+=today(&|$)", "", ru).rstrip("?&")  # newsis ?day=today
    tpl = page_template_from_links(h, ru)
    if tpl:
        tpl = re.sub(r"(?<=[?&])[\w-]+=today(&|$)", "", tpl).rstrip("?&")
    if tpl and await check_template(f, tpl, arts, host):
        return tpl, "link"
    for key in PAGE_KEYS[:5]:
        tpl = with_page(ru, key, 1).replace(f"{key}=1", f"{key}={{page}}")
        if await check_template(f, tpl, arts, host):
            return tpl, "blind"
    tpl = ru.rstrip("/") + "/{page}"
    if await check_template(f, tpl, arts, host):
        return tpl, "blind"
    return None, None


async def find_listing(f, base, host, home_html, home_url, ndsoft, resolve):
    """전체기사 목록 찾기. 전체 목록은 모든 섹션의 합집합이라 시간당 게시 건수가 가장 많다 →
    후보 목록 1쪽의 60% 지점 기사 게시 시각으로 '건수/경과시간'을 재서 가장 높은 것을 고른다."""
    if ndsoft:
        return {"tpl": base + "/news/articleList.html?page={page}&view_type=sm", "how": "ndsoft"}
    cands = []
    for u, t in anchors(home_html, home_url):
        if same_site(u, host) and not is_article(norm_url(u)) and (LIST_TEXT.search(t) or LIST_HREF.search(u)):
            # 0: '전체기사·최신기사' 같은 강한 단서, 1: URL 단서, 2: 섹션마다 붙는 단순 '전체'
            rank = 2 if re.fullmatch(r"전체(보기)?", t) else (0 if LIST_TEXT.search(t) else 1)
            cands.append((rank, u))
    cands = list(dict.fromkeys(u for _, u in sorted(cands, key=lambda x: x[0])))[:25] + \
        [base + g for g in LIST_GUESS]
    pages = {}
    for cu in dict.fromkeys(cands):
        r = await f.get(cu)
        if r is None or r.status_code != 200 or str(r.url) in pages:
            continue
        h, ru = decode(r), str(r.url)
        arts = articles_on(h, ru, host)
        if len(arts) >= 10:
            pages[ru] = (h, arts)
    best, t_now = None, now()
    for ru, (h, arts) in pages.items():
        dt, _, ok = await resolve(arts[int(len(arts) * 0.6)])
        if not ok or dt is None:
            continue
        hours = max((t_now - dt).total_seconds() / 3600, 0.25)
        rate = len(arts) * 0.6 / hours
        if best is None or rate > best[0]:
            best = (rate, ru, h, arts)
    if best:
        rate, ru, h, arts = best
        tpl, how = await page_rule(f, ru, h, arts, host)
        return {"tpl": tpl, "how": how or "single", "first": ru, "rate": round(rate, 1)}
    return None


MORE_BTN = re.compile(r"^\s*(\+\s*)?(기사\s*)?(더\s*보기|더보기|more|load\s*more)\s*(\+|›|>)?\s*$", re.I)


class Browser:
    """Playwright(Chromium) — 정적 HTML로 넘길 수 없는 '더보기'형 목록용. 필요할 때만 띄운다."""

    def __init__(self):
        self.pw = self.browser = self.ctx = None
        self.sem = asyncio.Semaphore(3)

    async def context(self):
        if self.ctx is None:
            from playwright.async_api import async_playwright
            self.pw = await async_playwright().start()
            self.browser = await self.pw.chromium.launch()
            self.ctx = await self.browser.new_context(user_agent=UA, locale="ko-KR")

            async def route(r):  # 이미지·영상·글꼴은 받지 않는다. 광고 스크립트는 막지 않는다
                # (매일경제는 광고 스크립트가 심는 쿠키가 없으면 '더보기' 목록 호출이 404)
                if r.request.resource_type in ("image", "media", "font"):
                    await r.abort()
                else:
                    await r.continue_()
            await self.ctx.route("**/*", route)
        return self.ctx

    async def close(self):
        if self.browser:
            await self.browser.close()
            await self.pw.stop()


CLICK_MORE_JS = """() => {
  const re = /(더\\s*보기|more|load\\s*more|다음\\s*기사)/i;
  const tagged = document.querySelector('[data-btn-more]');  // 매일경제 등: 더보기 버튼을 data 속성으로 표시
  if (tagged && tagged.getBoundingClientRect().width > 0) { tagged.scrollIntoView(); tagged.click(); return 'data-btn-more'; }
  const els = [...document.querySelectorAll('button, a, [role=button], .more, .btn_more, .btn-more')];
  for (const e of els) {
    const t = (e.innerText || e.getAttribute('aria-label') || '').trim();
    const r = e.getBoundingClientRect();
    if (t.length && t.length <= 16 && re.test(t) && r.width > 0 && r.height > 0) {
      const href = e.getAttribute('href') || '';
      if (href && !href.startsWith('#') && !href.startsWith('javascript')) continue;  // 다른 페이지로 가는 링크 제외
      e.scrollIntoView(); e.click(); return t;
    }
  }
  return null;
}"""
# 더보기가 없으면 페이지 번호 n 을 누른다(javascript:goPage(n) 형 포함). 페이지 이동이 일어나도 된다.
CLICK_PAGE_JS = """(n) => {
  const els = [...document.querySelectorAll('[class*=pag] a, [class*=pag] button, [id*=pag] a, .paging a, .page a, nav a')];
  for (const e of els) {
    if ((e.innerText || '').trim() === String(n)) { e.scrollIntoView(); e.click(); return true; }
  }
  // 번호 묶음(1~5) 밖이면 '다음' 묶음 버튼
  for (const e of els) {
    const t = (e.innerText || e.getAttribute('aria-label') || e.getAttribute('title') || '').trim();
    const c = (e.className || '').toString();
    if (/^(다음|다음\\s*페이지.*|next|›|>|»)$/i.test(t) || /(^|[\\s_-])next/i.test(c)) {
      if (/disabled/.test(c)) continue;
      e.scrollIntoView(); e.click(); return true;
    }
  }
  return false;
}"""


async def crawl_render(f, browser, url, host, day, max_clicks, resolve):
    """브라우저로 목록을 열고 '더보기'(없으면 스크롤)를 눌러 펼친다.
    클릭 뒤 새로 붙은 기사 대부분이 대상 날짜보다 오래되면 멈춘다(사이드바는 처음부터 있어 판단에서 빠진다)."""
    found = {}
    if not await f.allowed(url):
        return found
    async with browser.sem:
        ctx = await browser.context()
        pg = await ctx.new_page()
        try:
            await pg.goto(url, wait_until="domcontentloaded", timeout=45000)
            await pg.wait_for_timeout(2500)
            stall, page_no = 0, 1
            for it in range(max_clicks + 1):
                try:
                    html = await pg.content()
                except Exception:  # 페이지 이동 중
                    await pg.wait_for_timeout(1500)
                    html = await pg.content()
                items = list_items(html, pg.url, host, day)
                new = [(u, d, full) for u, d, full in items if u not in found]
                for u, d, full in new:
                    ud = url_date(u)
                    found[u] = {"date": ud or (d if full else None), "hint": ud or d}
                stall = 0 if new else stall + 1
                if DEBUG:
                    print(f"  [render] {host} it={it} page={page_no} items={len(items)} new={len(new)} "
                          f"hints={Counter(str(found[u]['hint']) for u, _, _ in new).most_common(3)}", flush=True)
                if stall >= 3:
                    break
                if new:
                    dated = [found[u]["hint"] for u, _, _ in new if found[u]["hint"]]
                    if not dated:  # 표시 날짜가 없으면 새로 붙은 끝쪽 기사를 열어 확인
                        dt, _, ok = await resolve(new[-1][0])
                        if ok and dt:
                            found[new[-1][0]]["date"] = found[new[-1][0]]["hint"] = dt.date()
                            dated = [dt.date()]
                    if it > 0 and dated and sum(d < day for d in dated) > len(dated) // 2:
                        break
                await asyncio.sleep(f.delay)
                if not await pg.evaluate(CLICK_MORE_JS):
                    try:
                        paged = await pg.evaluate(CLICK_PAGE_JS, page_no + 1)
                    except Exception:
                        paged = False
                    if paged:
                        page_no += 1
                        await pg.wait_for_load_state("domcontentloaded")
                    else:  # 무한 스크롤형: 끝까지 내렸다가 조금 올려 다시 내려야 감지하는 사이트가 있다
                        await pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        await pg.wait_for_timeout(600)
                        await pg.mouse.wheel(0, -800)
                        await pg.wait_for_timeout(300)
                        await pg.mouse.wheel(0, 40000)
                await pg.wait_for_timeout(1800)
        except Exception as e:
            if DEBUG:
                print(f"  [render] {host} 오류 {type(e).__name__}: {e}", flush=True)
        finally:
            await pg.close()
    return found


async def crawl_listing(f, tpl, host, day, max_pages, resolve, pubtime=False):
    """전체기사 목록을 대상 날짜보다 오래된 기사가 나올 때까지 넘긴다.

    → {url: {"date": 확정 날짜 또는 None, "hint": 목록 표시 날짜}}
    """
    found = {}
    js = None  # 'URL @js:정규식=>기사URL틀' — 링크가 onclick="View('123')" 처럼 스크립트에만 있는 목록
    post = None  # 'URL @post:a=1&page={page}' — 쪽 넘김이 POST 폼 전송인 목록
    attr = None  # 'URL @attr:data-id=>/news/news.php?number={1}' — 링크가 data-* 속성에만 있는 목록
    if " @attr:" in tpl:
        tpl, rule = tpl.split(" @attr:", 1)
        name, art = rule.split("=>", 1)
        attr = (re.compile(re.escape(name.strip()) + r"\s*[=:]\s*[\"']([^\"']+)[\"']"), art.strip())
    if " @post:" in tpl:
        tpl, post = tpl.split(" @post:", 1)
        if " @js:" in post:  # 'URL @post:… @js:…' 순서도 허용
            post, rule = post.split(" @js:", 1)
            tpl += " @js:" + rule
    if " @js:" in tpl:
        tpl, rule = tpl.split(" @js:", 1)
        rx, art = rule.split("=>", 1)
        # href="javascript:View('1')" · onclick="View('1')" 속성 통째로 href="기사URL" 로 바꾼다
        js = (re.compile(r"(?:href|onclick)\s*=\s*([\"'])\s*(?:javascript:\s*)?" + rx + r"[^<>]*?\1", re.I), art)
    pages = range(1, max_pages + 1) if "{page" in tpl + (post or "") else [1]
    thin = 0
    for p in pages:
        if post is not None:
            r = await f.post(fill(tpl, p), dict(parse_qsl(fill(post, p), keep_blank_values=True)))
        else:
            r = await f.get(fill(tpl, p))
        if r is None or r.status_code != 200:
            break
        html = decode(r)
        if attr:
            html = attr[0].sub(lambda m: f'href="{attr[1].replace("{1}", m[1])}"', html)
        if js:  # 스크립트 호출 자리에 진짜 링크를 끼워 넣어 순서·주변 날짜를 그대로 쓴다
            html = js[0].sub(lambda m: f'href="{js[1].replace("{1}", m[2])}"', html)
        items = [(u, d, full) for u, d, full in list_items(html, str(r.url), host, day)
                 if u not in found]
        if not items:
            break
        thin = thin + 1 if len(items) <= 2 else 0  # 쪽 번호가 무시돼 같은 화면만 나오면 새 항목이 거의 없다
        if thin >= 3:
            break
        for k, (u, d, full) in enumerate(items):
            ud = url_date(u)
            # 목록 표시 날짜가 바뀌는 경계의 기사는 표시 위치가 어긋났을 수 있어 페이지를 열어 확정
            edge = any(0 <= j < len(items) and items[j][1] and items[j][1] != d for j in (k - 1, k + 1))
            # pubtime: URL·목록 날짜는 '입력일'이라 게시 시각(meta)으로 확정해야 하는 매체 → 날짜는 비워 두고 페이지에서 확인
            found[u] = {"date": None if pubtime else ud or (d if full and not edge else None), "hint": ud or d}
        # 이 페이지가 대상 날짜보다 전 기사로 넘어갔나: 표시 날짜 → 없으면 끝쪽 기사 2건을 열어 확인
        dated = [found[u]["hint"] for u, _, _ in items if found[u]["hint"]]
        if not dated:
            for u, _, _ in items[-2:]:
                dt, _, ok = await resolve(u)
                if ok and dt:
                    found[u]["date"] = found[u]["hint"] = dt.date()
                    dated.append(dt.date())
        # 옆 칸(인기·지난 기사)이 섞여도 일찍 멈추지 않게: 대상일 이후 기사가 하나도 없거나 80% 이상이 이전 날짜일 때 멈춘다
        stop_day = day - timedelta(days=1) if pubtime else day  # 입력일이 하루 앞설 수 있다
        if dated and (all(d < stop_day for d in dated) or sum(d < stop_day for d in dated) >= 0.8 * len(dated)):
            break
    return found


# ---------------------------------------------------------------- 순번 ID 구간 스캔
async def idscan_day(f, db, dom, tpl, day, hi, resolve, cap):
    """이진 탐색으로 대상 날짜의 첫 ID·다음날 첫 ID를 찾고, 구간(앞뒤 여유 30)을 전부 확인."""
    async def date_at(i, span=30):
        """i 부터 앞으로, 없으면 뒤로 span 개까지 (빈 번호(삭제·예약)가 몰린 구간 대비).
        빈 번호 6개 연속을 '대상일 이후'로 오판해 시작점이 몇 달 앞으로 잡히던 문제(무등일보 11/26, 6,300건 열람) 수정."""
        for j in list(range(i, i + span)) + list(range(i - 1, max(0, i - span), -1)):
            dt, _, ok = await resolve(tpl.replace("{N}", str(j)))
            if ok and dt:
                return j, dt.date()
        return None, None

    async def first_on_or_after(target, lo, hi):
        while lo < hi:
            mid = (lo + hi) // 2
            j, d = await date_at(mid)
            if j is None or d >= target:
                hi = min(mid, j) if j is not None else mid
            else:
                lo = min(max(j, mid) + 1, hi)
        return lo

    prev = db.execute("SELECT last_id FROM idstate WHERE domain=? AND day=?",
                      (dom, (day - timedelta(days=1)).isoformat())).fetchone()
    lo = prev[0] - 200 if prev and prev[0] else max(1, hi - 50000)
    start = await first_on_or_after(day, lo, hi + 1)
    end = await first_on_or_after(day + timedelta(days=1), start, hi + 1)
    found, misses, i = {}, 0, max(1, start - 30)
    stop = min(end + 30, start + 3 * cap) if end <= hi else start + 3 * cap  # 시도 상한: 무한 스캔 방지
    while len(found) < cap and i < stop:
        if i >= end + 30 and (end <= hi or misses >= 15):
            break
        u = tpl.replace("{N}", str(i))
        dt, title, ok = await resolve(u)
        if ok:
            misses = 0
            if dt and dt.date() == day:
                found[u] = {"date": day, "title": title}
        else:
            misses += 1
        i += 1
    ids = [int(ID_RE.findall(u)[-1]) for u in found] or [start]
    db.execute("INSERT OR REPLACE INTO idstate VALUES(?,?,?,?)", (dom, day.isoformat(), min(ids), max(ids)))
    return found


# ---------------------------------------------------------------- 홈(부분 수집)
async def discover_home(f, base, host):
    found = []
    r = await f.get(base + "/")
    if r is None or r.status_code != 200:
        return found
    links = page_links(decode(r), str(r.url))
    lists = [u for u in dict.fromkeys(links) if same_site(u, host) and not is_article(norm_url(u))
             and re.search(r"(list|section|category|sub|cate|sid=|cid=)", u, re.I)
             and not SKIP_HINT.search(u)][:12]
    found += [norm_url(u) for u in links]
    for lu in lists:
        rr = await f.get(lu)
        if rr is not None and rr.status_code == 200:
            found += [norm_url(u) for u in page_links(decode(rr), str(rr.url))]
    return [u for u in dict.fromkeys(found) if same_site(u, host) and is_article(u)]


# ---------------------------------------------------------------- 점검(probe)
def learn_pattern(links, host):
    """첫 화면 기사 링크의 가장 흔한 URL 틀과 ID 분포 → 순번 ID 여부."""
    tpls, ids = Counter(), {}
    for u in links:
        nu = norm_url(u)
        if not same_site(nu, host) or not is_article(nu):
            continue
        t, i = url_template(nu)
        if t:
            tpls[t] += 1
            ids.setdefault(t, set()).add(i)
    if not tpls:
        return None
    t, n = tpls.most_common(1)[0]
    s = sorted(ids[t])
    if n < 10 or len(s) < 10:
        return None
    dense = s[-1] < 10 ** 9 and (s[-1] - s[-len(s) // 2]) <= 40 * (len(s) // 2)
    return {"template": t, "count": len(s), "max": s[-1], "sequential": dense}


async def probe_site(f, site):
    dom = site["domain"]
    prof = {"ok": False, "base": None, "sitemaps": [], "ndsoft": False, "listing": None,
            "pattern": None, "robots_blocked": False}
    home = None
    for cand in (f"https://www.{dom}", f"https://{dom}", f"http://www.{dom}", f"http://{dom}"):
        home = await f._raw(cand)
        if home is not None and home.status_code < 400:
            break
        home = None
    if home is None:
        prof["note"] = "접속 실패"
        return prof
    p = urlparse(str(home.url))
    base = f"{p.scheme}://{p.netloc}"
    if not same_site(base, dom):
        prof["note"] = f"다른 도메인으로 이동: {p.netloc}"
        return prof
    prof.update(ok=True, base=base, host=p.netloc)
    rp, rtext = await f.robots_for(base + "/")
    if not rp.can_fetch(UA, base + "/"):
        prof["robots_blocked"] = True
        return prof
    hh = decode(home)
    prof["home_title"] = page_title(hh)
    prof["pattern"] = learn_pattern(page_links(hh, str(home.url)), p.netloc)
    rr = await f.get(base + "/news/articleList.html?view_type=sm")
    prof["ndsoft"] = bool(rr is not None and rr.status_code == 200 and NDS_RE.search(decode(rr)))
    resolve = Resolver(f, prof["home_title"])
    prof["listing"] = await find_listing(f, base, p.netloc, hh, str(home.url), prof["ndsoft"], resolve)
    # 사이트맵(대조용): robots 선언 우선, 실제로 최근 기사 URL을 내는 것만 채택
    cands = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", rtext) or [base + g for g in SITEMAP_GUESS]
    today = now().date()
    for sm in dict.fromkeys(cands):
        if sm.startswith("http://") and base.startswith("https://"):
            sm = "https://" + sm[7:]
        if stale(sm, today) or any(k in sm.lower() for k in ("image", "photo", "video", "graphic")):
            continue
        got = await discover_sitemap(f, [sm], today - timedelta(days=2), cap=300)
        if sum(is_article(norm_url(u), v) and same_site(u, p.netloc) for u, v in got.items()) >= 3:
            prof["sitemaps"].append(sm)
    return prof


def methods(prof, site):
    if not prof.get("ok"):
        return []
    m = []
    lst = listing_of(prof, site)
    if lst and lst.get("tpl"):
        m.append("listing")
    pat = prof.get("pattern")
    if pat and pat["sequential"] and "listing" not in m:  # ID 공간을 공유하는 매체(코리아헤럴드) 대비
        m.append("idscan")
    if prof.get("sitemaps"):
        m.append("sitemap")
    if not ({"listing", "idscan"} & set(m)):
        m.append("home")
    return m


def expand(tpl):
    """'A | B' → [A, B], '…/{sec:politics,society}/…' → 섹션마다 하나씩."""
    out = []
    for part in (x.strip() for x in tpl.split("|")):
        m = re.search(r"\{sec:([^}]+)\}", part)
        out += [part[:m.start()] + v.strip() + part[m.end():] for v in m[1].split(",")] if m else [part]
    return [x for x in out if x]


def pubtime_of(site):
    """start 에 '@pubtime' 이 있으면 URL 속 날짜(입력일)를 믿지 않고 기사 페이지의 게시 시각으로 판정."""
    return "@pubtime" in (site.get("start") or "")


def listing_of(prof, site):
    s = (site.get("start") or "").replace("@pubtime", "").replace("@capped", "").strip()
    if s == "-":  # 자동 탐지 목록이 섹션 목록이라 쓰지 않음 → idscan·사이트맵
        return None
    if s:  # sites.csv 수동 지정이 우선. render:URL 이면 브라우저로 '더보기'를 펼친다
        render = s.startswith("render:")
        s = s[7:] if render else s
        tpl = " | ".join(x if x.startswith(("http", "render:")) else urljoin((prof.get("base") or "") + "/", x.lstrip("/"))
                         for x in (y.strip() for y in s.split("|")))
        return {"tpl": ("render:" if render else "") + tpl, "how": "render" if render else "csv"}
    return prof.get("listing")


def coverage(ms):
    if "listing" in ms or "idscan" in ms:
        return "전수"
    return "사이트맵 의존" if "sitemap" in ms else "부분"


def load_profile(db, dom, max_age_days=None):
    """저장된 경로 점검 결과. max_age_days 보다 오래됐거나 실패 기록이면 None(→ 다시 점검)."""
    row = db.execute("SELECT data, probed_at FROM profile WHERE domain=?", (dom,)).fetchone()
    if not row:
        return None
    prof = json.loads(row[0])
    if max_age_days is not None:
        age = now() - datetime.fromisoformat(row[1])
        if age > timedelta(days=max_age_days if prof.get("ok") else 1):  # 접속 실패는 하루 뒤 재시도
            return None
    return prof


def save_profile(db, dom, prof):
    db.execute("INSERT OR REPLACE INTO profile VALUES(?,?,?)",
               (dom, json.dumps(prof, ensure_ascii=False), now().isoformat()))
    db.commit()


# ---------------------------------------------------------------- 수집(crawl)
def log(db, day, dom, name, found, kept, resolved, gaps, note):
    db.execute("INSERT INTO runlog VALUES(?,?,?,?,?,?,?,?,?)",
               (now().isoformat(timespec="seconds"), day.isoformat(), dom, name, found, kept,
                resolved, gaps, note))
    db.commit()


async def crawl_site(f, db, site, args, nds_sem):
    dom, day = site["domain"], args.day
    prof = load_profile(db, dom, args.probe_days)
    if prof is None or args.reprobe:
        prof = await probe_site(f, site)
        save_profile(db, dom, prof)
    if not prof.get("ok"):
        log(db, day, dom, site["name"], 0, 0, 0, 0, prof.get("note", "점검 실패"))
        return dom, 0, prof.get("note", "접속 실패")
    if prof.get("robots_blocked") and f.respect:
        log(db, day, dom, site["name"], 0, 0, 0, 0, "robots.txt 차단")
        return dom, 0, "robots.txt 가 일반 봇 차단(서면 동의 시 --ignore-robots)"

    ms = methods(prof, site)
    host = prof["host"]
    raw_dir = ROOT / "data" / "raw" if args.fetch else None
    resolve = Resolver(f, prof.get("home_title"), raw_dir, dom)
    known = {u: d for u, d in db.execute("SELECT url, pub_day FROM url WHERE domain=?", (dom,))}

    async def run():
        cand = {}  # url -> {"date", "hint", "title", "src": set}

        canon = urlparse(prof["base"])

        def add(u, src, info=None):
            u = norm_url(u)  # 사이트맵·JSON 경로의 ?utm_… 도 정리(같은 기사 중복 방지, 아주경제 11/26 48건)
            pu = urlparse(u)  # 같은 사이트의 http/https·www 차이를 기준 주소로 통일
            if host_of(u) == host_of(prof["base"]):
                u = pu._replace(scheme=canon.scheme, netloc=canon.netloc).geturl()
            info = info or {}
            c = cand.setdefault(u, {"date": None, "hint": None, "title": None, "src": set()})
            c["src"].add(src)
            for k in ("date", "hint", "title"):
                if info.get(k) and not c[k]:
                    c[k] = info[k]

        pubtime = pubtime_of(site)
        if "listing" in ms:
            lst = listing_of(prof, site)
            for tpl in expand(lst["tpl"]):  # 'a | b' 나 {sec:x,y} 로 여러 목록(섹션별 최신 등)을 합친다
                if tpl.startswith("render:") or lst.get("how") == "render":  # 'render:' 는 펼친 섹션 모두에 적용
                    got = await crawl_render(f, args.browser, tpl.removeprefix("render:"), host, day, args.max_clicks, resolve)
                else:
                    got = await crawl_listing(f, tpl, host, day, args.max_pages, resolve, pubtime)
                for u, v in got.items():
                    add(u, "list", v)
        gaps = 0
        if "idscan" in ms:
            tpl = prof["pattern"]["template"]
            tre = re.compile(re.escape(tpl).replace(r"\{N\}", r"(\d+)"))
            r = await f.get(prof["base"] + "/")
            seeds = [int(m[1]) for u in (page_links(decode(r), str(r.url)) if r is not None else [])
                     if (m := tre.fullmatch(norm_url(u)))]
            hi = max(seeds + [prof["pattern"]["max"]])
            for u, v in (await idscan_day(f, db, dom, tpl, day, hi, resolve, args.max_per_site)).items():
                add(u, "idscan", v)
        if "sitemap" in ms:
            for u, v in (await discover_sitemap(f, prof["sitemaps"], day)).items():
                nu = norm_url(u)
                if same_site(nu, host) and is_article(nu, v):
                    add(nu, "sitemap", v)
        if "home" in ms:
            for u in await discover_home(f, prof["base"], host):
                add(u, "home")

        # 날짜 확정: URL 날짜·목록 표시 날짜(연도 포함)·뉴스 사이트맵 게시일 → 없으면 기사 페이지를 열어 확인
        kept = []
        for u, c in cand.items():
            if u in known and known[u]:
                d = date.fromisoformat(known[u])
                how = "db"
            else:
                d = c["date"] or (None if pubtime else url_date(u))
                how = "meta"
                if d is None:
                    if c["hint"] and abs((c["hint"] - day).days) > 2:
                        continue  # 목록·사이트맵에 표시된 날짜가 한참 전 → 열어 볼 필요 없음
                    if resolve.n >= args.max_resolve:
                        continue
                    dt, title, ok = await resolve(u)
                    if not ok or dt is None:
                        continue
                    d, c["title"], how = dt.date(), c["title"] or title, "page"
            if d == day:
                kept.append((u, c, how))
        ts = now().isoformat(timespec="seconds")
        for u, c, how in kept:
            row = db.execute("SELECT sources FROM url WHERE url=?", (u,)).fetchone()
            srcs = sorted(set(row[0].split(",")) | c["src"]) if row else sorted(c["src"])
            if row:
                db.execute("UPDATE url SET sources=? WHERE url=?", (",".join(srcs), u))
            else:
                db.execute("INSERT INTO url VALUES(?,?,?,?,?,?,?,?,?)",
                           (u, dom, site["name"], c["title"], None, day.isoformat(), ",".join(srcs),
                            how, ts))
        # 순번 ID 매체의 빈 번호(삭제·비공개·예약 추정) 집계
        pat = prof.get("pattern")
        if pat and pat.get("sequential"):
            tre = re.compile(re.escape(pat["template"]).replace(r"\{N\}", r"(\d+)"))
            ids = sorted(int(m[1]) for u, _, _ in kept if (m := tre.fullmatch(u)))
            if len(ids) > 1:
                gaps = ids[-1] - ids[0] + 1 - len(ids)
        if prof.get("ndsoft"):
            ids = sorted(int(m[1]) for u, _, _ in kept if (m := NDS_RE.search(u)))
            if len(ids) > 1:
                gaps = ids[-1] - ids[0] + 1 - len(ids)
        log(db, day, dom, site["name"], len(cand), len(kept), resolve.n, gaps, ",".join(ms))
        return dom, len(kept), ""

    if prof.get("ndsoft"):  # 공유 인프라 보호: 엔디소프트 계열은 동시 3개 매체까지만
        async with nds_sem:
            return await run()
    return await run()


def load_sites(path, only=None):
    sites = []
    with open(path, encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            if row.get("enabled", "1").strip() != "1":
                continue
            if only and row["domain"] not in only:
                continue
            sites.append(row)
    return sites


async def main_async(args):
    db = sqlite3.connect(args.db)
    db.executescript(SCHEMA)
    only = set(args.only.split(",")) if args.only else None
    sites = load_sites(args.sites, only)
    f = Fetcher(delay=args.delay, respect_robots=not args.ignore_robots, impersonate=args.impersonate)
    sem, nds_sem = asyncio.Semaphore(args.concurrency), asyncio.Semaphore(3)
    args.browser = Browser()
    t0 = time.monotonic()

    async def guarded(site, coro):
        async with sem:
            try:
                return await coro
            except Exception as e:  # 한 매체의 오류가 전체를 멈추지 않게
                return (site["domain"], 0, f"오류 {type(e).__name__}: {e}")

    try:
        if args.cmd == "probe":
            async def one(s):
                prof = await probe_site(f, s)
                save_profile(db, s["domain"], prof)
                if not prof["ok"]:
                    st = prof.get("note", "실패")
                elif prof.get("robots_blocked"):
                    st = "robots 차단"
                else:
                    ms = methods(prof, s)
                    lst = listing_of(prof, s) or {}
                    st = f'{coverage(ms)}\t{",".join(ms)}\t{lst.get("how", "")}\t{lst.get("tpl") or lst.get("first") or ""}'
                print(f'{s["name"]}\t{s["domain"]}\t{st}', flush=True)
                return s["domain"], 0, ""
            await asyncio.gather(*(guarded(s, one(s)) for s in sites))
        else:
            res = await asyncio.gather(*(guarded(s, crawl_site(f, db, s, args, nds_sem)) for s in sites))
            print(f"[{now():%Y-%m-%d %H:%M}] 대상일 {args.day} · 매체 {len(sites)}개 · "
                  f"기사 URL {sum(r[1] for r in res)}건 · 요청 {f.count}회 · {time.monotonic() - t0:.0f}초")
            for r in res:
                if r[2]:
                    print("  !", r[0], r[2])
    finally:
        await f.close()
        await args.browser.close()
        db.close()


async def cmd_testlist(args):
    """목록 URL 후보 점검: 1쪽 기사 수, 2쪽 신규 수, 시간당 게시율. URL 없이 주면 첫 화면 메뉴 후보를 보여 준다."""
    dom = args.only
    f = Fetcher(delay=args.delay)
    try:
        r = None
        for cand in (f"https://www.{dom}", f"https://{dom}", f"http://www.{dom}", f"http://{dom}"):
            r = await f.get(cand)
            if r is not None and r.status_code < 400:
                break
        if r is None:
            print("접속 실패 또는 robots 차단")
            return
        home, base = decode(r), re.match(r"https?://[^/]+", str(r.url)).group(0)
        host = urlparse(base).netloc
        resolve = Resolver(f, page_title(home))
        if not args.urls:
            seen = set()
            for u, t in anchors(home, str(r.url)):
                if same_site(u, host) and not is_article(norm_url(u)) and u not in seen and \
                        (LIST_TEXT.search(t) or LIST_HREF.search(u) or re.search(r"list|news", u, re.I)):
                    seen.add(u)
                    print(f"  {t[:20]:<20} {u}")
            return
        for tpl in args.urls:
            tpl = urljoin(base + "/", tpl.lstrip("/")) if not tpl.startswith("http") else tpl
            r1 = await f.get(fill(tpl, 1))
            if r1 is None or r1.status_code != 200:
                print(f"{'실패':>6} {tpl} ({getattr(r1, 'status_code', None)})")
                continue
            arts = articles_on(decode(r1), str(r1.url), host)
            new2 = None
            if "{page" in tpl:
                r2 = await f.get(fill(tpl, 2))
                if r2 is not None and r2.status_code == 200:
                    new2 = len(set(articles_on(decode(r2), str(r2.url), host)) - set(arts))
            rate = None
            if len(arts) >= 5:
                dt, _, ok = await resolve(arts[int(len(arts) * 0.6)])
                if ok and dt:
                    rate = len(arts) * 0.6 / max((now() - dt).total_seconds() / 3600, 0.25)
            print(f"1쪽 {len(arts):>3}건  2쪽 신규 {new2 if new2 is not None else '-':>3}  "
                  f"시간당 {rate if rate is None else round(rate, 1)}  {tpl}")
    finally:
        await f.close()


def cmd_status(args):
    db = sqlite3.connect(args.db)
    day = args.day.isoformat()
    cnt = Counter()
    by_src = {}
    for dom, srcs in db.execute("SELECT domain, sources FROM url WHERE pub_day=?", (day,)):
        cnt[dom] += 1
        s = set(srcs.split(","))
        d = by_src.setdefault(dom, Counter())
        for k in s:
            d[k] += 1
        if s == {"sitemap"}:
            d["sitemap만"] += 1
    gaps = dict(db.execute("SELECT domain, MAX(gaps) FROM runlog WHERE day=? GROUP BY domain", (day,)))
    prof = {d: json.loads(x) for d, x in db.execute("SELECT domain, data FROM profile")}
    sites = load_sites(args.sites)
    print(f"{day} 게시 기사 URL: 총 {sum(cnt.values())}건, 매체 {len(cnt)}/{len(sites)}개")
    print(f'{"건수":>6}  {"수집 방식":<8} 매체  [경로별 건수, 사이트맵에만 있던 건수, 빈 번호]')
    for s in sorted(sites, key=lambda s: -cnt.get(s["domain"], 0)):
        p = prof.get(s["domain"], {})
        if not p.get("ok"):
            how = p.get("note") or "미점검"
        elif p.get("robots_blocked"):
            how = "robots 차단"
        else:
            how = "사이트맵 의존" if "@capped" in (s.get("start") or "") else coverage(methods(p, s))
        src = by_src.get(s["domain"], {})
        detail = " ".join(f"{k}={v}" for k, v in sorted(src.items()))
        g = gaps.get(s["domain"])
        print(f'{cnt.get(s["domain"], 0):>6}  {how:<8} {s["name"]} ({s["domain"]})  {detail}'
              + (f"  빈번호={g}" if g else ""))


GROUP_KO = {"daily_member": "일간(회원사)", "daily_nonmember": "일간", "weekly": "주간", "online_only": "온라인"}
LEVELS = ["전수", "사이트맵 의존", "부분", "수집 불가"]


def site_level(p):
    """profile → (수준, 사유). 수준은 LEVELS 중 하나."""
    if not p:
        return "수집 불가", "점검 기록 없음"
    if not p.get("ok"):
        note = p.get("note") or "접속 실패"
        if "403" in note or "차단" in note:
            return "수집 불가", f"서버가 접속 차단({note})"
        return "수집 불가", note
    if p.get("robots_blocked"):
        return "수집 불가", "robots.txt 가 일반 수집 봇 차단(서면 동의 시 --ignore-robots)"
    return None, ""


def site_rows(db, sites, cnt):
    """매체별 (수준, site, 수집 경로·사유, 비고). report·xlsx 공용."""
    prof = {d: json.loads(x) for d, x in db.execute("SELECT domain, data FROM profile")}
    rows = []
    for st in sites:
        p = prof.get(st["domain"])
        lvl, why = site_level(p)
        if lvl is None:
            ms = methods(p, st)
            lvl = coverage(ms)
            if "@capped" in (st.get("start") or ""):  # 웹 목록이 몇 쪽에서 끊김 → 사이트맵이 주 경로
                lvl = "사이트맵 의존"
            lst = listing_of(p, st)
            how = []
            if "listing" in ms and lst:
                how.append("브라우저 펼침" if lst["tpl"].startswith("render:") else
                           f"웹 목록{'(지정)' if (st.get('start') or '').strip() else ''}"
                           + (f" {len(expand(lst['tpl']))}개 합침" if len(expand(lst["tpl"])) > 1 else ""))
            if "idscan" in ms:
                how.append("순번 ID 스캔")
            if "sitemap" in ms:
                how.append("뉴스 사이트맵")
            if "home" in ms:
                how.append("첫 화면")
            why = " + ".join(how)
            if lvl == "전수" and not cnt.get(st["domain"]):
                why += " (대상일 게시 0건)"
        note = (st.get("note") or "").strip()
        rows.append((lvl, st, why, note))
    return rows


def cmd_report(args):
    """매체별 현황을 Markdown 표로: data/report_날짜.md"""
    db = sqlite3.connect(args.db)
    day = args.day.isoformat()
    cnt, web, smonly, home = Counter(), Counter(), Counter(), Counter()
    for dom, srcs in db.execute("SELECT domain, sources FROM url WHERE pub_day=?", (day,)):
        s = set(srcs.split(","))
        cnt[dom] += 1
        if s & {"list", "idscan", "render"}:
            web[dom] += 1
        elif "sitemap" in s:
            smonly[dom] += 1
        else:
            home[dom] += 1
    sites = load_sites(args.sites)
    rows = site_rows(db, sites, cnt)
    out = ROOT / "data" / f"report_{day}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    tot = sum(cnt.values())
    L = [f"# 서약사별 수집 현황 — 대상일 {day}", "",
         f"총 **{tot:,}건**, 매체 {len(cnt)}/{len(sites)}곳 "
         f"(웹 목록·ID 확인 {sum(web.values()):,} · 사이트맵만 {sum(smonly.values()):,} · 첫 화면만 {sum(home.values()):,})", ""]
    L += ["| 수준 | 매체 수 |", "|---|---:|"] + [f"| {lv} | {sum(r[0] == lv for r in rows)} |" for lv in LEVELS] + [""]
    for lv in LEVELS:
        part = [r for r in rows if r[0] == lv]
        if not part:
            continue
        L += [f"## {lv} ({len(part)}곳)", "",
              "| 매체 | 도메인 | 구분 | 건수 | 웹 확인 | 사이트맵만 | 수집 경로·사유 | 비고 |",
              "|---|---|---|---:|---:|---:|---|---|"]
        for _, st, why, note in sorted(part, key=lambda r: -cnt.get(r[1]["domain"], 0)):
            d = st["domain"]
            L.append(f"| {st['name']} | {d} | {GROUP_KO.get(st.get('group'), st.get('group', ''))} | "
                     f"{cnt.get(d, 0):,} | {web.get(d, 0):,} | {smonly.get(d, 0):,} | {why} | {note} |")
        L.append("")
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"{out} (매체 {len(rows)}곳)")


TITLE_SEP = re.compile(r"\s+(?:[|\-–—:<>·]|::)\s+")


def clean_title(t, site_name=None):
    """HTML 엔티티 풀고, <title> 끝에 붙은 ' - 매체명' 꼬리를 뗀다."""
    if not t:
        return t
    t = re.sub(r"\s+", " ", htmllib.unescape(htmllib.unescape(t))).strip()
    if site_name:
        parts = TITLE_SEP.split(t)
        while len(parts) > 1 and (site_name in parts[-1] or parts[-1] in site_name):
            parts.pop()
        sep = TITLE_SEP.findall(t)
        t = parts[0] + "".join(sep[k] + parts[k + 1] for k in range(len(parts) - 1))
    return t


async def cmd_titles(args):
    """대상일 URL 중 제목이 빈 것: 기사 페이지를 열어 og:title/<title> 로 채운다(서버 IP당 간격·robots 동일)."""
    db = sqlite3.connect(args.db)
    day = args.day.isoformat()
    only = set(args.only.split(",")) if args.only else None
    todo = {}
    # --recheck: 11/27 이전 _metas 가 content="…'…'" 를 작은따옴표에서 잘랐다. 따옴표 없는 30자 미만 제목은 다시 받는다
    cond = "(title IS NULL OR TRIM(title)=''" + (
        " OR (LENGTH(title) < 30 AND INSTR(title, \"'\") = 0)" if args.recheck else "") + ")"
    for u, dom, site in db.execute(f"SELECT url, domain, site FROM url WHERE pub_day=? AND {cond}", (day,)):
        if not only or dom in only:
            todo.setdefault(dom, []).append((u, site))
    old = dict(db.execute("SELECT url, title FROM url WHERE pub_day=?", (day,)))
    home = {d: json.loads(x).get("home_title") for d, x in db.execute("SELECT domain, data FROM profile")}
    f = Fetcher(delay=args.delay, respect_robots=not args.ignore_robots, impersonate=args.impersonate)
    t0, got = time.monotonic(), Counter()
    print(f"제목 보완 대상 {sum(map(len, todo.values()))}건 · 매체 {len(todo)}곳", flush=True)

    async def one_site(dom, items):
        for u, site in items:
            try:
                r = await f.get(u)
            except Exception:
                continue
            if r is None or r.status_code != 200:
                continue
            t = clean_title(page_title(decode(r)), site)
            if t and t != clean_title(home.get(dom), site) and len(t) >= len(old.get(u) or ""):
                db.execute("UPDATE url SET title=? WHERE url=?", (t, u))
                got[dom] += 1
                if sum(got.values()) % 500 == 0:
                    db.commit()
                    print(f"  {sum(got.values())}건 · {time.monotonic() - t0:.0f}초", flush=True)

    try:
        await asyncio.gather(*(one_site(d, it) for d, it in todo.items()))
    finally:
        db.commit()
        await f.close()
    print(f"제목 보완 {sum(got.values())}/{sum(map(len, todo.values()))}건 · {time.monotonic() - t0:.0f}초")
    for d, it in sorted(todo.items(), key=lambda x: -len(x[1])):
        if got[d] < len(it):
            print(f"  미보완 {d}: {len(it) - got[d]}/{len(it)}")


def cmd_export(args):
    db = sqlite3.connect(args.db)
    db.row_factory = sqlite3.Row
    day = args.day.isoformat()
    out = ROOT / "data" / f"urls_{day}.{args.format}"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = [dict(r) for r in db.execute(
        "SELECT site, domain, url, title, pub_day, sources, date_from, first_seen FROM url "
        "WHERE pub_day=? ORDER BY domain, url", (day,))]
    for r in rows:
        r["title"] = clean_title(r["title"]) or ""
    if args.format == "xlsx":
        export_xlsx(db, args, day, rows, out)
    elif args.format == "json":
        # 자동 심의 시스템 등에서 바로 읽도록 한 파일짜리 JSON(메타 + articles 배열)
        st = {s["domain"]: s for s in load_sites(args.sites)}
        arts = [{"site": r["site"], "group": GROUP_KO.get(st.get(r["domain"], {}).get("group"), ""),
                 "domain": r["domain"], "title": r["title"], "url": r["url"], "pub_day": r["pub_day"],
                 "sources": [x for x in (r["sources"] or "").split(",") if x], "first_seen": r["first_seen"]}
                for r in rows]
        obj = {"day": day, "generated": now().isoformat(timespec="seconds"), "count": len(arts),
               "sites": len({a["domain"] for a in arts}), "articles": arts}
        out.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    else:
        with open(out, "w", encoding="utf-8-sig" if args.format == "csv" else "utf-8", newline="") as fh:
            if args.format == "csv":
                w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["url"])
                w.writeheader()
                w.writerows(rows)
            else:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{out} ({len(rows)}건)")


SRC_KO = {"list": "웹 목록", "render": "웹 목록(브라우저)", "idscan": "ID 확인", "sitemap": "사이트맵", "home": "첫 화면"}


def export_xlsx(db, args, day, rows, out):
    """시트 '요약'(매체별 건수·수준·경로) + '기사'(전체 URL, 필터·고정 행)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    sites = load_sites(args.sites)
    cnt, tit = Counter(r["domain"] for r in rows), Counter(r["domain"] for r in rows if r["title"])
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="305496")

    def sheet(ws, header, widths):
        ws.append(header)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(horizontal="center")
        for k, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(k)].width = w
        ws.freeze_panes = "A2"

    wb = Workbook()
    ws = wb.active
    ws.title = "요약"
    sheet(ws, ["매체", "도메인", "구분", "수준", "기사 수", "제목 있음", "수집 경로·사유", "비고"],
          [18, 22, 12, 13, 9, 10, 50, 40])
    srows = site_rows(db, sites, cnt)
    order = {lv: k for k, lv in enumerate(LEVELS)}
    for lvl, st, why, note in sorted(srows, key=lambda r: (order.get(r[0], 9), -cnt.get(r[1]["domain"], 0))):
        d = st["domain"]
        ws.append([st["name"], d, GROUP_KO.get(st.get("group"), st.get("group", "")), lvl,
                   cnt.get(d, 0), tit.get(d, 0), why, note])
    n = len(srows) + 1
    ws.append([])
    ws.append(["합계", f"{len(cnt)}/{len(sites)}곳", "", "", f"=SUM(E2:E{n})", f"=SUM(F2:F{n})",
               f"대상일 {day} · 생성 {now():%Y-%m-%d %H:%M}", ""])
    ws[ws.max_row][0].font = Font(bold=True)
    ws.auto_filter.ref = f"A1:H{n}"

    ws = wb.create_sheet("기사")
    sheet(ws, ["매체", "도메인", "제목", "URL", "게시일", "발견 경로"], [16, 20, 70, 60, 11, 22])
    for r in rows:
        src = ",".join(SRC_KO.get(x, x) for x in (r["sources"] or "").split(",") if x)
        ws.append([r["site"], r["domain"], ILLEGAL.sub("", r["title"]), r["url"], r["pub_day"], src])
        c = ws.cell(ws.max_row, 4)
        if len(r["url"]) < 255:
            c.hyperlink, c.style = r["url"], "Hyperlink"
    ws.auto_filter.ref = f"A1:F{len(rows) + 1}"
    wb.save(out)


def cmd_prune(args):
    """보관 기간(--keep-days, 기본 30일)보다 오래된 게시일의 데이터를 지운다.
    대상: DB url·runlog·idstate 행, data/urls_날짜.*·report_날짜.md·logs/*_날짜.*, docs/data/days/날짜.json.gz
    (매체 점검 결과 profile 은 날짜와 무관하므로 남긴다)"""
    cutoff = (now().date() - timedelta(days=args.keep_days)).isoformat()  # 이 날짜보다 앞선 게시일은 삭제
    db = sqlite3.connect(args.db)
    n = db.execute("DELETE FROM url WHERE pub_day < ?", (cutoff,)).rowcount
    db.execute("DELETE FROM runlog WHERE day < ?", (cutoff,))
    db.execute("DELETE FROM idstate WHERE day < ?", (cutoff,))
    db.commit()
    if n:
        db.execute("VACUUM")
    db.close()
    day_re = re.compile(r"(\d{4}-\d{2}-\d{2})")
    gone = []
    for pat in ("data/urls_*", "data/report_*.md", "data/logs/*_*", "docs/data/days/*.json.gz"):
        for f in ROOT.glob(pat):
            m = day_re.search(f.name)
            if m and m.group(1) < cutoff:
                f.unlink()
                gone.append(f.name)
    idx = ROOT / "docs" / "data" / "index.json"
    if idx.exists():
        j = json.loads(idx.read_text(encoding="utf-8"))
        j["days"] = {d: c for d, c in j.get("days", {}).items() if d >= cutoff}
        idx.write_text(json.dumps(j, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"보관 {args.keep_days}일: {cutoff} 이전 게시일 삭제 — DB {n:,}행, 파일 {len(gone)}개")


def parse_day(s):
    if s in (None, "", "yesterday"):
        return now().date() - timedelta(days=1)
    if s == "today":
        return now().date()
    return date.fromisoformat(s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["probe", "crawl", "status", "titles", "export", "report", "testlist", "prune"])
    ap.add_argument("urls", nargs="*", help="testlist: 점검할 목록 URL({page} 포함 가능)")
    ap.add_argument("--day", default="yesterday", help="대상 게시일 YYYY-MM-DD | today | yesterday(기본)")
    ap.add_argument("--sites", default=str(ROOT / "sites.csv"))
    ap.add_argument("--db", default=str(ROOT / "data" / "kpec.sqlite"))
    ap.add_argument("--only", help="쉼표로 구분한 도메인만 실행")
    ap.add_argument("--delay", type=float, default=1.0, help="도메인당 요청 간격(초)")
    ap.add_argument("--concurrency", type=int, default=40, help="동시에 처리할 매체 수")
    ap.add_argument("--max-pages", type=int, default=300, help="전체기사 목록 최대 페이지")
    ap.add_argument("--max-per-site", type=int, default=5000, help="idscan 매체당 최대 건수")
    ap.add_argument("--max-clicks", type=int, default=150, help="render 목록의 '더보기' 최대 횟수")
    ap.add_argument("--max-resolve", type=int, default=4000, help="매체당 날짜 확인용 기사 열람 상한")
    ap.add_argument("--fetch", action="store_true", help="열어 본 기사 원본 HTML 을 data/raw 에 보존")
    ap.add_argument("--reprobe", action="store_true", help="수집 전 경로 재점검")
    ap.add_argument("--probe-days", type=int, default=7, help="경로 점검 결과 유효 기간(일). 지나면 crawl 이 자동 재점검")
    ap.add_argument("--impersonate", action="store_true", help="403/503 때 브라우저 TLS로 재시도")
    ap.add_argument("--ignore-robots", action="store_true", help="서약사 동의를 받은 경우에만 사용")
    ap.add_argument("--format", choices=["csv", "jsonl", "json", "xlsx"], default="csv")
    ap.add_argument("--keep-days", type=int, default=30, help="prune: 보관할 날짜 수(오늘 기준)")
    ap.add_argument("--recheck", action="store_true", help="titles: 잘렸을 수 있는 짧은 제목도 다시 받기")
    args = ap.parse_args()
    args.day = parse_day(args.day)
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    if args.cmd == "testlist":
        asyncio.run(cmd_testlist(args))
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "titles":
        asyncio.run(cmd_titles(args))
    elif args.cmd == "export":
        cmd_export(args)
    elif args.cmd == "report":
        cmd_report(args)
    elif args.cmd == "prune":
        cmd_prune(args)
    else:
        asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
