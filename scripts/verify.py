#!/usr/bin/env python3
"""빌드 결과 검증: SEO 필수 태그 · 링크 · 보존 파일 · 용량.

CI(워크플로)에서 build.py 다음에 실행되며, 하나라도 어긋나면 exit 1 로 멈춘다.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://news.infotoday.kr"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import news_style  # 문체 점검용
ADS = "ca-pub-7295173736023787"

errors: list[str] = []
warnings: list[str] = []


def need(cond: bool, msg: str) -> None:
    if not cond:
        errors.append(msg)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def main() -> int:
    index = read(ROOT / "index.html")
    data = json.loads(read(ROOT / "data.json"))
    posts = data["posts"]

    # 1) 메인 페이지
    size = (ROOT / "index.html").stat().st_size
    need(size <= 200 * 1024, f"index.html 이 200KB를 넘습니다: {size:,} bytes")
    need("data:image" not in index, "index.html 에 base64 이미지가 남아 있습니다")
    need("<h1 class=\"brand-name\">인포투데이 뉴스</h1>" in index, "메인 h1 브랜드명 누락")
    need("인포투데이 뉴스 - 여행·경제·리빙·쇼핑 핵심 정보" in index, "메인 title 문구 불일치")
    for tag in (
        'name="google-site-verification"',
        'name="msvalidate.01"',
        'name="naver-site-verification"',
        f'name="google-adsense-account" content="{ADS}"',
        f"adsbygoogle.js?client={ADS}",
        f'rel="canonical" href="{BASE}/"',
    ):
        need(tag in index, f"index.html 필수 태그 누락: {tag}")
    need("const latest" not in index, "하드코딩된 latest 변수가 남아 있습니다")

    # 2) 기사 페이지
    cfg_early = json.loads(read(ROOT / "scripts" / "config.json"))
    guide_titles = cfg_early.get("guide_titles") or {}
    title_overrides = cfg_early.get("title_overrides") or {}
    home_titles = cfg_early.get("home_titles") or {}
    sample = posts[:5] + posts[-5:]
    for p in sample:
        path = ROOT / "p" / f"{p['id']}.html"
        need(path.exists(), f"기사 페이지 없음: {path.name}")
        if not path.exists():
            continue
        page = read(path)
        mapped = (
            guide_titles.get(p["id"])
            or title_overrides.get(p["id"])
            or home_titles.get(p["title"])
            or p["title"]
        )
        shown = news_style.rewrite_title(mapped)
        expected_title = html.escape(f"{shown} | 인포투데이 뉴스", quote=True)
        need(f"<title>{expected_title}</title>" in page, f"{path.name}: title 불일치")
        for tag in (
            '<meta name="description" content="',
            f'<link rel="canonical" href="{BASE}/p/{p["id"]}.html">',
            'property="og:title"',
            'property="og:description"',
            'property="og:image"',
            'property="og:url"',
            'property="og:type" content="article"',
            '"@type":"NewsArticle"',
            '"BreadcrumbList"',
            f'name="google-adsense-account" content="{ADS}"',
            f"adsbygoogle.js?client={ADS}",
            'rel="sponsored nofollow noopener"',
        ):
            need(tag in page, f"{path.name}: 필수 요소 누락 {tag}")

    # 3) sitemap
    sitemap = read(ROOT / "sitemap.xml")
    locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
    need(f"<loc>{BASE}/</loc>" in sitemap, "sitemap 에 홈 URL 누락")
    need(len(locs) >= len(posts), f"sitemap URL 수({len(locs)})가 기사 수({len(posts)})보다 적습니다")
    missing = [p["id"] for p in posts if f"{BASE}/p/{p['id']}.html" not in sitemap]
    need(not missing, f"sitemap 누락 기사 {len(missing)}건: {missing[:3]}")

    # 4) 보존 파일
    need(read(ROOT / "CNAME").strip() == "news.infotoday.kr", "CNAME 변경됨")
    need(read(ROOT / "ads.txt").strip() == "google.com, pub-7295173736023787, DIRECT, f08c47fec0942fa0", "ads.txt 변경됨")
    robots = read(ROOT / "robots.txt")
    need("Sitemap: https://news.infotoday.kr/sitemap.xml" in robots and "Allow: /" in robots, "robots.txt 변경됨")

    # 4-1) 정책 페이지(애드센스 대응) · 카테고리 h1
    for name, heading in (("privacy.html", "개인정보처리방침"), ("terms.html", "이용약관")):
        path = ROOT / name
        need(path.exists(), f"{name} 없음")
        if path.exists():
            page = read(path)
            need(f"<h1>{heading}</h1>" in page, f"{name}: h1 {heading} 누락")
            need(f'<loc>{BASE}/{name}</loc>' in sitemap, f"{name}: sitemap 누락")
    for path in (ROOT / "index.html", ROOT / "p" / f"{posts[0]['id']}.html"):
        page = read(path)
        need('href="/privacy.html"' in page and 'href="/terms.html"' in page, f"{path.name}: 푸터 정책 링크 누락")
    for path in (ROOT / "c").glob("*.html"):
        page = read(path)
        need(len(re.findall(r"<h1[ >]", page)) == 1, f"{path.name}: h1 이 1개가 아닙니다")

    # 5) 내부 링크 · 이미지
    missing_targets = set()
    missing_images = set()
    for p in posts:
        if p.get("img"):
            if not (ROOT / p["img"].lstrip("/")).exists():
                missing_images.add(p["id"])
    for path in [ROOT / "index.html", *(ROOT / "p").glob("*.html"), *(ROOT / "c").glob("*.html")]:
        page = read(path)
        for href in re.findall(r'href="(/[^"#]+)"', page):
            if "'" in href or "+" in href:  # 자바스크립트 템플릿 문자열
                continue
            target = href.split("?")[0]
            if target.startswith("/assets/") or target in ("/feed.xml", "/sitemap.xml", "/robots.txt"):
                if not (ROOT / target.lstrip("/")).exists():
                    missing_targets.add(target)
            elif target.startswith("/p/") or target.startswith("/c/") or target in ("/privacy.html", "/terms.html"):
                if not (ROOT / target.lstrip("/")).exists():
                    missing_targets.add(target)
    need(not missing_targets, f"깨진 내부 링크 {len(missing_targets)}건: {sorted(missing_targets)[:5]}")
    need(not missing_images, f"이미지 파일 없는 기사 {len(missing_images)}건: {sorted(missing_images)[:5]}")

    # 6) 구조화 데이터 JSON 유효성
    for path in [ROOT / "index.html", ROOT / "p" / f"{posts[0]['id']}.html"]:
        page = read(path)
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
            try:
                json.loads(block.replace("<\\/", "</"))
            except json.JSONDecodeError as exc:
                errors.append(f"{path.name}: JSON-LD 파싱 실패 ({exc})")

    # 7) 문체(뉴스 기사 전용 ~입니다/~습니다체) 점검
    #    인용문(따옴표 안)은 원문 말투를 그대로 두므로 검사에서 뺀다.
    QUOTE = re.compile(r"[\"“‘\u2018\u201c](.*?)[\"”’\u2019\u201d]")
    YO = re.compile(r"(?<![가-힣])([가-힣]{2,10}(?:해요|어요|아요|예요|이에요|드려요|하세요|보세요|세요|죠|네요|군요|거든요|더라고요|잖아요))(?=[.!?…]?\s|$)")
    BROKEN = re.compile(r"(?:합니니다|됩니니다|습니니다|습니다다|입니다다|[가-힣]엡니다|[가-힣]곱니다|니다다)")
    NOUN_OK = ("주요", "필요", "전기요", "담요", "마요", "가정요", "수요", "금요", "토요", "월요", "화요", "목요", "일요")
    yo_hits: list[str] = []
    broken_hits: list[str] = []
    for path in (ROOT / "p").glob("*.html"):
        page = read(path)
        m = re.search(r'<div class="body">(.*?)</div>\s*<div class="src">', page, re.S)
        if not m:
            continue
        body = html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
        body = QUOTE.sub(" ", body)
        for hit in YO.finditer(body):
            word = hit.group(1)
            if any(word.endswith(n) for n in NOUN_OK):
                continue
            yo_hits.append(f"{path.name}: {word}")
        for hit in BROKEN.finditer(body):
            broken_hits.append(f"{path.name}: {hit.group(0)}")
    need(not broken_hits, f"깨진 활용 {len(broken_hits)}건: {broken_hits[:5]}")
    # 개별 인용·특수 표기가 몇 건 남는 것은 경고로 두고, 문체가 다시 무너지는 수준이면 실패시킨다.
    if yo_hits:
        warnings.append(f"본문에 ~요체가 남아 있습니다 {len(yo_hits)}건(인용·고유명사 확인): {yo_hits[:5]}")
    need(len(yo_hits) <= 5, f"본문에 ~요체가 {len(yo_hits)}건 남아 문체 교정이 무너졌습니다: {yo_hits[:8]}")
    for path in [ROOT / "index.html", *(ROOT / "c").glob("*.html")]:
        page = read(path)
        for bad in ("ㅋㅋ", "ㅎㅎ", "!!", "습니니다", "엡니다"):
            if bad in page:
                errors.append(f"{path.name}: 금지 표현 '{bad}'")

    # 8) 이미지 없이 남은 기사 비율
    noimg = [p["id"] for p in posts if not p.get("img")]
    if noimg:
        warnings.append(f"썸네일 없는 기사 {len(noimg)}건(대체 이미지 사용): {noimg[:5]}")

    cfg = json.loads(read(ROOT / "scripts" / "config.json"))

    # 8) 디자인·목록 카드 (웜 아이보리 배경 #F6F3EC, 카드 2줄 요약 제거)
    need("--bg:#F6F3EC" in index, "메인 배경색(--bg:#F6F3EC)이 적용되지 않았습니다")
    need("card-excerpt" not in index, "메인 목록 카드에 2줄 요약(excerpt)이 남아 있습니다")
    for path in (ROOT / "c").glob("*.html"):
        need("card-excerpt" not in read(path), f"{path.name}: 목록 카드에 2줄 요약(excerpt)이 남아 있습니다")

    # 9) 기사 본문: 적정 분량·원문 CTA·위젯/쿠폰 짜꺼기
    junk_tokens = ("예약하기", "여기어때", "마이리얼트립", ">>할인쿠폰", "🔗", "최저가 예약하기")
    short_bodies: list[str] = []
    body_problems: list[str] = []
    for p in posts:
        page = read(ROOT / "p" / f"{p['id']}.html")
        m = re.search(r'<div class="body">(.*?)</div>', page, re.S)
        if not m:
            body_problems.append(f"{p['id']}: 본문 영역 없음")
            continue
        text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1)))).strip()
        if len(text) > 1150:
            body_problems.append(f"{p['id']}: 본문 {len(text)}자(분량 초과)")
        if len(text) < 300:
            short_bodies.append(p["id"])
        if not re.search(r"네이버 블로그 원문 전체보기|원출처 블로그에서 확인", page):
            body_problems.append(f"{p['id']}: 원문 전체보기 CTA 누락")
        for token in junk_tokens:
            if token in text:
                body_problems.append(f"{p['id']}: 본문에 위젯 짜꺼기 '{token}'")
    need(not body_problems, "기사 본문 점검 실패: " + "; ".join(body_problems[:8]))
    if short_bodies:
        warnings.append(f"본문 300자 미만 기사 {len(short_bodies)}건: {short_bodies[:5]}")

    # 10) 같은 날 같은 주제 중복 글은 카테고리 목록에 노출하지 않는다
    for c in cfg["categories"]:
        page = read(ROOT / "c" / f"{c['slug']}.html")
        for p in posts:
            if p["cat"] == c["name"] and p.get("dup"):
                need(
                    f'/p/{p["id"]}.html"' not in page,
                    f"{c['slug']}.html: 중복 글 {p['id']} 가 목록에 노출됨",
                )

    # 11) 제외·고정 카테고리
    known = {p["id"] for p in posts}
    for pid in cfg.get("exclude_ids", []):
        need(pid not in known, f"제외 대상 {pid} 가 데이터에 남아 있습니다")
        need(not (ROOT / "p" / f"{pid}.html").exists(), f"제외 대상 {pid} 페이지가 남아 있습니다")
    for pid, cat in cfg.get("category_locks", {}).items():
        found = next((p for p in posts if p["id"] == pid), None)
        if found:
            need(found["cat"] == cat, f"{pid}: 카테고리 {found['cat']} (지정값 {cat} 아님)")

    # 12) 앱테크 제외 · 카테고리 순도 · 후기 표현 금지 (2026-12-18 예나님 지시)
    cats_now = {c["name"] for c in cfg["categories"]}
    need("앱테크" not in cats_now, "카테고리에 앱테크가 남아 있습니다")
    need("앱테크" not in index, "메인 페이지에 '앱테크' 문구가 남아 있습니다")
    need(not (ROOT / "c" / "apptech.html").exists(), "c/apptech.html 이 남아 있습니다")
    for name in ("feed.xml", "rss.xml", "sitemap.xml"):
        need("앱테크" not in read(ROOT / name), f"{name} 에 앱테크가 남아 있습니다")
    bad_cat = [p["id"] for p in posts if p["cat"] not in cats_now]
    need(not bad_cat, f"카테고리 밖 기사 {len(bad_cat)}건: {bad_cat[:3]}")

    REVIEW = re.compile(r"(후기|내돈내산|솔직\s*(?:후기|리뷰)|써\s?보니|먹어\s?보니|다녀왔|실사용기)")
    review_hits: list[str] = []
    for p in posts:
        home_title = p.get("homeTitle") or ""
        if REVIEW.search(home_title):
            review_hits.append(f"{p['id']} 목록 제목: {home_title[:60]}")
        page = read(ROOT / "p" / f"{p['id']}.html")
        t = re.search(r"<title>(.*?)</title>", page)
        if t and REVIEW.search(html.unescape(t.group(1))):
            review_hits.append(f"{p['id']} 기사 제목: {html.unescape(t.group(1))[:60]}")
        d = re.search(r'<meta name="description" content="([^"]*)"', page)
        if d and REVIEW.search(html.unescape(d.group(1))):
            review_hits.append(f"{p['id']} 메타 설명: {html.unescape(d.group(1))[:60]}")
    need(not review_hits, f"제목·설명에 후기 표현 {len(review_hits)}건: {review_hits[:5]}")

    # 카테고리 페이지에는 그 카테고리 기사만 보인다.
    by_cat: dict[str, set[str]] = {}
    for p in posts:
        by_cat.setdefault(p["cat"], set()).add(p["id"])
    for c in cfg["categories"]:
        page = read(ROOT / "c" / f"{c['slug']}.html")
        for other, ids in by_cat.items():
            if other == c["name"]:
                continue
            leaked = [i for i in ids if f'/p/{i}.html"' in page]
            need(not leaked, f"{c['slug']}.html 에 '{other}' 기사 {len(leaked)}건이 섞였습니다: {leaked[:3]}")

    print(f"· 검사 기사 {len(posts)}건 / sitemap URL {len(locs)}건 / index {size:,} bytes")
    for w in warnings:
        print("  경고:", w)
    if errors:
        print("\n[실패]")
        for e in errors:
            print("  -", e)
        return 1
    print("· 검증 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
