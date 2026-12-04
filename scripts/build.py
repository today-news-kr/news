#!/usr/bin/env python3
"""인포투데이 뉴스 (news.infotoday.kr) 정적 사이트 빌더.

하는 일
  1. 세 개의 네이버 블로그 공개 RSS에서 최신 글을 가져온다.
  2. 기존 data.json과 병합한다(중복 제거 · 최신순 정렬 · 카테고리 자동 분류).
  3. 기사 썸네일을 assets/img/ 로 내려받아 서빙한다(핫링크 차단 · 엑박 방지).
  4. data.json / index.html / p/{id}.html / c/{slug}.html / sitemap.xml / 404.html 을 다시 만든다.

영구 보존 파일(CNAME, ads.txt, robots.txt)은 읽기만 하고 내용이 다르면 빌드를 중단한다.

사용법
  python3 scripts/build.py                # RSS 수집 + 전체 재생성
  python3 scripts/build.py --offline      # 네트워크 없이 현재 data.json으로 재생성
  python3 scripts/build.py --no-images    # 이미지 내려받기 생략(마크업만 확인)
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "scripts" / "config.json"
DATA_PATH = ROOT / "data.json"
IMG_DIR = ROOT / "assets" / "img"
P_DIR = ROOT / "p"
C_DIR = ROOT / "c"
CACHE_DIR = ROOT / "scripts" / "cache"

KST = timezone(timedelta(hours=9))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

INITIAL_CARDS = 20        # 첫 화면에 서버가 그려 주는 카드 수
MORE_BATCH = 24           # '더 보기' 한 번에 추가되는 카드 수
CATEGORY_BATCH = 24       # 카테고리 페이지에서 처음 보이는 카드 수
HOME_HERO = 5             # 상단 특집(대표 1 + 주요 4)

# 절대 지우거나 바꾸면 안 되는 파일 (지시서 5항)
PROTECTED = {
    "CNAME": "news.infotoday.kr\n",
    "ads.txt": "google.com, pub-7295173736023787, DIRECT, f08c47fec0942fa0\n",
    "robots.txt": "User-agent: *\nAllow: /\n\nSitemap: https://news.infotoday.kr/sitemap.xml\n",
}

CATEGORY_INTRO = {
    "여행": "일본 소도시와 국내 근교까지, 직접 다녀온 여행지의 코스와 숙소·교통·비용 정보를 정리합니다.",
    "경제": "연말정산과 대출, 예금·적금 금리, 연금과 투자까지 생활에 바로 닿는 경제 정보를 전합니다.",
    "리빙": "집안 관리부터 건강, 자동차, 계절 생활 수칙까지 매일 쓰는 살림 정보를 모았습니다.",
    "쇼핑": "코스트코·다이소·올리브영 등 실제로 써 본 제품의 가격과 후기를 솔직하게 비교합니다.",
    "앱테크": "토스·카카오뱅크·케이뱅크 등 앱 혜택과 퀴즈 정답, 포인트 적립 방법을 한눈에 정리합니다.",
}


def log(msg: str) -> None:
    print(msg, flush=True)


# ────────────────────────────── 공통 유틸 ──────────────────────────────
def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def strip_tags(text: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return text


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = strip_tags(text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ").replace("\u200b", "")
    text = re.sub(r"[.]{2,}", "…", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"(?:[.…]+\s*)+$", "", text).strip()
    return text


def meta_description(text: str, limit: int = 150) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    pos = max(cut.rfind(". "), cut.rfind("다. "), cut.rfind("? "), cut.rfind("! "), cut.rfind("…"))
    if pos >= 90:
        return cut[: pos + 1].strip()
    pos = cut.rfind(" ")
    return (cut[:pos] if pos > 0 else cut).rstrip(",·-— ") + "…"


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    return [p.strip() for p in parts if p.strip()]


def paragraphs(text: str, per: int = 2) -> list[str]:
    ss = sentences(text)
    if not ss:
        return []
    out = []
    for i in range(0, len(ss), per):
        out.append(" ".join(ss[i : i + per]))
    return out


def group_lines(lines: list[str], target: int = 170) -> list[str]:
    """네이버 본문의 짧은 줄들을 문장 단위로 다시 묶어 읽기 좋은 문단으로 만든다."""
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    sents = sentences(text)
    if not sents:
        return []
    out: list[str] = []
    buf: list[str] = []
    for s in sents:
        buf.append(s)
        if len(buf) >= 3 and len(" ".join(buf)) >= 120:
            out.append(" ".join(buf))
            buf = []
    if buf:
        out.append(" ".join(buf))
    return out


BODY_DROP = re.compile(r"^(#|함께 보면 좋은 정보|이웃추가|서로이웃|블로그 구독|카테고리 이동|TOP$)")
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE00-\U0000FE0F\U0000200D\U00002B00-\U00002BFF\U0001F1E6-\U0001F1FF]"
)


def clean_body_line(line: str) -> str:
    line = EMOJI_RE.sub(" ", line)
    line = line.replace("**", "")
    line = re.sub(r"\s+", " ", line).strip(" ·-—")
    return line.strip()


def load_body(post: dict) -> list[str]:
    path = CACHE_DIR / f"{post['id']}.txt"
    if path.exists():
        lines = []
        for ln in path.read_text(encoding="utf-8").split("\n"):
            ln = clean_body_line(ln.strip())
            if not ln or BODY_DROP.match(ln):
                continue
            if not re.search(r"[0-9A-Za-z가-힣]", ln):
                continue
            lines.append(ln)
        if len(" ".join(lines)) >= 120:
            return lines
    return []


def short_title(post: dict, cfg: dict) -> str:
    """목록 카드에 쓰는 제목. 지금까지 만들어 둔 홈판 제목(HOME_TITLES)을 우선 사용한다."""
    mapped = cfg.get("home_titles", {}).get(post["title"])
    return (mapped or post["title"]).strip()


def cat_slug(cfg: dict, cat: str) -> str:
    for c in cfg["categories"]:
        if c["name"] == cat:
            return c["slug"]
    return "etc"


def category_url(cfg: dict, cat: str) -> str:
    return f"/c/{cat_slug(cfg, cat)}.html"


def fmt_date_ko(iso: str) -> str:
    try:
        d = datetime.strptime(iso, "%Y-%m-%d")
    except Exception:
        return iso
    return f"{d.year}년 {d.month}월 {d.day}일"


def weekday_ko(iso: str) -> str:
    try:
        d = datetime.strptime(iso, "%Y-%m-%d")
    except Exception:
        return ""
    return ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"][d.weekday()]


def iso_published(ts: int) -> str:
    return datetime.fromtimestamp(ts, KST).isoformat()


# ────────────────────────────── 수집 ──────────────────────────────
def http_get(url: str, timeout: int = 30, retries: int = 3) -> bytes:
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Referer": "https://blog.naver.com/",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            wait = 2 + attempt * 3
            log(f"  ! 요청 실패({attempt + 1}/{retries}) {url} :: {exc} · {wait}초 후 재시도")
            time.sleep(wait)
    raise RuntimeError(f"request failed: {url} ({last})")


def parse_pubdate(value: str) -> tuple[str, int]:
    try:
        dt = parsedate_to_datetime(value)
    except Exception:
        dt = datetime.now(KST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    dt = dt.astimezone(KST)
    return dt.strftime("%Y-%m-%d"), int(dt.timestamp())


def extract_img(desc: str) -> str:
    m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', desc or "", flags=re.I)
    if not m:
        return ""
    url = html.unescape(m.group(1)).strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url if url.startswith("https://") else ""


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    url = re.sub(r"[?#].*$", "", url)
    return url.rstrip("/")


def url_log_no(url: str) -> str:
    m = re.search(r"/(\d{6,})(?:/)?$", canonical_url(url))
    return m.group(1) if m else ""


def fetch_rss(blog_id: str) -> list[dict]:
    url = f"https://rss.blog.naver.com/{blog_id}.xml"
    raw = http_get(url)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise RuntimeError(f"RSS 파싱 실패 {url}: {exc}") from exc

    items = []
    for node in root.findall("./channel/item"):
        title = clean_text(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip()
        desc = node.findtext("description") or ""
        date, ts = parse_pubdate(node.findtext("pubDate") or "")
        tags = [t.strip() for t in (node.findtext("tag") or "").split(",") if t.strip()]
        if not title or not link:
            continue
        items.append(
            {
                "blog": blog_id,
                "title": title,
                "url": canonical_url(link),
                "date": date,
                "ts": ts,
                "excerpt": clean_text(desc),
                "imgRemote": extract_img(desc),
                "tags": tags[:8],
            }
        )
    return items


# ────────────────────────────── 본문 수집 ──────────────────────────────
NOISE_LINE = re.compile(r"^(공감|구독|이웃추가|블로그 주소|URL 복사|신고하기|댓글|답글|더보기|top)$", re.I)


def fetch_body(blog: str, url: str, title: str) -> list[str]:
    """네이버 블로그 모바일 본문에서 문단 텍스트를 뽑는다(실패하면 빈 목록)."""
    log_no = url_log_no(url)
    if not log_no:
        return []
    page = http_get(f"https://m.blog.naver.com/{blog}/{log_no}", timeout=25, retries=2)
    text = page.decode("utf-8", errors="replace")
    raw_paras = re.findall(r'<p[^>]*class="[^\"]*se-text-paragraph[^\"]*"[^>]*>(.*?)</p>', text, re.S)
    lines: list[str] = []
    for raw in raw_paras:
        line = re.sub(r"<[^>]+>", "", raw)
        line = html.unescape(line).replace("\u200b", "").replace("\xa0", " ")
        line = re.sub(r"\s+", " ", line).strip()
        if not line or line == title or NOISE_LINE.match(line):
            continue
        if not re.search(r"[0-9A-Za-z가-힣]", line):
            continue
        line = re.sub(r"https?://\S+", "", line).strip()
        if line:
            lines.append(line)
    # 제목이 본문 첫 줄에 다시 나오는 경우 제거
    if lines and (lines[0].startswith(title[:20]) and len(lines[0]) <= len(title) + 10):
        lines.pop(0)
    return lines[:400]


# ────────────────────────────── 분류 ──────────────────────────────
def classify(cfg: dict, blog: str, title: str) -> str:
    """제목 키워드 점수 + 블로그 성격(기본 카테고리)으로 분류한다.

    - 키워드 하나당 3점, 블로그 기본 카테고리에 2점을 준다.
    - 여행 키워드는 여행 블로그(rkwhr83)에서만, 경제 키워드는 경제 블로그에서
      강하게 작동하도록 교차 블로그의 약한 키워드는 무시한다.
    """
    rules = cfg["category_rules"]
    blogs = cfg["blogs"]
    default_cat = blogs[blog]["default_cat"]
    low = title.lower()

    strong_travel = ("여행", "호텔", "숙소", "료칸", "온천", "항공", "공항", "숙박", "풀빌라", "자쿠지", "버스투어", "객실", "1박", "2박")
    travel_blog = blog == "rkwhr83"

    scores = {c: 0 for c in rules}
    for cat, keywords in rules.items():
        for kw in keywords:
            if kw.lower() not in low:
                continue
            if cat == "여행" and not travel_blog and kw not in strong_travel:
                continue
            if cat == "경제" and travel_blog and kw not in ("금시세", "주식", "증시", "코스피", "연말정산", "대출", "금리", "세금"):
                continue
            scores[cat] += 3
    scores[default_cat] = scores.get(default_cat, 0) + 2
    best = max(scores, key=lambda c: (scores[c], c == default_cat))
    return best


# 같은 날 세 블로그가 같은 주제(일일 퀴즈·운세·환율 등)를 함께 올리는 경우,
# 목록 첫 화면에서는 가장 최근 글 하나만 보여 주고 나머지는 '중복 주제'로 표시한다.
SERIES_RULES = (
    ("토스퀴즈", ("토스", "두근두근")),
    ("리워드퀴즈", ("케이뱅크", "모니모", "카카오뱅크", "카뱅", "카카오페이", "오퀴즈")),
    ("운세", ("운세", "띠별", "별자리")),
    ("환율", ("환율", "엔화", "환테크")),
    ("금시세", ("금시세", "은시세")),
)


def series_key(post: dict) -> str | None:
    title = post.get("title") or ""
    for name, words in SERIES_RULES:
        for word in words:
            # '포토스팟' 속 '토스'처럼 다른 단어에 붙은 경우는 제외한다.
            if re.search(r"(?<![가-힣])" + re.escape(word), title):
                return f"{name}:{post.get('date')}"
    return None


def mark_duplicates(posts: list[dict]) -> int:
    """최신순 목록에서 같은 시리즈·같은 날짜의 뒤쪽 글에 dup=True 를 붙인다."""
    seen: set[str] = set()
    dups = 0
    for p in posts:
        p["dup"] = False
        key = series_key(p)
        if not key:
            continue
        if key in seen:
            p["dup"] = True
            dups += 1
        else:
            seen.add(key)
    return dups


def make_id(blog: str, url: str, title: str) -> str:
    log_no = url_log_no(url)
    if log_no:
        base = f"{blog}-{log_no}"
    else:
        import hashlib

        digest = int(hashlib.md5((url or title).encode("utf-8")).hexdigest()[:8], 16) % (10 ** 8)
        base = f"{blog}-{digest:08d}"
    return re.sub(r"[^a-z0-9\-]", "", base.lower())


# ────────────────────────────── 이미지 ──────────────────────────────
def normalize_image(raw: bytes, dest: Path, aspect: float = 16 / 9) -> tuple[int, int] | None:
    """이미지를 16:9(위쪽 기준)로 다듬어 800px JPEG로 저장한다. Pillow가 없으면 원본 그대로 저장.

    네이버 썸네일은 정사각형이라 그대로 16:9 카드에 넣으면 위쪽 제목 글자가 잘린다.
    그래서 위쪽을 살짝만 남기고 잘라 카드·대표 이미지에서 글자가 온전히 보이게 한다.
    """
    try:
        from PIL import Image  # type: ignore

        im = Image.open(io.BytesIO(raw))
        im.load()
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        w, h = im.size
        target_h = round(w / aspect)
        if h > target_h * 1.05:
            top = min(h - target_h, round(h * 0.02))
            im = im.crop((0, top, w, top + target_h))
        if im.width > 800:
            im = im.resize((800, max(1, round(im.height * 800 / im.width))), Image.LANCZOS)
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=82, optimize=True, progressive=True)
        return im.size
    except ImportError:
        ext = ".jpg"
        dest = dest.with_suffix(ext)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return None
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 이미지 변환 실패 {dest.name}: {exc}")
        return None


def ensure_image(post: dict, allow_network: bool = True) -> None:
    local = post.get("img") or ""
    if local:
        path = ROOT / local.lstrip("/")
        if path.exists():
            if not post.get("imgW"):
                try:
                    from PIL import Image  # type: ignore

                    with Image.open(path) as im:
                        post["imgW"], post["imgH"] = im.size
                except Exception:  # noqa: BLE001
                    pass
            return
        post["img"] = ""

    remote = (post.get("imgRemote") or "").strip()
    if not remote or not allow_network:
        return
    if int(post.get("imgTries") or 0) >= 3:
        return

    candidates = [remote]
    if "blogthumb.pstatic.net" in remote and "type=" in remote:
        big = re.sub(r"type=[^&]+", "type=w2", remote)
        if big != remote:
            candidates.insert(0, big)

    dest = IMG_DIR / f"{post['id']}.jpg"
    last_error = None
    for url in candidates:
        try:
            raw = http_get(url, timeout=25, retries=1)
            if len(raw) < 1200:
                raise ValueError(f"이미지가 너무 작음 ({len(raw)} bytes)")
            if not (raw[:3] == b"\xff\xd8\xff" or raw[:4] == b"\x89PNG" or raw[:6] in (b"GIF87a", b"GIF89a") or raw[:4] == b"RIFF"):
                raise ValueError("이미지 형식 아님")
            size = normalize_image(raw, dest)
            if not dest.exists() or dest.stat().st_size < 800:
                raise ValueError("저장된 이미지가 비어 있음")
            post["img"] = f"/assets/img/{post['id']}.jpg"
            if size:
                post["imgW"], post["imgH"] = size
            post["imgTries"] = 0
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    post["imgTries"] = int(post.get("imgTries") or 0) + 1
    log(f"  ! 썸네일 실패 {post['id']}: {last_error}")
    if post["imgTries"] >= 3:
        post["imgRemote"] = ""


# ────────────────────────────── 데이터 병합 ──────────────────────────────
def normalize_post(post: dict, cfg: dict) -> dict:
    post = dict(post)
    post["title"] = clean_text(post.get("title") or "")
    post["excerpt"] = clean_text(post.get("excerpt") or "")
    post["url"] = canonical_url(post.get("url") or "")
    if not post.get("date"):
        post["date"] = datetime.fromtimestamp(int(post.get("ts") or 0), KST).strftime("%Y-%m-%d")
    if not post.get("ts"):
        try:
            post["ts"] = int(datetime.strptime(post["date"] + " 09:00", "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp())
        except Exception:
            post["ts"] = 0
    if post.get("blog") not in cfg["blogs"]:
        post["blog"] = "all-withyou"
    # 처음부터 사람이 정해 둔 기존 65개 글의 카테고리는 유지하고,
    # 이후 자동 수집분은 최신 분류 규칙으로 다시 계산한다.
    if not post.get("catLocked") or post.get("cat") not in [c["name"] for c in cfg["categories"]]:
        post["cat"] = classify(cfg, post["blog"], post["title"])
    return post


def norm_title(value: str) -> str:
    value = clean_text(value).lower()
    return re.sub(r"[\s\"'“”‘’\[\]()·,.\-—!?~]+", "", value)


def merge_posts(existing: list[dict], incoming: list[dict], cfg: dict) -> tuple[list[dict], int]:
    posts = [normalize_post(p, cfg) for p in existing]
    by_url = {canonical_url(p["url"]): p for p in posts if p.get("url")}
    by_title = {norm_title(p["title"]): p for p in posts if p.get("title")}
    ids = {p["id"] for p in posts}
    added = 0

    for item in incoming:
        key_url = canonical_url(item["url"])
        found = by_url.get(key_url) or by_title.get(norm_title(item["title"]))

        if found:
            # 이미 있는 글이면 비어 있는 정보만 채운다(제목은 기존 값 유지 → 홈판 제목 매핑 보존).
            if not found.get("excerpt"):
                found["excerpt"] = item["excerpt"]
            if not found.get("imgRemote") and item["imgRemote"]:
                found["imgRemote"] = item["imgRemote"]
            if not found.get("tags") and item.get("tags"):
                found["tags"] = item["tags"]
            if item["ts"] < int(found.get("ts") or 0) or not found.get("ts"):
                found["date"], found["ts"] = item["date"], item["ts"]
            if key_url and (not found.get("url") or not url_log_no(found["url"])):
                old = canonical_url(found.get("url") or "")
                if old:
                    by_url.pop(old, None)
                found["url"] = key_url
                by_url[key_url] = found
            continue

        new_id = make_id(item["blog"], item["url"], item["title"])
        if new_id in ids:
            suffix = 2
            while f"{new_id}-{suffix}" in ids:
                suffix += 1
            new_id = f"{new_id}-{suffix}"

        post = {
            "id": new_id,
            "blog": item["blog"],
            "cat": classify(cfg, item["blog"], item["title"]),
            "title": item["title"],
            "url": key_url,
            "date": item["date"],
            "ts": item["ts"],
            "excerpt": item["excerpt"],
            "img": "",
            "imgRemote": item["imgRemote"],
            "tags": item.get("tags", []),
        }
        posts.append(post)
        ids.add(new_id)
        by_url[key_url] = post
        by_title[norm_title(post["title"])] = post
        added += 1

    posts.sort(key=lambda p: (-int(p.get("ts") or 0), p.get("id") or ""))
    return posts, added


def build_data_json(posts: list[dict], cfg: dict) -> dict:
    counts = {"전체": len(posts)}
    for c in cfg["categories"]:
        counts[c["name"]] = sum(1 for p in posts if p["cat"] == c["name"])
    return {
        "site": cfg["site"],
        "counts": counts,
        "posts": [
            {
                "id": p["id"],
                "cat": p["cat"],
                "title": p["title"],
                "url": p["url"],
                "date": p["date"],
                "ts": p["ts"],
                "excerpt": p.get("excerpt") or "",
                "img": p.get("img") or "",
                "imgW": p.get("imgW"),
                "imgH": p.get("imgH"),
                "tags": p.get("tags") or [],
            }
            for p in posts
        ],
    }


# ────────────────────────────── 마크업 조각 ──────────────────────────────
def chip(cat: str, cfg: dict) -> str:
    slug = cat_slug(cfg, cat)
    return f'<span class="chip {esc(slug)}">{esc(cat)}</span>'


def img_tag(post: dict, cls: str = "", eager: bool = False) -> str:
    src = post.get("img") or "/assets/img/fallback.svg"
    alt = esc(post["title"])
    loading = 'loading="eager" fetchpriority="high"' if eager else 'loading="lazy"'
    dims = ""
    if post.get("imgW") and post.get("imgH"):
        dims = f' width="{post["imgW"]}" height="{post["imgH"]}"'
    return (
        f'<img src="{esc(src)}" alt="{alt}"{dims} {loading} decoding="async" '
        f'referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'/assets/img/fallback.svg\'">'
    )


def card_html(post: dict, cfg: dict, eager: bool = False, extra: bool = False) -> str:
    title = short_title(post, cfg)
    excerpt = meta_description(post.get("excerpt") or "", 96)
    classes = "card" + (" extra" if extra else "")
    return (
        f'<a class="{classes}" href="/p/{esc(post["id"])}.html" aria-label="{esc(post["title"])}">'
        f'<span class="card-img">{img_tag(post, eager=eager)}</span>'
        f'<span class="card-meta">{chip(post["cat"], cfg)}<time datetime="{esc(post["date"])}">{esc(fmt_date_ko(post["date"]))}</time></span>'
        f'<span class="card-title">{esc(title)}</span>'
        + (f'<span class="card-excerpt">{esc(excerpt)}</span>' if excerpt else "")
        + "</a>"
    )


def head_common(cfg: dict) -> str:
    return f"""<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light">
<meta name="google-adsense-account" content="ca-pub-7295173736023787">
<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-7295173736023787" crossorigin="anonymous"></script>
<link rel="icon" href="/assets/img/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/assets/img/logo.png">
<meta name="theme-color" content="#0b6b3a">"""


def jsonld(obj) -> str:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return '<script type="application/ld+json">' + text.replace("</", "<\\/") + "</script>"


def publisher_ld(cfg: dict) -> dict:
    base = cfg["site"]["domain"]
    return {
        "@type": "Organization",
        "name": cfg["site"]["publisher"],
        "url": base + "/",
        "logo": {
            "@type": "ImageObject",
            "url": base + "/assets/img/logo.png",
            "width": 512,
            "height": 512,
        },
    }


CSS = """
*,*::before,*::after{box-sizing:border-box}
:root{
--ink:#11161b;--muted:#5d6773;--line:#e4e7eb;--bg:#fff;--soft:#f6f7f8;
--accent:#0b6b3a;--accent-soft:#e7f2eb;
--travel:#0f766e;--economy:#b45309;--living:#1d4ed8;--shopping:#be2350;--apptech:#4d7c0f;
--radius:14px;--max:1120px;
}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Pretendard Variable",Pretendard,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;font-size:16px;line-height:1.6;word-break:keep-all;overflow-wrap:break-word;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:inherit;text-decoration:none}
img{max-width:100%}
button{font:inherit}
.skip{position:absolute;left:-9999px;top:0}
.skip:focus{left:8px;top:8px;background:#fff;padding:10px 14px;z-index:99;border:1px solid var(--line);border-radius:8px}
.site-head{position:sticky;top:0;z-index:30;background:rgba(255,255,255,.97);border-bottom:1px solid var(--line)}
@supports (backdrop-filter:blur(8px)){.site-head{background:rgba(255,255,255,.88);backdrop-filter:saturate(1.4) blur(8px)}}
.head-in{max-width:var(--max);margin:0 auto;padding:12px 20px 8px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:9px}
.mark{width:30px;height:30px;border-radius:8px;background:var(--accent);color:#fff;display:grid;place-items:center;font-weight:900;font-size:.95rem;letter-spacing:-.03em}
.brand-name{font-size:1.3rem;font-weight:900;letter-spacing:-.035em;margin:0;line-height:1.2}
.head-date{margin-left:auto;color:var(--muted);font-size:.8rem;font-weight:600;text-align:right}
.cat-nav{max-width:var(--max);margin:0 auto;padding:0 12px;display:flex;gap:0;overflow-x:auto;scrollbar-width:none}
.cat-nav::-webkit-scrollbar{display:none}
.cat-nav a{padding:9px 11px;font-weight:700;font-size:.92rem;color:var(--muted);border-bottom:2px solid transparent;white-space:nowrap}
.cat-nav a:hover{color:var(--ink)}
.cat-nav a[aria-current="page"]{color:var(--ink);border-bottom-color:var(--accent)}
.wrap{max-width:var(--max);margin:0 auto;padding:6px 20px 60px}
.tagline{margin:12px 0 0;color:var(--muted);font-size:.9rem}
.hero{display:grid;grid-template-columns:1.65fr 1fr;gap:28px;padding:20px 0 10px;border-bottom:1px solid var(--line)}
.lead{display:block;min-width:0}
.lead-img{aspect-ratio:16/9;overflow:hidden;border-radius:var(--radius);background:var(--soft);display:block}
.lead-img img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .35s ease}
.lead:hover .lead-img img{transform:scale(1.02)}
.kicker{display:inline-block;font-size:.78rem;font-weight:800;color:var(--accent);margin:14px 0 6px}
.lead h2{font-size:1.82rem;line-height:1.33;font-weight:900;letter-spacing:-.03em;margin:0 0 10px}
.lead p{color:var(--muted);font-size:1rem;line-height:1.65;margin:0 0 10px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.lead time{color:var(--muted);font-size:.82rem}
.side{min-width:0}
.side h2{font-size:.95rem;font-weight:800;margin:2px 0 2px;padding-bottom:8px;border-bottom:1px solid var(--line)}
.side ol{list-style:none;margin:0;padding:0;counter-reset:rank}
.side li{border-bottom:1px solid var(--line)}
.side li:last-child{border-bottom:0}
.side a{display:flex;gap:12px;padding:11px 0;align-items:flex-start}
.side a::before{counter-increment:rank;content:counter(rank);color:var(--accent);font-weight:900;font-size:1.02rem;min-width:15px;line-height:1.5}
.side .t{font-weight:700;font-size:.95rem;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.feed-head{display:flex;align-items:center;gap:14px;margin:26px 0 16px;flex-wrap:wrap}
.feed-head h2{font-size:1.25rem;font-weight:900;letter-spacing:-.02em;margin:0}
.feed-head .count{color:var(--muted);font-size:.84rem;font-weight:600}
.search{margin-left:auto}
.search input{width:250px;max-width:100%;padding:10px 15px;border:1px solid var(--line);border-radius:999px;background:var(--soft);font-size:.92rem;color:var(--ink)}
.search input:focus{outline:2px solid var(--accent-soft);border-color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:22px 20px}
.card{display:flex;flex-direction:column;gap:9px;min-width:0}
.card-img{aspect-ratio:16/9;border-radius:12px;overflow:hidden;background:var(--soft);display:block}
.card-img img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .35s ease}
.card:hover .card-img img{transform:scale(1.03)}
.card-meta{display:flex;align-items:center;gap:8px;font-size:.78rem;color:var(--muted);font-weight:600}
.chip{font-size:.72rem;font-weight:800;padding:2px 7px;border-radius:5px}
.chip.travel{color:var(--travel);background:#e6f4f2}
.chip.economy{color:var(--economy);background:#fbf0e2}
.chip.living{color:var(--living);background:#e8eefc}
.chip.shopping{color:var(--shopping);background:#fce8ee}
.chip.apptech{color:var(--apptech);background:#eef4e2}
.card-title{font-size:1.03rem;font-weight:800;line-height:1.42;letter-spacing:-.015em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.card-excerpt{margin:0;color:var(--muted);font-size:.85rem;line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.more-wrap{text-align:center;margin:32px 0 6px}
.more{border:1px solid var(--line);background:#fff;padding:13px 34px;border-radius:999px;font-weight:800;font-size:.95rem;cursor:pointer;color:var(--ink)}
.more:hover{border-color:var(--accent);color:var(--accent)}
.result{margin:0 0 16px;color:var(--muted);font-size:.9rem}
.empty{padding:64px 0;text-align:center;color:var(--muted)}
.art{max-width:760px;margin:0 auto;padding:22px 20px 72px}
.crumb{font-size:.82rem;color:var(--muted);margin-bottom:16px;display:flex;gap:7px;flex-wrap:wrap;align-items:center}
.crumb a:hover{color:var(--accent)}
.art h1{font-size:1.98rem;line-height:1.34;font-weight:900;letter-spacing:-.03em;margin:4px 0 12px}
.byline{color:var(--muted);font-size:.85rem;display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding-bottom:16px;border-bottom:1px solid var(--line)}
.hero-img{margin:22px 0;border-radius:var(--radius);overflow:hidden;background:var(--soft)}
.hero-img img{width:100%;display:block}
.body{font-size:1.06rem;line-height:1.9;color:#1b2229}
.body p{margin:0 0 18px}
.body .lead{font-size:1.15rem;line-height:1.85;font-weight:600;color:var(--ink)}
.src{margin:30px 0 6px;padding:18px 18px 20px;background:var(--soft);border:1px solid var(--line);border-radius:12px}
.src p{margin:0 0 14px;font-size:.87rem;color:var(--muted);line-height:1.65}
.cta{display:inline-flex;align-items:center;justify-content:center;background:var(--accent);color:#fff;font-weight:800;padding:13px 22px;border-radius:10px;font-size:.95rem}
.cta:hover{background:#095a31}
.keywords{margin:24px 0;display:flex;gap:6px;flex-wrap:wrap}
.keywords span{font-size:.77rem;color:var(--muted);background:var(--soft);border:1px solid var(--line);padding:4px 9px;border-radius:999px}
.pn{display:flex;gap:16px;justify-content:space-between;margin:28px 0;border-top:1px solid var(--line);padding-top:16px;font-size:.9rem}
.pn a{max-width:49%;color:var(--muted);font-weight:600}
.pn a:hover{color:var(--accent)}
.pn .next{margin-left:auto;text-align:right}
.related h2{font-size:1.1rem;margin:36px 0 16px;font-weight:900}
.related .grid{grid-template-columns:repeat(2,1fr)}
.back{display:inline-block;margin-top:32px;font-weight:800;color:var(--accent)}
.notice{margin:18px 0 0;padding:14px 16px;border-left:3px solid var(--accent);background:var(--soft);color:var(--muted);font-size:.86rem;line-height:1.6}
.foot{border-top:1px solid var(--line);background:var(--soft);margin-top:48px}
.foot-in{max-width:var(--max);margin:0 auto;padding:30px 20px 40px;display:grid;grid-template-columns:1.7fr 1fr 1fr;gap:26px;font-size:.85rem;color:var(--muted);line-height:1.7}
.foot b{color:var(--ink);display:block;margin-bottom:8px;font-size:.9rem}
.foot a{display:block;padding:2px 0}
.foot a:hover{color:var(--accent)}
.copy{grid-column:1/-1;border-top:1px solid var(--line);padding-top:16px;font-size:.79rem}
@media (max-width:900px){
.hero{grid-template-columns:1fr;gap:18px}
.grid{grid-template-columns:repeat(2,1fr)}
.lead h2{font-size:1.55rem}
.art h1{font-size:1.65rem}
.foot-in{grid-template-columns:1fr 1fr}
}
@media (max-width:600px){
.grid{grid-template-columns:1fr}
.wrap{padding:6px 16px 48px}
.head-in{padding:10px 16px 6px}
.brand-name{font-size:1.15rem}
.head-date{font-size:.75rem}
.lead h2{font-size:1.42rem}
.art{padding:18px 16px 60px}
.art h1{font-size:1.5rem}
.search{margin-left:0;width:100%}
.search input{width:100%}
.related .grid{grid-template-columns:1fr 1fr;gap:16px 12px}
.foot-in{grid-template-columns:1fr;gap:18px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important;scroll-behavior:auto!important}}
"""

FONT_LINK = (
    '<link rel="preload" as="style" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">'
    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css" media="print" onload="this.media=\'all\'">'
)


def site_header(cfg: dict, active: str, is_home: bool, latest: str, total: int) -> str:
    word = "<h1 class=\"brand-name\">" if is_home else "<span class=\"brand-name\">"
    word_end = "</h1>" if is_home else "</span>"
    nav = ['<a href="/"%s>전체</a>' % (' aria-current="page"' if active == "전체" else "")]
    for c in cfg["categories"]:
        on = ' aria-current="page"' if active == c["name"] else ""
        nav.append(f'<a href="{category_url(cfg, c["name"])}"{on}>{esc(c["name"])}</a>')
    date_line = f"{fmt_date_ko(latest)} {weekday_ko(latest)} 기준 · 전체 {total:,}개 기사"
    return f"""<header class="site-head">
  <div class="head-in">
    <a class="brand" href="/" aria-label="{esc(cfg['site']['name'])} 홈">
      <span class="mark" aria-hidden="true">인</span>{word}{esc(cfg['site']['name'])}{word_end}
    </a>
    <div class="head-date" id="siteDate">{esc(date_line)}</div>
  </div>
  <nav class="cat-nav" aria-label="카테고리">{''.join(nav)}</nav>
</header>"""


def site_footer(cfg: dict) -> str:
    base = cfg["site"]["domain"]
    cats = "".join(f'<a href="{category_url(cfg, c["name"])}">{esc(c["name"])}</a>' for c in cfg["categories"])
    return f"""<footer class="foot">
  <div class="foot-in">
    <div>
      <b>{esc(cfg['site']['name'])}</b>
      <p style="margin:0">{esc(cfg['site']['tagline'])}</p>
    </div>
    <div>
      <b>카테고리</b>
      <a href="/">전체 기사</a>{cats}
    </div>
    <div>
      <b>안내</b>
      <a href="/sitemap.xml">사이트맵</a>
      <a href="/robots.txt">로봇 정책</a>
      <span style="display:block;padding:2px 0">{base.replace('https://', '')}</span>
    </div>
    <div class="copy">© {datetime.now(KST).year} {esc(cfg['site']['name'])}. 기사 요약과 이미지의 저작권은 원출처에 있으며, 전체 내용은 원문에서 확인할 수 있습니다.</div>
  </div>
</footer>"""


def html_shell(cfg: dict, head: str, body: str, body_class: str = "") -> str:
    return f"""<!doctype html>
<html lang="ko">
<head>
{head_common(cfg)}
{head}
<style>{CSS}</style>
{FONT_LINK}
</head>
<body{f' class="{body_class}"' if body_class else ''}>
<a class="skip" href="#main">본문 바로가기</a>
{body}
</body>
</html>
"""


# ────────────────────────────── 페이지 렌더 ──────────────────────────────
def render_index(cfg: dict, posts: list[dict], data: dict) -> str:
    site = cfg["site"]
    base = site["domain"]
    latest = posts[0]["date"] if posts else datetime.now(KST).strftime("%Y-%m-%d")
    total = len(posts)

    listed = [p for p in posts if not p.get("dup")]
    hero_posts = listed[:HOME_HERO]
    grid_posts = listed[HOME_HERO : HOME_HERO + INITIAL_CARDS]

    hero = ""
    if hero_posts:
        lead = hero_posts[0]
        side = hero_posts[1:]
        side_html = "".join(
            f'<li><a href="/p/{esc(p["id"])}.html"><span class="t">{esc(short_title(p, cfg))}</span></a></li>'
            for p in side
        )
        hero = f"""<section class="hero" id="hero" aria-label="주요 기사">
      <a class="lead" href="/p/{esc(lead['id'])}.html">
        <span class="lead-img">{img_tag(lead, eager=True)}</span>
        <span class="kicker">{esc(lead['cat'])}</span>
        <h2>{esc(short_title(lead, cfg))}</h2>
        <p>{esc(meta_description(lead.get('excerpt') or '', 110))}</p>
        <time datetime="{esc(lead['date'])}">{esc(fmt_date_ko(lead['date']))}</time>
      </a>
      {f'<div class="side"><h2>최신 주요 기사</h2><ol>{side_html}</ol></div>' if side else ''}
    </section>"""

    cards = "".join(card_html(p, cfg, eager=i < 3) for i, p in enumerate(grid_posts))
    more_hidden = "" if len(listed) > HOME_HERO + INITIAL_CARDS else " hidden"
    remaining = max(0, len(listed) - HOME_HERO - INITIAL_CARDS)

    ld = jsonld(
        {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "WebSite",
                    "@id": base + "/#website",
                    "url": base + "/",
                    "name": site["name"],
                    "description": site["title"],
                    "inLanguage": "ko",
                    "publisher": {"@id": base + "/#organization"},
                },
                dict(publisher_ld(cfg), **{"@id": base + "/#organization"}),
            ],
        }
    )

    head = f"""<title>{esc(site['title'])}</title>
<meta name="description" content="{esc(site['tagline'])}">
<meta name="robots" content="index,follow,max-image-preview:large">
<meta name="google-site-verification" content="QtCvHRPXfFgyxX53BQdsd1VMV3Bu4bo9ydkTQIzLcr0" />
<meta name="msvalidate.01" content="054EEC145C3F7C52D435449BDCA0F804" />
<meta name="naver-site-verification" content="151b4576d490e9cd1ada437130e15da47cc1e1a5" />
<link rel="canonical" href="{base}/">
<meta property="og:site_name" content="{esc(site['name'])}">
<meta property="og:type" content="website">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="{esc(site['title'])}">
<meta property="og:description" content="{esc(site['tagline'])}">
<meta property="og:url" content="{base}/">
<meta property="og:image" content="{base}/assets/img/og-cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<link rel="alternate" type="application/rss+xml" title="{esc(site['name'])}" href="{base}/feed.xml">
{ld}"""

    body = f"""{site_header(cfg, '전체', True, latest, total)}
<main class="wrap" id="main">
  <p class="tagline">{esc(site['tagline'])}</p>
  {hero}
  <div class="feed-head">
    <h2>최신 기사</h2>
    <span class="count" id="totalCount">전체 {total:,}개</span>
    <div class="search"><input type="search" id="search" placeholder="기사 제목·내용 검색" aria-label="기사 검색" autocomplete="off"></div>
  </div>
  <p class="result" id="result" hidden></p>
  <section class="grid" id="feed" data-start="{HOME_HERO}" data-batch="{MORE_BATCH}">{cards}</section>
  <div class="more-wrap"><button type="button" class="more" id="more"{more_hidden}>기사 더 보기{f' ({remaining:,})' if remaining else ''}</button></div>
  <noscript><p class="notice">검색과 ‘더 보기’는 자바스크립트를 켜면 사용할 수 있습니다. 전체 기사는 상단 카테고리 메뉴에서 볼 수 있습니다.</p></noscript>
</main>
{site_footer(cfg)}
<script>
(function(){{
  var feed=document.getElementById('feed'),moreBtn=document.getElementById('more'),
      input=document.getElementById('search'),result=document.getElementById('result'),
      hero=document.getElementById('hero'),dateEl=document.getElementById('siteDate'),
      countEl=document.getElementById('totalCount');
  if(!feed) return;
  var START=parseInt(feed.dataset.start||'5',10), BATCH=parseInt(feed.dataset.batch||'24',10);
  var all=null, loading=null, q='', shown=0;
  function esc(s){{return String(s==null?'':s).replace(/[&<>"']/g,function(c){{return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c];}});}}
  function dfmt(d){{var p=String(d).split('-');return p[0]+'년 '+Number(p[1])+'월 '+Number(p[2])+'일';}}
  function card(p){{
    var chip='<span class="chip '+esc(p.catSlug||'')+'">'+esc(p.cat)+'</span>';
    var img=p.img?'<img src="'+esc(p.img)+'" alt="'+esc(p.title)+'" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\\'/assets/img/fallback.svg\\'">'
                 :'<img src="/assets/img/fallback.svg" alt="'+esc(p.title)+'" loading="lazy" decoding="async">';
    var ex=p.excerpt?('<span class="card-excerpt">'+esc(p.excerpt.length>96?p.excerpt.slice(0,96)+'…':p.excerpt)+'</span>'):'';
    return '<a class="card" href="/p/'+esc(p.id)+'.html" aria-label="'+esc(p.title)+'">'
      +'<span class="card-img">'+img+'</span>'
      +'<span class="card-meta">'+chip+'<time datetime="'+esc(p.date)+'">'+dfmt(p.date)+'</time></span>'
      +'<span class="card-title">'+esc(p.homeTitle||p.title)+'</span>'+ex+'</a>';
  }}
  function load(){{
    if(!loading){{
      loading=fetch('/data.json',{{credentials:'same-origin'}}).then(function(r){{return r.json();}}).then(function(d){{
        all=(d.posts||[]).map(function(p){{return p;}});
        var slugs={{'여행':'travel','경제':'economy','리빙':'living','쇼핑':'shopping','앱테크':'apptech'}};
        all.forEach(function(p){{p.catSlug=slugs[p.cat]||'';}});
        if(all.length){{
          var d0=all[0].date, dt=new Date(d0+'T00:00:00');
          var wd=['일요일','월요일','화요일','수요일','목요일','금요일','토요일'][dt.getDay()];
          if(dateEl) dateEl.textContent=dfmt(d0)+' '+wd+' 기준 · 전체 '+all.length.toLocaleString()+'개 기사';
          if(countEl) countEl.textContent='전체 '+all.length.toLocaleString()+'개';
        }}
        shown=BATCH;
        return all;
      }});}}
    return loading;
  }}
  function draw(){{
    if(!all) return;
    if(q){{
      var needle=q.toLowerCase();
      var list=all.filter(function(p){{return (p.title+' '+p.excerpt).toLowerCase().indexOf(needle)>=0;}});
      if(hero) hero.hidden=true;
      feed.innerHTML=list.length?list.map(card).join(''):'<p class="empty">검색 결과가 없습니다. 다른 단어로 찾아보세요.</p>';
      result.hidden=false; result.textContent='검색 결과 '+list.length.toLocaleString()+'건';
      moreBtn.hidden=true; return;
    }}
    if(hero) hero.hidden=false;
    var pool=all.filter(function(p){{return !p.dup;}});
    var visible=START+shown;
    feed.innerHTML=pool.slice(START,visible).map(card).join('');
    result.hidden=true;
    var left=pool.length-visible;
    moreBtn.hidden=left<=0;
    moreBtn.textContent='기사 더 보기'+(left>0?' ('+left.toLocaleString()+')':'');
  }}
  moreBtn.addEventListener('click',function(){{load().then(function(){{shown+=BATCH;draw();}});}});
  var timer=null;
  input.addEventListener('input',function(){{
    var v=input.value.trim();
    clearTimeout(timer);
    timer=setTimeout(function(){{q=v;load().then(function(){{if(!q&&!all) return;draw();window.scrollTo({{top:0,behavior:'instant'}});}});}},180);
  }});
  window.addEventListener('load',function(){{setTimeout(function(){{load().catch(function(){{}});}},900);}});
}})();
</script>"""

    return html_shell(cfg, head, body)


def render_category(cfg: dict, cat: str, posts: list[dict]) -> str:
    site = cfg["site"]
    base = site["domain"]
    slug = cat_slug(cfg, cat)
    url = f"{base}/c/{slug}.html"
    cat_posts = [p for p in posts if p["cat"] == cat]
    latest = cat_posts[0]["date"] if cat_posts else (posts[0]["date"] if posts else "")
    title = f"{cat} 뉴스 - {site['name']}"
    desc = CATEGORY_INTRO.get(cat, "") + f" {len(cat_posts):,}개 기사를 모았습니다."
    cards = "".join(card_html(p, cfg, eager=i < 3, extra=i >= CATEGORY_BATCH) for i, p in enumerate(cat_posts))

    ld = jsonld(
        {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": title,
            "url": url,
            "description": desc,
            "inLanguage": "ko",
            "isPartOf": {"@type": "WebSite", "url": base + "/", "name": site["name"]},
            "publisher": publisher_ld(cfg),
            "breadcrumb": {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "홈", "item": base + "/"},
                    {"@type": "ListItem", "position": 2, "name": cat, "item": url},
                ],
            },
        }
    )

    head = f"""<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<meta name="robots" content="index,follow,max-image-preview:large">
<link rel="canonical" href="{url}">
<meta property="og:site_name" content="{esc(site['name'])}">
<meta property="og:type" content="website">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{base}/assets/img/og-cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
{ld}"""

    body = f"""{site_header(cfg, cat, False, latest or posts[0]['date'] if posts else '', len(posts))}
<main class="wrap" id="main">
  <nav class="crumb" aria-label="위치"><a href="/">홈</a><span>›</span><span>{esc(cat)}</span></nav>
  <div class="feed-head">
    <h2>{esc(cat)} 기사</h2>
    <span class="count">{len(cat_posts):,}개</span>
    <div class="search"><a class="more" href="/" style="text-decoration:none;display:inline-block">전체 기사 보기</a></div>
  </div>
  <p class="tagline" style="margin:0 0 20px">{esc(CATEGORY_INTRO.get(cat, ''))}</p>
  <section class="grid" id="feed">{cards or '<p class="empty">아직 등록된 기사가 없습니다.</p>'}</section>
  <div class="more-wrap"><button type="button" class="more" id="more"{" hidden" if len(cat_posts) <= CATEGORY_BATCH else ""}>기사 더 보기</button></div>
</main>
{site_footer(cfg)}
<script>
(function(){{
  var feed=document.getElementById('feed'),btn=document.getElementById('more');
  if(!feed||!btn) return;
  var extras=feed.querySelectorAll('.card.extra');
  if(!extras.length){{btn.hidden=true;return;}}
  var BATCH={CATEGORY_BATCH}, shown=0;
  extras.forEach(function(el,i){{if(i>=BATCH) el.style.display='none'; else shown++;}});
  btn.addEventListener('click',function(){{
    for(var i=shown;i<Math.min(shown+BATCH,extras.length);i++) extras[i].style.display='';
    shown=Math.min(shown+BATCH,extras.length);
    if(shown>=extras.length) btn.hidden=true;
  }});
}})();
</script>"""

    return html_shell(cfg, head, body)


def render_article(cfg: dict, post: dict, posts: list[dict]) -> str:
    site = cfg["site"]
    base = site["domain"]
    cat = post["cat"]
    url = f"{base}/p/{post['id']}.html"
    title = f"{post['title']} | {site['name']}"
    desc = meta_description(post.get("excerpt") or "", 150) or f"{post['title']} - {site['name']}"
    image_url = base + (post.get("img") or "/assets/img/logo.png")
    paras = paragraphs(post.get("excerpt") or "")
    body_lines = load_body(post)
    if body_lines:
        paras = group_lines(body_lines)
    body_html = ""
    for i, text in enumerate(paras):
        cls = ' class="lead"' if i == 0 else ""
        body_html += f"<p{cls}>{esc(text)}</p>"
    if not body_html:
        body_html = f'<p class="lead">{esc(post["title"])}에 대한 자세한 내용은 원문에서 확인할 수 있습니다.</p>'

    same = [p for p in posts if p["cat"] == cat and p["id"] != post["id"]][:4]
    idx = next((i for i, p in enumerate(posts) if p["id"] == post["id"]), None)
    newer = posts[idx - 1] if idx not in (None, 0) else None
    older = posts[idx + 1] if idx is not None and idx + 1 < len(posts) else None
    pn = ""
    if newer or older:
        parts = []
        if newer:
            parts.append(f'<a class="prev" href="/p/{esc(newer["id"])}.html">← {esc(short_title(newer, cfg))}</a>')
        if older:
            parts.append(f'<a class="next" href="/p/{esc(older["id"])}.html">{esc(short_title(older, cfg))} →</a>')
        pn = f'<nav class="pn" aria-label="이전·다음 기사">{"".join(parts)}</nav>'

    tags = [t for t in (post.get("tags") or []) if t][:8]
    tag_html = ""
    if tags:
        tag_html = '<div class="keywords" aria-label="키워드">' + "".join(f"<span>{esc(t)}</span>" for t in tags) + "</div>"

    # 원문 글 주소를 확인할 수 없는 예전 글은 블로그 자체로 안내한다(깨진 링크 방지).
    has_source = bool(url_log_no(post.get("url") or ""))
    source_href = post["url"] if has_source else cfg["blogs"].get(post.get("blog", ""), {}).get("url", post["url"])
    source_label = "원문 전체 내용 보기 →" if has_source else "원출처 블로그에서 확인 →"

    ld_article = jsonld(
        {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": post["title"][:110],
            "description": desc,
            "image": [image_url],
            "datePublished": iso_published(int(post["ts"])),
            "dateModified": iso_published(int(post["ts"])),
            "author": {"@type": "Organization", "name": site["publisher"]},
            "publisher": publisher_ld(cfg),
            "mainEntityOfPage": {"@type": "WebPage", "@id": url},
            "articleSection": cat,
            "inLanguage": "ko",
            "isAccessibleForFree": True,
            "url": url,
        }
    )
    ld_crumb = jsonld(
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "홈", "item": base + "/"},
                {"@type": "ListItem", "position": 2, "name": cat, "item": base + category_url(cfg, cat)},
                {"@type": "ListItem", "position": 3, "name": short_title(post, cfg), "item": url},
            ],
        }
    )

    head = f"""<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<meta name="robots" content="index,follow,max-image-preview:large">
<link rel="canonical" href="{url}">
<meta property="og:site_name" content="{esc(site['name'])}">
<meta property="og:type" content="article">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="{esc(post['title'])}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{esc(image_url)}">
<meta property="og:url" content="{url}">
<meta property="article:published_time" content="{esc(iso_published(int(post['ts'])))}">
<meta property="article:section" content="{esc(cat)}">
<meta name="twitter:card" content="summary_large_image">
{ld_article}
{ld_crumb}"""

    body = f"""{site_header(cfg, cat, False, posts[0]['date'] if posts else post['date'], len(posts))}
<main class="art" id="main">
  <nav class="crumb" aria-label="위치"><a href="/">홈</a><span>›</span><a href="{category_url(cfg, cat)}">{esc(cat)}</a><span>›</span><span>{esc(short_title(post, cfg))}</span></nav>
  <article>
    <div>{chip(cat, cfg)}</div>
    <h1>{esc(post['title'])}</h1>
    <div class="byline">
      <time datetime="{esc(post['date'])}">{esc(fmt_date_ko(post['date']))} {esc(weekday_ko(post['date']))}</time>
      <span>·</span><span>{esc(site['publisher'])}</span>
    </div>
    <figure class="hero-img" style="margin:22px 0">{img_tag(post, eager=True)}</figure>
    <div class="body">{body_html}</div>
    {tag_html}
    <div class="src">
      <p>이 기사는 공개된 원출처의 정보를 요약해 정리했습니다. 전체 내용과 세부 조건은 아래 원문에서 확인하세요.</p>
      <a class="cta" href="{esc(source_href)}" target="_blank" rel="sponsored nofollow noopener">{source_label}</a>
    </div>
    {pn}
    <section class="related">
      <h2>같은 {esc(cat)} 기사 더 보기</h2>
      <div class="grid">{''.join(card_html(p, cfg) for p in same)}</div>
    </section>
    <a class="back" href="{category_url(cfg, cat)}">← {esc(cat)} 기사 목록으로</a>
  </article>
</main>
{site_footer(cfg)}"""

    return html_shell(cfg, head, body)


def render_404(cfg: dict, posts: list[dict]) -> str:
    site = cfg["site"]
    latest = posts[:5]
    links = "".join(f'<li><a href="/p/{esc(p["id"])}.html">{esc(short_title(p, cfg))}</a></li>' for p in latest)
    head = f"""<title>페이지를 찾을 수 없습니다 | {esc(site['name'])}</title>
<meta name="robots" content="noindex,follow">"""
    body = f"""{site_header(cfg, '', False, posts[0]['date'] if posts else '', len(posts))}
<main class="wrap" id="main" style="padding-top:56px">
  <h2 style="font-size:1.6rem;margin:0 0 10px">페이지를 찾을 수 없습니다</h2>
  <p style="color:var(--muted);margin:0 0 22px">주소가 바뀌었거나 삭제된 기사입니다. 최신 기사는 아래에서 볼 수 있습니다.</p>
  <ul style="line-height:2">{links}</ul>
  <p style="margin-top:26px"><a class="cta" href="/">인포투데이 뉴스 홈으로</a></p>
</main>
{site_footer(cfg)}"""
    return html_shell(cfg, head, body)


def render_feed(cfg: dict, posts: list[dict]) -> str:
    base = cfg["site"]["domain"]
    items = []
    for p in posts[:30]:
        items.append(
            f"<item><title>{esc(p['title'])}</title><link>{esc(base)}/p/{esc(p['id'])}.html</link>"
            f"<guid isPermaLink=\"true\">{esc(base)}/p/{esc(p['id'])}.html</guid>"
            f"<pubDate>{datetime.fromtimestamp(int(p['ts']), KST).strftime('%a, %d %b %Y %H:%M:%S +0900')}</pubDate>"
            f"<description>{esc(meta_description(p.get('excerpt') or '', 200))}</description></item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>'
        f"<title>{esc(cfg['site']['name'])}</title><link>{base}/</link>"
        f"<description>{esc(cfg['site']['tagline'])}</description><language>ko</language>"
        f"<lastBuildDate>{datetime.fromtimestamp(int(posts[0]['ts']), KST).strftime('%a, %d %b %Y %H:%M:%S +0900') if posts else ''}</lastBuildDate>"
        + "".join(items)
        + "</channel></rss>\n"
    )


def render_sitemap(cfg: dict, posts: list[dict]) -> str:
    base = cfg["site"]["domain"]
    latest = posts[0]["date"] if posts else datetime.now(KST).strftime("%Y-%m-%d")
    rows = [
        f"<url><loc>{base}/</loc><lastmod>{latest}</lastmod><changefreq>daily</changefreq><priority>1.0</priority></url>"
    ]
    for c in cfg["categories"]:
        n = sum(1 for p in posts if p["cat"] == c["name"])
        if n:
            rows.append(
                f"<url><loc>{base}{category_url(cfg, c['name'])}</loc><lastmod>{latest}</lastmod>"
                f"<changefreq>daily</changefreq><priority>0.8</priority></url>"
            )
    for p in posts:
        rows.append(
            f"<url><loc>{base}/p/{p['id']}.html</loc><lastmod>{p['date']}</lastmod>"
            f"<changefreq>weekly</changefreq><priority>0.6</priority></url>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n  '
        + "\n  ".join(rows)
        + "\n</urlset>\n"
    )


# ────────────────────────────── 정적 자원 ──────────────────────────────
FALLBACK_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="900" viewBox="0 0 1600 900" role="img" aria-label="인포투데이 뉴스">
  <rect width="1600" height="900" fill="#eef1f0"/>
  <rect x="700" y="330" width="200" height="200" rx="46" fill="#0b6b3a"/>
  <text x="800" y="474" font-family="'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif" font-size="118" font-weight="900" fill="#ffffff" text-anchor="middle">인</text>
  <text x="800" y="620" font-family="'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif" font-size="54" font-weight="800" fill="#7a8580" text-anchor="middle">인포투데이 뉴스</text>
</svg>
"""

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="14" fill="#0b6b3a"/>
  <text x="32" y="45" font-family="'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif" font-size="38" font-weight="900" fill="#ffffff" text-anchor="middle">인</text>
</svg>
"""


def ensure_og_cover() -> None:
    """SNS 공유용 1200x630 대표 이미지를 만든다(없을 때만)."""
    dest = IMG_DIR / "og-cover.png"
    if dest.exists():
        return
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore

        im = Image.new("RGB", (1200, 630), (246, 247, 248))
        draw = ImageDraw.Draw(im)
        draw.rectangle((0, 0, 1200, 14), fill=(11, 107, 58))
        font_path = None
        for candidate in (
            "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
            "C:/Windows/Fonts/malgun.ttf",
            "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        ):
            if os.path.exists(candidate):
                font_path = candidate
                break
        if font_path:
            title = ImageFont.truetype(font_path, 86)
            sub = ImageFont.truetype(font_path, 38)
            draw.rounded_rectangle((90, 150, 230, 290), radius=34, fill=(11, 107, 58))
            draw.text((160, 220), "인", font=ImageFont.truetype(font_path, 120), fill=(255, 255, 255), anchor="mm")
            draw.text((270, 222), "인포투데이 뉴스", font=title, fill=(17, 22, 27), anchor="lm")
            draw.text((92, 350), "여행 · 경제 · 리빙 · 쇼핑 · 앱테크", font=sub, fill=(93, 103, 115))
            draw.text((92, 410), "매일 아침, 생활에 바로 닿는 핵심 정보", font=sub, fill=(93, 103, 115))
            draw.text((92, 540), "news.infotoday.kr", font=sub, fill=(11, 107, 58))
        im.save(dest, "PNG", optimize=True)
        log(f"  · og-cover.png 생성 ({dest.stat().st_size:,} bytes)")
    except Exception as exc:  # noqa: BLE001
        log(f"  ! og-cover.png 생성 실패: {exc}")


def ensure_logo() -> None:
    dest = IMG_DIR / "logo.png"
    if dest.exists():
        return
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore

        im = Image.new("RGB", (512, 512), (11, 107, 58))
        draw = ImageDraw.Draw(im)
        font_path = None
        for candidate in (
            "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
            "C:/Windows/Fonts/malgun.ttf",
            "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        ):
            if os.path.exists(candidate):
                font_path = candidate
                break
        if font_path:
            font = ImageFont.truetype(font_path, 190)
            draw.text((256, 220), "인", font=font, fill=(255, 255, 255), anchor="mm")
            font2 = ImageFont.truetype(font_path, 54)
            draw.text((256, 380), "뉴스", font=font2, fill=(255, 255, 255), anchor="mm")
        im.save(dest, "PNG", optimize=True)
        log(f"  · logo.png 생성 ({dest.stat().st_size:,} bytes)")
    except Exception as exc:  # noqa: BLE001
        log(f"  ! logo.png 생성 실패: {exc} (기존 파일 유지)")


def ensure_protected_files() -> None:
    for name, expected in PROTECTED.items():
        path = ROOT / name
        if not path.exists():
            log(f"  ! {name} 없음 → 기본 내용으로 복구")
            write_text(path, expected)
            continue
        current = path.read_text(encoding="utf-8")
        if name == "CNAME":
            ok = current.strip() == expected.strip()
        elif name == "ads.txt":
            ok = current.strip().replace(" ", "") == expected.strip().replace(" ", "")
        else:
            ok = "Sitemap: https://news.infotoday.kr/sitemap.xml" in current and "Allow: /" in current
        if not ok:
            raise SystemExit(f"[중단] {name} 내용이 보존 규칙과 다릅니다. 덮어쓰지 않고 멈춥니다.\n현재: {current!r}")


# ────────────────────────────── 메인 ──────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="RSS 수집 없이 data.json만으로 재생성")
    ap.add_argument("--no-images", action="store_true", help="이미지 내려받기 생략")
    ap.add_argument("--no-content", action="store_true", help="본문 수집 생략")
    ap.add_argument("--max-content", type=int, default=0, help="이번 실행에서 새로 받을 본문 수 상한(0=제한 없음)")
    args = ap.parse_args()

    cfg = read_json(CONFIG_PATH)
    if not cfg:
        raise SystemExit("scripts/config.json 을 읽을 수 없습니다.")

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    P_DIR.mkdir(parents=True, exist_ok=True)
    C_DIR.mkdir(parents=True, exist_ok=True)

    previous = read_json(DATA_PATH, {"posts": []}) or {"posts": []}
    posts = previous.get("posts", [])

    if args.offline:
        log("· 오프라인 모드: RSS 수집 생략")
        posts = [normalize_post(p, cfg) for p in posts]
        posts.sort(key=lambda p: (-int(p.get("ts") or 0), p.get("id") or ""))
        added = 0
    else:
        incoming: list[dict] = []
        for blog_id in cfg["blogs"]:
            try:
                items = fetch_rss(blog_id)
                log(f"  · RSS {blog_id}: {len(items)}건")
                incoming.extend(items)
            except Exception as exc:  # noqa: BLE001
                log(f"  ! RSS {blog_id} 수집 실패: {exc}")
        if not incoming and not posts:
            raise SystemExit("수집된 기사가 없고 기존 데이터도 없습니다.")
        posts, added = merge_posts(posts, incoming, cfg)
        log(f"· 병합 완료: 신규 {added}건 / 전체 {len(posts)}건")

    if not args.offline:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        fetched = 0
        for p in posts:
            if args.no_content:
                break
            if args.max_content and fetched >= args.max_content:
                break
            cache_path = CACHE_DIR / f"{p['id']}.txt"
            if cache_path.exists() or not url_log_no(p.get("url") or ""):
                continue
            try:
                lines = fetch_body(p["blog"], p["url"], p["title"])
                if lines and sum(len(x) for x in lines) >= 120:
                    write_text(cache_path, "\n".join(lines) + "\n")
                    fetched += 1
            except Exception as exc:  # noqa: BLE001
                log(f"  ! 본문 수집 실패 {p['id']}: {exc}")
            time.sleep(0.2)
        if not args.no_content:
            log(f"· 본문 확보: {fetched}건 새로 저장 (캐시 {len(list(CACHE_DIR.glob('*.txt')))}건)")

    if not args.no_images:
        downloaded = 0
        for p in posts:
            before = p.get("img") or ""
            ensure_image(p, allow_network=not args.offline)
            if not before and p.get("img"):
                downloaded += 1
        log(f"· 썸네일 확보: {downloaded}건 새로 저장 (전체 {sum(1 for p in posts if p.get('img'))}건)")

    dup_count = mark_duplicates(posts)
    if dup_count:
        log(f"· 같은 날 중복 주제 {dup_count}건은 목록 첫 화면에서 접어 둡니다(개별 페이지는 유지)")

    # id 중복 제거(방어)
    seen = set()
    unique = []
    for p in posts:
        if p["id"] in seen:
            continue
        seen.add(p["id"])
        unique.append(p)
    posts = unique

    counts = {"전체": len(posts)}
    for c in cfg["categories"]:
        counts[c["name"]] = sum(1 for p in posts if p["cat"] == c["name"])

    payload = {
        "site": cfg["site"],
        "counts": counts,
        "posts": [
            {
                "id": p["id"],
                "cat": p["cat"],
                "title": p["title"],
                "homeTitle": short_title(p, cfg),
                "url": p["url"],
                "date": p["date"],
                "ts": p["ts"],
                "excerpt": p.get("excerpt") or "",
                "img": p.get("img") or "",
                "imgW": p.get("imgW"),
                "imgH": p.get("imgH"),
                "tags": p.get("tags") or [],
                "imgRemote": p.get("imgRemote") or "",
                "imgTries": int(p.get("imgTries") or 0),
                "blog": p.get("blog") or "",
                "dup": bool(p.get("dup")),
            }
            for p in posts
        ],
    }
    write_text(DATA_PATH, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")

    # 페이지 생성
    write_text(ROOT / "index.html", render_index(cfg, posts, payload))
    for p in posts:
        write_text(P_DIR / f"{p['id']}.html", render_article(cfg, p, posts))
    for c in cfg["categories"]:
        write_text(C_DIR / f"{c['slug']}.html", render_category(cfg, c["name"], posts))
    write_text(ROOT / "sitemap.xml", render_sitemap(cfg, posts))
    write_text(ROOT / "feed.xml", render_feed(cfg, posts))
    write_text(ROOT / "404.html", render_404(cfg, posts))
    write_text(ROOT / ".nojekyll", "")

    write_text(IMG_DIR / "fallback.svg", FALLBACK_SVG)
    write_text(IMG_DIR / "favicon.svg", FAVICON_SVG)
    ensure_logo()
    ensure_og_cover()
    ensure_protected_files()

    size = (ROOT / "index.html").stat().st_size
    data_size = DATA_PATH.stat().st_size
    log("· 생성 완료")
    log(f"  - index.html: {size:,} bytes ({size / 1024:.1f} KB)")
    log(f"  - data.json: {data_size:,} bytes")
    log(f"  - 기사 페이지: {len(posts)}개 (/p/*.html)")
    log(f"  - 카테고리 페이지: {len(cfg['categories'])}개 (/c/*.html)")
    log(f"  - 이미지 파일: {len(list(IMG_DIR.glob('*')))}개")
    log(f"  - 최신 기사: {posts[0]['date']} · {posts[0]['title'][:40]}" if posts else "  - 기사 없음")
    log(f"  - 카테고리 분포: {', '.join(f'{k} {v}' for k, v in counts.items())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
