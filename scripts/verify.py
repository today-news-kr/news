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
    sample = posts[:5] + posts[-5:]
    for p in sample:
        path = ROOT / "p" / f"{p['id']}.html"
        need(path.exists(), f"기사 페이지 없음: {path.name}")
        if not path.exists():
            continue
        page = read(path)
        expected_title = html.escape(f"{p['title']} | 인포투데이 뉴스", quote=True)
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
            elif target.startswith("/p/") or target.startswith("/c/"):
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

    # 7) 이미지 없이 남은 기사 비율
    noimg = [p["id"] for p in posts if not p.get("img")]
    if noimg:
        warnings.append(f"썸네일 없는 기사 {len(noimg)}건(대체 이미지 사용): {noimg[:5]}")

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
