#!/usr/bin/env python3
"""인포투데이 뉴스 (news.infotoday.kr) 정적 사이트 빌더.

하는 일
  1. 세 개의 네이버 블로그 공개 RSS에서 최신 글을 가져온다.
  2. 기존 data.json과 병합한다(중복 제거 · 최신순 정렬 · 카테고리 자동 분류).
  3. 기사 썸네일을 assets/img/ 로 내려받아 서빙한다(핫링크 차단 · 엑박 방지).
  4. data.json / index.html / p/{id}.html / c/{slug}.html / sitemap.xml / 404.html 을 다시 만든다.

문체
  이 사이트는 블로그가 아니라 뉴스다. 요약·본문·제목은 단정한 `~입니다 / ~습니다`체로만 쓰고,
  `~요`체·친근한 구어체·AI 상투어는 쓰지 않는다. 규칙은 scripts/STYLE.md 에 있고,
  수집·가공 단계에서 scripts/news_style.py 가 자동으로 적용한다(매일 갱신분 포함).

영구 보존 파일(CNAME, ads.txt, robots.txt)은 읽기만 하고 내용이 다르면 빌드를 중단한다.

사용법
  python3 scripts/build.py                # RSS 수집 + 전체 재생성
  python3 scripts/build.py --offline      # 네트워크 없이 현재 data.json으로 재생성
  python3 scripts/build.py --no-images    # 이미지 내려받기 생략(마크업만 확인)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import news_style  # 기사 문체 교정(~요체 → ~입니다/~습니다체, AI 상투어 제거)

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "scripts" / "config.json"
DATA_PATH = ROOT / "data.json"
IMG_DIR = ROOT / "assets" / "img"
P_DIR = ROOT / "p"
C_DIR = ROOT / "c"
CACHE_DIR = ROOT / "scripts" / "cache"
MANUAL_DIR = ROOT / "scripts" / "manual"

KST = timezone(timedelta(hours=9))
GA4_ID = "G-9CWKR9TG7Y"  # Google Analytics 4 측정 ID (news.infotoday.kr)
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
    "여행": "일본 소도시와 국내 근교까지 여행지의 코스와 숙소·교통·비용 정보를 정리합니다.",
    "경제": "연말정산과 대출, 예금·적금 금리, 연금과 투자까지 생활에 바로 닿는 경제 정보를 전합니다.",
    "리빙": "집안 관리부터 건강, 자동차, 계절 생활 수칙까지 매일 쓰는 살림 정보를 모았습니다.",
    "쇼핑": "코스트코·다이소·올리브영 등 생활 제품의 가격과 구매 기준을 비교합니다.",
}

# 기사 본문 시작 직전에 넣는 카테고리별 뉴스 큐레이션 한 줄.
# 뉴스 기사에서 1인칭 후기·정보 글로 넘어가는 지점을 부드럽게 잇는다.
CURATION_LEADS = {
    "여행": "인기 여행지의 방문 일정과 숙소·교통·비용 정보를 정리했습니다.",
    "쇼핑": "구매 판단에 필요한 제품의 가격과 성능 정보를 비교했습니다.",
    "경제": "생활 금융·경제 이슈와 실전 확인 사항을 정리했습니다.",
    "리빙": "일상에 적용할 수 있는 생활 정보를 전했습니다.",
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


# 메타 설명·RSS에 남기지 않는 블로그 체험담 표지(엄마랑·다녀왔·써보니 등).
PERSONAL_VOICE = re.compile(
    r"(엄마랑|아빠랑|부모님이랑|다녀왔|저는|제가|내가|저희|우리\s?(?:집|가족)|써\s?보|먹어\s?보|"
    r"후기|솔직|내돈내산|리뷰|샀습니다|구매했|주문했|안녕해야)"
)


def description_text(post: dict, limit: int = 150) -> str:
    """기사 메타 설명. 가이드 본문이 있으면 첫 문단, 없으면 체험담을 걷어 낸 사실 문장으로 만든다.

    뉴스 사이트의 검색 결과·RSS에 "엄마랑 다녀왔어요" 같은 블로그 후기 문장이
    그대로 노출되지 않게 하는 것이 목적이다.
    """
    guide = manual_guide_blocks(post)
    if guide:
        for kind, text in guide:
            if kind == "p" and len(text.strip()) >= 60:
                return meta_description(news_style.strip_review(text.strip()), limit)
    excerpt = clean_text(post.get("excerpt") or "")
    kept = [s for s in sentences(excerpt) if not PERSONAL_VOICE.search(s) and len(s) >= 25]
    text = " ".join(kept[:3]).strip()
    if len(text) < 40:
        text = excerpt
    return meta_description(news_style.strip_review(text), limit)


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


BODY_DROP = re.compile(
    r"^(#|함께\s*보면\s*좋은\s*정보|이웃추가|서로이웃|블로그\s*구독|카테고리\s*이동|TOP$|"
    r"목차|오늘의\s*(여행지|정보|리뷰|이슈|소식)|본문\s*기타\s*구성\s*요소)"
)
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE00-\U0000FE0F\U0000200D\U00002B00-\U00002BFF\U0001F1E6-\U0001F1FF]"
)


def clean_body_line(line: str) -> str:
    line = EMOJI_RE.sub(" ", line)
    line = line.replace("**", "")
    line = re.sub(r"\s+", " ", line).strip(" ·-—")
    return line.strip()


# ── 본문 정제: 네이버 블로그 위젯·쿠폰/예약 비교 UI 찌꺼기 ──
# 여행 글 중간·하단에 붙는 "할인 가격 보시고 갈께요"·"최저가 예약하기"·사이트 가격표 같은
# 쿠폰/광고 블록은 기사 본문에 절대 섞이지 않게 통째로 걷어낸다.
WIDGET_LINE = re.compile(
    r"(예약하기|예약\s*바로가기|예약하세요|최저가|할인\s*쿠폰|쿠폰|>>\s*할인|"
    r"여기서\s*잠깐|할인\s*(?:가격|적용)|더\s*저렴|저렴!!|비교했을|가격은\s*거의|하단의\s*할인|"
    r"할인가로|미리\s*구매|구매하고\s*가|예약하고\s*가|세일하는\s*곳|아래에서\s*(?:신청|구매|예약)|"
    r"자세히\s*보기|특가\s*보기|가격\s*비교|사이트를?\s*비교|사진\s*설명을\s*입력하세요|"
    r"이미지\s*썸네일|링크\s*복사|블로그\s*위젯|여기어때|마이리얼트립|아고다|트립닷컴|"
    r"클룩|부킹닷컴|야놀자|인터파크|하나투어|모두투어)",
    re.I,
)
PROMO_SITE = re.compile(r"^(여기어때|마이리얼트립|아고다|트립닷컴|클룩|부킹닷컴|야놀자|에어비앤비|호텔스닷컴)$")
PRICE_LINE = re.compile(r"^[→~\-–>]?\s*\d[\d,]{2,}\s*(원|엔|달러|엔화)?\s*(부터|~)?$")
PERCENT_LINE = re.compile(r"^(최대\s*)?\d{1,2}\s*%\s*(할인|적립)?$|^.{1,14}할인$")
PROMO_MARK = re.compile(r"^[🔗🔻👇👉⬇⬆🔜]")
H2_MARK = re.compile(r"^(?:\d{1,2}[.)]\s*|[①-⑳]\s*|[▶■◆●▪◼◾▸]\s*)")
SENT_END = re.compile(
    r"(?:[.!?…][\"'”’)\]]?\s*$)|"
    r"(?:(?:요|까|죠|네|네요|니다|합니다|입니다|습니다|거든요|더라고요|랍니다)[.!?…~]*\s*$)"
)
STOP_HEADING = re.compile(r"(결론|총평|마무리|정리하며|마지막|최종|솔직\s*후기|총정리|비용\s*정리|가격\s*정리|예약\s*방법)")


def is_heading(line: str, nxt: str | None = None, prev: str | None = None, first: bool = False) -> bool:
    """'1. 제목', '① …', '▶ …' 같은 번호·기호 소제목과 짧은 독립 소제목 줄을 판별한다."""
    if not line or len(line) > 46:
        return False
    m = H2_MARK.match(line)
    if m:
        body = line[m.end():].strip(" .·-—")
        if not body or len(body) > 40:
            return False
        if re.search(r"(합니다|입니다|습니다|해요|어요|아요|네요|까요|죠|니다)[.!?…]?$", body):
            return False
        return True
    if 5 <= len(line) <= 30:
        # 물음말로 끝나는 짧은 줄은 앞 문단이 끝난 뒤에 나오면 소제목이다.
        if (line.endswith("?") or re.search(r"(까|냐)\s*$", line)) and (prev is None or SENT_END.search(prev)):
            return True
    if 5 <= len(line) <= 30 and not SENT_END.search(line):
        if nxt is not None and re.match(r"^[✔•·\-–]", nxt):
            return True
        if re.search(r"(숙소|호텔|료칸|여관|총평|코스|마켓|가는\s*법|일정|가격|예약|비교|추천|정보|팁|후기)$", line):
            return True
    # 글 첫머리의 짧은 부제목(본문과 붙어 버리는 줄)
    if first and 5 <= len(line) <= 25 and not SENT_END.search(line) and not re.match(r"^(저는|제가|요즘|오늘|그런데|그래서|하지만)", line):
        return True
    return False


def strip_widgets(lines: list[str]) -> list[str]:
    """쿠폰·예약 위젯 블록(사이트명·가격표·버튼 문구)을 주변 줄까지 함께 제거한다."""
    n = len(lines)
    drop = [False] * n

    def widgetish(i: int) -> bool:
        l = lines[i]
        if WIDGET_LINE.search(l) or PROMO_SITE.match(l):
            return True
        if PRICE_LINE.match(l) or PERCENT_LINE.match(l) or PROMO_MARK.match(l):
            return True
        if re.match(r"^[><]{2}", l):
            return True
        return False

    for i in range(n):
        if widgetish(i):
            drop[i] = True

    # 목차 블록: '목차' 뒤의 번호 목록은 소제목이 아니라 목차이므로 통째로 버린다.
    for i in range(n):
        if re.match(r"^목\s*차", lines[i]):
            drop[i] = True
            j = i + 1
            while j < n and j < i + 22 and re.match(r"^\d{1,2}\.\s*\S{2,}", lines[j]):
                drop[j] = True
                j += 1

    def expandable(j: int) -> bool:
        l = lines[j]
        if is_heading(l, lines[j + 1] if j + 1 < n else None):
            return False
        if re.search(r"[.!?]$", l) or SENT_END.search(l):
            return False
        if len(l) <= 16 or l.endswith("원") or "%" in l or l.startswith("→"):
            return True
        return widgetish(j)

    for i in range(n):
        if not drop[i]:
            continue
        j = i - 1
        steps = 0
        while j >= 0 and steps < 8 and not drop[j] and expandable(j):
            drop[j] = True
            j -= 1
            steps += 1
        j = i + 1
        steps = 0
        while j < n and steps < 8 and not drop[j] and expandable(j):
            drop[j] = True
            j += 1
            steps += 1

    return [l for i, l in enumerate(lines) if not drop[i]]


def drop_table_runs(lines: list[str]) -> list[str]:
    """표(셀)가 줄단위로 쪼개져 들어온 짧은 파편 묶음(4줄 이상)을 걷어낸다."""
    out: list[str] = []
    n = len(lines)
    i = 0
    while i < n:
        j = i
        while (
            j < n
            and len(lines[j]) <= 12
            and not SENT_END.search(lines[j])
            and not is_heading(lines[j], lines[j + 1] if j + 1 < n else None)
        ):
            j += 1
        if j - i >= 4:
            i = j
            continue
        out.extend(lines[i:j] if j > i else [lines[i]])
        i = j if j > i else i + 1
    return out


GUIDE_MARK = "■"
GUIDE_BULLET = re.compile(r"^[•·▪▫◦‣-]\s*")


def manual_guide_blocks(post: dict) -> list[tuple[str, str]]:
    """손으로 쓴 홈페이지형 가이드(scripts/manual/{id}.txt)를 블록으로 읽는다.

    `■ 소제목` = h2, `• 불릿` = li, 나머지 줄 = p. 가이드 파일은 사람이 확정한
    원고라서 블로그 찌꺼기 제거·문체 자동 변환·분량 자르기를 거치지 않는다.
    """
    path = MANUAL_DIR / f"{post['id']}.txt"
    if not path.exists():
        return []
    raw = path.read_text(encoding="utf-8")
    if GUIDE_MARK not in raw:
        return []
    blocks: list[tuple[str, str]] = []
    for ln in raw.split("\n"):
        line = ln.strip()
        if not line:
            continue
        if line.startswith(GUIDE_MARK):
            head = line.lstrip(GUIDE_MARK).strip(" ·-—")
            if head:
                blocks.append(("h2", head))
            continue
        if GUIDE_BULLET.match(line) and not re.match(r"^-?\d", line):
            item = GUIDE_BULLET.sub("", line).strip()
            if item:
                blocks.append(("li", item))
            continue
        blocks.append(("p", re.sub(r"\s+", " ", line)))
    return blocks


def build_article_blocks(lines: list[str]) -> list[tuple[str, str]]:
    """정제된 줄들을 (소제목 h2 / 문단 p) 블록으로 묶는다."""
    blocks: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if buf:
            text = re.sub(r"\s+", " ", " ".join(buf)).strip()
            if text:
                blocks.append(("p", text))
            buf = []

    n = len(lines)
    for i, line in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < n else None
        prev = lines[i - 1] if i > 0 else None
        if is_heading(line, nxt, prev, first=(i == 0)):
            flush()
            blocks.append(("h2", H2_MARK.sub("", line).strip(" .·-—")))
            continue
        buf.append(line)
        joined = " ".join(buf)
        if SENT_END.search(line) and (len(joined) >= 90 or len(buf) >= 3):
            flush()
        elif len(joined) >= 260:
            flush()
    flush()
    return blocks


def split_to_fit(text: str, budget: int) -> str:
    """긴 문단을 문장 단위로 예산 안에서 잘라 준다."""
    parts = re.split(r"(?<=[.!?…])\s+", text)
    out = ""
    for p in parts:
        if out and len(out) + 1 + len(p) > budget:
            break
        out = (out + " " + p).strip() if out else p
    return out


def collapse_toc_runs(blocks: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """본문 앞머리에 소제목만 연달아 나열된 목차 블록(같은 제목이 뒤에서 반복)은 버린다."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(blocks)
    while i < n:
        if blocks[i][0] != "h2":
            out.append(blocks[i])
            i += 1
            continue
        j = i
        while j < n and blocks[j][0] == "h2":
            j += 1
        if j - i >= 3:
            out.append(blocks[j - 1])  # 목차 나열 → 실제 첫 소제목만 남긴다
        else:
            out.extend(blocks[i:j])
        i = j
    return out


def select_blocks(
    blocks: list[tuple[str, str]],
    min_chars: int = 950,
    max_chars: int = 1100,
    stop_floor: int = 420,
) -> tuple[list[tuple[str, str]], int]:
    """도입 + 소제목 2~3개가 자연스럽게 읽히는 950~1,100자까지 남기고,
    결론·총평 같은 결정적 대목(마지막 소제목) 직전에서 끊는다.

    문단 경계에서 끊는 것이 기본이고, 아직 min_chars 에 못 미친 채 문단 하나가
    max_chars 를 넘길 때만 문장 단위로 잘라 채운다.
    """
    out: list[tuple[str, str]] = []
    total = 0
    # 소제목 뒤에 남은 본문 양(결론·총평이 진짜 마무리 구간인지 판단)
    suffix = [0] * (len(blocks) + 1)
    for i in range(len(blocks) - 1, -1, -1):
        suffix[i] = suffix[i + 1] + len(blocks[i][1])
    for i, (kind, text) in enumerate(blocks):
        if kind == "h2":
            if total >= max_chars:
                break
            # 마무리 구간(소제목 뒤 본문이 얼마 남지 않은 경우)의 결론·총평 소제목 앞에서는
            # 분량이 모자라도 더 들어가지 않는다(반전·결말 노출 방지).
            if total >= stop_floor and STOP_HEADING.search(text) and suffix[i] < 500:
                break
            out.append((kind, text))
            total += len(text)
            continue
        if total + len(text) > max_chars:
            if total < min_chars:
                take = split_to_fit(text, max_chars - total)
                # 문장 단위로 잘랐을 때만 채우고, 예산을 넘는 통짜 문단은 넣지 않는다.
                if 80 <= len(take) <= max_chars - total:
                    out.append(("p", take))
                    total += len(take)
            break
        out.append((kind, text))
        total += len(text)
    while out and out[-1][0] == "h2":
        out.pop()
    return out, total


def load_body(post: dict) -> list[str]:
    manual = MANUAL_DIR / f"{post['id']}.txt"
    path = manual if manual.exists() else CACHE_DIR / f"{post['id']}.txt"
    if path.exists():
        lines = []
        for ln in path.read_text(encoding="utf-8").split("\n"):
            ln = clean_body_line(ln.strip())
            if not ln or BODY_DROP.match(ln):
                continue
            if not re.search(r"[0-9A-Za-z가-힣]", ln):
                continue
            lines.append(ln)
        lines = drop_table_runs(strip_widgets(lines))
        if len(" ".join(lines)) >= 120:
            # 블로그 원문의 ~요체·구어체를 뉴스 기사체로 바꾼 문장만 남긴다.
            # 줄 단위로 문체를 바꾸고, 상투어 문장을 걷어낸 자리에 남은 문장 조각도 함께 지운다.
            out: list[str] = []
            for ln in lines:
                conv = news_style.finish_sentence(news_style.rewrite(ln))
                if not conv:
                    # 버려진 줄 앞에 문장이 끝나지 않은 조각이 있으면 그 조각도 버린다.
                    if out and not news_style.ends_sentence(out[-1]):
                        out.pop()
                    continue
                out.append(conv)
            while out and not news_style.ends_sentence(out[-1]):
                out.pop()
            return out
    return []


def guide_title(post: dict, cfg: dict | None = None) -> str:
    """가이드 변환 글의 확정 제목(scripts/config.json: guide_titles[글번호]).

    네이버 원문 제목과 어순·단어가 겹치지 않게 새로 쓴 제목이라 원제목보다 우선한다.
    """
    cfg = cfg if cfg is not None else _cached_config()
    return str((cfg.get("guide_titles") or {}).get(post.get("id"), "") or "").strip()


_CFG_CACHE = None


def _cached_config() -> dict:
    global _CFG_CACHE
    if _CFG_CACHE is None:
        _CFG_CACHE = read_json(CONFIG_PATH, {}) or {}
    return _CFG_CACHE


def short_title(post: dict, cfg: dict) -> str:
    """목록 카드·기사 h1에 쓰는 제목.

    가이드 확정 제목 → 글번호별 지정 제목(title_overrides) → 홈판 제목(HOME_TITLES) → 원제목 순.
    h1과 카드가 같은 제목을 쓰도록 기사 페이지도 이 함수를 쓴다.
    """
    mapped = (
        guide_title(post, cfg)
        or (cfg.get("title_overrides") or {}).get(post.get("id"))
        or cfg.get("home_titles", {}).get(post["title"])
    )
    return news_style.rewrite_title((mapped or post["title"]).strip())


def display_title(post: dict) -> str:
    """기사 페이지 h1·메타·og:title 제목(카드와 같은 제목)."""
    return short_title(post, _cached_config())


def _title_key(text: str) -> str:
    """비교용 제목 키: 공백·문장부호·특수문자를 지우고 소문자로 맞춘다."""
    return re.sub(r"[^0-9A-Za-z가-힣]", "", text or "").lower()


def _strip_title_prefix(text: str, title: str) -> str | None:
    """문단이 제목으로 시작하면 그 앞부분을 걷어 낸 나머지를 돌려준다(아니면 None).

    공백·문장부호는 무시하고 글자만 맞춰 보고, 실제 원문에서 제목이 끝나는 지점을 찾는다.
    """
    key = _title_key(title)
    if len(key) < 4:
        return None
    norm: list[str] = []
    pos: list[int] = []
    for i, ch in enumerate(text):
        if re.match(r"[0-9A-Za-z가-힣]", ch):
            norm.append(ch.lower())
            pos.append(i)
    if len(norm) < len(key) or "".join(norm[: len(key)]) != key:
        return None
    return text[pos[len(key) - 1] + 1 :]


FRAGMENT_HEAD = re.compile(
    r"(?:으로|로서|로써|에서|에게|부터|까지|에는|으로는|에서는|이라고|라고|은|는|이|가|을|를|와|과|도|만|처럼|보다|"
    r"면서|며|고|면|려면|려고|지만|는데|은데|어서|아서|해서|하니|내어|보니|다가|거나|도록|수|줄|지|게|건|걸|데)$"
)


def merge_fragment_headings(blocks: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """줄바꿈 때문에 문장 앞머리가 소제목으로 잘린 경우 다음 문단과 다시 붙인다."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(blocks):
        kind, text = blocks[i]
        if kind == "h2" and i + 1 < len(blocks) and blocks[i + 1][0] == "p":
            if (
                text.endswith((",", "·", "및"))
                or re.search(r"(이나|또는|,)", text)
                or (len(text) <= 32 and FRAGMENT_HEAD.search(text))
            ):
                out.append(("p", (text.rstrip(",· ") + " " + blocks[i + 1][1]).strip()))
                i += 2
                continue
        out.append((kind, text))
        i += 1
    return out


def dedupe_first_block(blocks: list[tuple[str, str]], title: str) -> list[tuple[str, str]]:
    """본문 첫 블록에 기사 제목이 한 번 더 반복되면 걷어 낸다.

    제목만 덩그러니 반복된 소제목·문단은 통째로 버리고, 제목 뒤에 실제 내용이
    이어지는 문단은 중복된 제목 부분만 지우고 나머지를 살린다.
    """
    if not blocks:
        return blocks
    kind, text = blocks[0]
    rest = _strip_title_prefix(text, title)
    if rest is not None:
        rest = re.sub(r"\s+", " ", rest).strip(" .,!?·…\"'“”‘’()[]<>-—|:/~")
        if len(re.sub(r"[^0-9A-Za-z가-힣]", "", rest)) >= 15:
            return [(kind, rest)] + blocks[1:]
        return blocks[1:]
    # 제목 앞부분만 잘라 쓴 소제목·짧은 문단도 제목 반복으로 본다.
    a, b = _title_key(text), _title_key(title)
    if a and b and len(a) >= 6 and b.startswith(a):
        if kind == "h2" or len(a) <= len(b) * 0.6:
            return blocks[1:]
    if kind == "h2" and a and a == b:
        return blocks[1:]
    if kind == "h2" and a and b and len(text) <= len(title) * 1.2:
        if SequenceMatcher(None, a, b).ratio() >= 0.8:
            return blocks[1:]
    return blocks
    return blocks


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


def fetch_post_list(blog_id: str, pages: int = 2) -> list[dict]:
    """네이버 블로그 모바일 목록 API로 RSS(최신 50건) 밖의 최근 글까지 모은다."""
    out: list[dict] = []
    for page in range(1, max(1, pages) + 1):
        url = (
            f"https://m.blog.naver.com/api/blogs/{blog_id}/post-list"
            f"?categoryNo=0&itemCount=24&page={page}"
        )
        try:
            raw = http_get(url, timeout=25, retries=2)
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 목록 수집 실패 {blog_id} p{page}: {exc}")
            break
        items = (data.get("result") or {}).get("items") or []
        if not items:
            break
        for it in items:
            log_no = str(it.get("logNo") or "").strip()
            title = clean_text(it.get("titleWithInspectMessage") or "")
            if not log_no or not title:
                continue
            ts_ms = int(it.get("addDate") or 0)
            if ts_ms > 10**11:
                dt = datetime.fromtimestamp(ts_ms / 1000, KST)
            elif ts_ms:
                dt = datetime.fromtimestamp(ts_ms, KST)
            else:
                dt = datetime.now(KST)
            thumb = html.unescape(it.get("thumbnailUrl") or "")
            if thumb.startswith("http://"):
                thumb = "https://" + thumb[len("http://"):]
            out.append(
                {
                    "blog": blog_id,
                    "title": title,
                    "url": f"https://blog.naver.com/{blog_id}/{log_no}",
                    "date": dt.strftime("%Y-%m-%d"),
                    "ts": int(dt.timestamp()),
                    "excerpt": clean_text(it.get("briefContents") or ""),
                    "imgRemote": thumb if thumb.startswith("https://") else "",
                    "tags": [],
                }
            )
        if len(items) < 24:
            break
        time.sleep(0.25)
    return out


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
def kw_hit(kw: str, low: str) -> bool:
    """키워드 매칭. 한글 키워드는 단어 앞 경계를 본다('포토스팟' 속 '토스' 같은 우연 일치 방지)."""
    k = str(kw).lower().strip()
    if not k:
        return False
    if re.search(r"[가-힣]", k):
        return re.search(r"(?<![가-힣])" + re.escape(k), low) is not None
    return k in low


def blocked_title(cfg: dict, title: str) -> bool:
    """사이트에서 다루지 않는 글(앱테크·퀴즈·포인트·운세 등)인지 본다.

    예나님 지시(2026-12-18): "각 카테고리별로 그 카테고리에 맞는 내용만 들어가야 되고
    앱테크나 이런 건 다 빼" — 퀴즈 정답·포인트 적립·운세 같은 앱테크성 글은
    수집·분류 단계에서 막아 data.json·목록·사이트맵·RSS에 들어오지 않는다.
    """
    low = (title or "").lower()
    return any(kw_hit(k, low) for k in (cfg.get("blocked") or {}).get("title_any", []))


def classify(cfg: dict, blog: str, title: str) -> str:
    """제목 키워드 점수 + 블로그 성격 + 우선 규칙으로 분류한다.

    - 데일리 앱테크(토스·퀴즈·운세·환율·금시세) 글은 블로그와 상관없이 항상 앱테크.
    - 제품 추천·리뷰·내돈내산 글(브랜드/제품명 + 리뷰 신호)은 여행·경제·리빙에 두지 않고 쇼핑.
    - 그 외에는 키워드 점수(중요 키워드 3점, '추천·후기·가격' 같은 약한 키워드 1점)
      + 블로그 기본 카테고리(2점)로 정한다.
    """
    rules = cfg["category_rules"]
    blogs = cfg["blogs"]
    if blocked_title(cfg, title):
        return ""  # 앱테크성 글은 어느 카테고리에도 넣지 않고 버린다
    default_cat = blogs[blog]["default_cat"]
    low = title.lower()

    for ov in cfg.get("category_overrides", []):
        if any(kw_hit(k, low) for k in ov.get("any", [])):
            return ov["cat"]

    if any(kw_hit(b, low) for b in cfg.get("product_brands", [])):
        return "쇼핑"
    # '청소법·보관법·버리는 법' 같은 살림 방법 글은 제품명이 있어도 리빙에 둔다.
    howto = any(kw_hit(k, low) for k in cfg.get("howto_keywords", []))
    items = cfg.get("product_items", [])
    signals = cfg.get("product_signals", [])
    if not howto and any(kw_hit(i, low) for i in items) and any(kw_hit(s, low) for s in signals):
        return "쇼핑"

    strong_travel = ("여행", "호텔", "숙소", "료칸", "온천", "항공", "공항", "숙박", "풀빌라", "자쿠지", "버스투어", "객실", "1박", "2박")
    travel_blog = blog == "rkwhr83"
    weak = {str(k).lower() for k in cfg.get("shopping_weak_keywords", [])}

    scores = {c: 0 for c in rules}
    for cat, keywords in rules.items():
        for kw in keywords:
            if not kw_hit(kw, low):
                continue
            if cat == "여행" and not travel_blog and kw not in strong_travel:
                continue
            if cat == "경제" and travel_blog and kw not in ("금시세", "주식", "증시", "코스피", "연말정산", "대출", "금리", "세금"):
                continue
            scores[cat] += 1 if kw.lower() in weak else 3
    scores[default_cat] = scores.get(default_cat, 0) + 2
    best = max(scores, key=lambda c: (scores[c], c == default_cat))
    return best


# 같은 날 세 블로그가 같은 주제(일일 퀴즈·운세·환율 등)를 함께 올리는 경우,
# 목록 첫 화면에서는 가장 최근 글 하나만 보여 주고 나머지는 '중복 주제'로 표시한다.
SERIES_RULES = (
    ("토스박스", ("박스 쌓기", "박스쌓기")),
    ("토스퀴즈", ("토스", "두근두근")),
    ("리워드퀴즈", ("케이뱅크", "모니모", "카카오뱅크", "카뱅", "카카오페이", "오퀴즈")),
    ("운세", ("운세", "띠별", "별자리")),
    ("환율", ("환율", "엔화", "환테크", "달러")),
    ("금시세", ("금시세", "은시세", "순금")),
    ("포인트", ("포인트", "출석", "적립")),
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


BODY_IMG_RE = re.compile(
    r'<img[^>]+?(?:data-lazy-src|data-src|src)="(https://[^"\'<>\\]*pstatic\.net[^"\'<>\\]*)"',
    re.I,
)


def body_image_urls(blog: str, url: str) -> list[str]:
    """네이버 블로그 모바일 본문에 들어간 사진 URL을 순서대로 뽑는다."""
    log_no = url_log_no(url)
    if not log_no:
        return []
    page = http_get(f"https://m.blog.naver.com/{blog}/{log_no}", timeout=25, retries=2)
    text = page.decode("utf-8", errors="replace")
    urls: list[str] = []
    for m in BODY_IMG_RE.finditer(text):
        u = html.unescape(m.group(1)).split("?")[0]
        if "postfiles.pstatic.net" not in u and "blogfiles.pstatic.net" not in u:
            continue
        if u.lower().endswith(".gif") or u in urls:
            continue
        urls.append(u)
    return urls


def probe_image(raw: bytes):
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            return im.size
    except Exception:  # noqa: BLE001
        return None


BANNER_HINTS = re.compile(
    r"(vevent|event|banner|coupon|sticker|advert|쿠폰|안내|공지|배너|이벤트|스티커|상품권|할인|광고)",
    re.I,
)


def thumb_overrides() -> dict:
    """검수로 확정한 글별 대표 사진(scripts/manual/thumbs.json: id → 이미지 URL)."""
    data = read_json(MANUAL_DIR / "thumbs.json", {})
    return data if isinstance(data, dict) else {}


def _fetch_photo(url: str) -> bytes | None:
    for suffix in ("", "?type=w966", "?type=w800"):
        try:
            raw = http_get(url + suffix, timeout=25, retries=1)
        except Exception:  # noqa: BLE001
            continue
        if len(raw) < 8000:
            continue
        size = probe_image(raw)
        if not size:
            continue
        # 카드(16:9)에 넣을 수 있는 가로 사진만 쓴다. 세로·정사각 썸네일은 제외.
        if size[0] < 520 or size[0] < size[1] * 1.12:
            continue
        return raw
    return None


# ── 썸네일: 글자 없는 실사만 쓴다 (전 카테고리 공통) ──────────────────
# 네이버 블로그 글은 1번째 이미지가 제목 카드(글자 박힌 카드)이고, 본문에도
# 퀴즈 정답 카드·환율표 카드·제휴 쿠폰 배너가 섞여 있다. 카드형 글은 이미지가
# 전부 카드라서 본문에서 쓸 만한 실사를 찾지 못하면 카테고리 기본 실사로 채운다.
NOTICE_PATTERNS = (
    "자세한 정보는", "자세한 내용은", "아래의 링크", "아래 링크", "링크를 확인",
    "확인해주세요", "확인해 주세요", "포스텔", "쿠폰 받으러", "최저가로",
    "지금 바로 확인", "예약하러 가기", "할인 쿠폰", "쿠폰팩", "제휴", "배너",
    "이벤트 참여", "프로모션", "광고입니다", "공지사항",
)
# 여러 글에서 같은 크기로 반복되는 제휴·이벤트 카드의 원본 크기
BANNER_SIZES = {
    (1288, 1221), (1254, 1254), (503, 301),
    (1272, 999), (926, 668), (926, 669), (1080, 1350),
}
# 파일 이름에 이런 말이 들어가면 카드·배너로 본다
CARD_URL_HINTS = ("card_", "card1", "card2", "card3", "card4", "/thumb.jpg", "vevent")

SE_COMPONENT_RE = re.compile(r'<div class="se-component ([^"]*)"')
SE_SRC_RE = re.compile(r'"src"\s*:\s*"([^"]+)"', re.S)
SE_W_RE = re.compile(r'"originalWidth"\s*:\s*"(\d+)"')
SE_H_RE = re.compile(r'"originalHeight"\s*:\s*"(\d+)"')
SE_P_RE = re.compile(r'<p[^>]*class="se-text-paragraph[^"]*"[^>]*>(.*?)</p>', re.S)


def post_image_meta(blog: str, url: str, pid: str, allow_network: bool = True) -> list[dict]:
    """글 본문 이미지를 순서대로 [{src, w, h, prev}]로 돌려준다(scripts/cache/{id}.imgs.json 캐시)."""
    cache = CACHE_DIR / f"{pid}.imgs.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:  # noqa: BLE001
            pass
    log_no = url_log_no(url or "")
    if not allow_network or not log_no:
        return []
    try:
        page = http_get(f"https://m.blog.naver.com/{blog}/{log_no}", timeout=25, retries=2)
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 본문 이미지 수집 실패 {pid}: {exc}")
        return []
    text = page.decode("utf-8", errors="replace")
    cut = text.find("se-main-container")
    if cut > 0:
        text = text[cut:]
    images: list[dict] = []
    last_text = ""
    for part in re.split(r'(?=<div class="se-component )', text)[1:]:
        m = SE_COMPONENT_RE.match(part)
        first = (m.group(1).split()[0] if m else "")
        if "se-image" in first:
            sm = SE_SRC_RE.search(part)
            if not sm:
                continue
            wm, hm = SE_W_RE.search(part), SE_H_RE.search(part)
            images.append({
                "src": html.unescape(sm.group(1)),
                "w": int(wm.group(1)) if wm else 0,
                "h": int(hm.group(1)) if hm else 0,
                "prev": last_text,
            })
            continue
        if first in ("se-text", "se-quotation"):
            pieces = []
            for para in SE_P_RE.findall(part):
                line = re.sub(r"<br\s*/?>", " ", para)
                line = re.sub(r"<[^>]+>", "", line)
                line = re.sub(r"\s+", " ", html.unescape(line)).strip()
                if line:
                    pieces.append(line)
            joined = " ".join(pieces)
            if joined:
                last_text = joined[:160]
    if images:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        write_text(cache, json.dumps(images, ensure_ascii=False))
    return images


def clean_photo_candidates(imgs: list[dict]) -> list[tuple[float, int, str]]:
    """제목 카드·쿠폰 배너·글자 카드를 걸러 낸 '실사' 후보를 점수순으로."""
    out: list[tuple[float, int, str]] = []
    for i, im in enumerate(imgs):
        src = (im.get("src") or "").strip()
        w, h = int(im.get("w") or 0), int(im.get("h") or 0)
        if i == 0 or not src or not h:
            continue  # 1번째는 제목 카드
        if w < 700:
            continue
        ar = w / h
        if ar < 1.25 or ar > 2.4:
            continue  # 세로(4:5)·정사각(1:1)은 카드다
        if (w, h) in BANNER_SIZES:
            continue
        low = urllib.parse.unquote(src).lower()
        if any(k in low for k in CARD_URL_HINTS) or BANNER_HINTS.search(low):
            continue
        if any(p in (im.get("prev") or "") for p in NOTICE_PATTERNS):
            continue
        score = 0.0
        if 1.4 <= ar <= 1.85:
            score += 3.0
        elif 1.25 <= ar < 1.4 or 1.85 < ar <= 2.1:
            score += 1.5
        if w >= 1200:
            score += 2.0
        elif w >= 900:
            score += 1.5
        score -= min(1.5, (i - 1) * 0.15)
        out.append((score, i, src))
    out.sort(key=lambda t: (-t[0], t[1]))
    return out


def looks_like_text_card(raw: bytes) -> bool:
    """글자가 빽빽한 카드(제품 특징표·퀴즈 정답·환율표)를 걸러낸다.

    흰 배경 비율이 높고, 작은 글자 조각(연결 성분)이 많은 이미지를 카드로 본다.
    사진은 글자 조각이 적고, 간판이 큰 매장 사진은 흰 배경 비율이 낮아 걸리지 않는다.
    Pillow만으로 동작한다(연결 성분은 직접 라벨링).
    """
    try:
        from PIL import Image  # type: ignore

        im = Image.open(io.BytesIO(raw)).convert("L")
        w, h = im.size
        W = 220
        im = im.resize((W, max(1, round(h * W / w))))
        px = im.load()
        W2, H2 = im.size
        dark = [[px[x, y] < 110 for x in range(W2)] for y in range(H2)]
        white = sum(1 for y in range(H2) for x in range(W2) if px[x, y] > 243) / (W2 * H2)
        if white <= 0.5:
            return False
        seen = [[False] * W2 for _ in range(H2)]
        small = 0
        for y in range(H2):
            for x in range(W2):
                if not dark[y][x] or seen[y][x]:
                    continue
                stack = [(x, y)]
                seen[y][x] = True
                area = 0
                minx = maxx = x
                miny = maxy = y
                while stack:
                    cx, cy = stack.pop()
                    area += 1
                    if cx < minx:
                        minx = cx
                    if cx > maxx:
                        maxx = cx
                    if cy < miny:
                        miny = cy
                    if cy > maxy:
                        maxy = cy
                    for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                        if 0 <= nx < W2 and 0 <= ny < H2 and dark[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = True
                            stack.append((nx, ny))
                if 2 <= area <= 45 and (maxy - miny + 1) <= 9 and (maxx - minx + 1) <= 12:
                    small += 1
        return small > 40
    except Exception:  # noqa: BLE001
        return False


def category_image(post: dict) -> str:
    """쓸 만한 실사가 하나도 없을 때 쓰는 카테고리 기본 실사(scripts/manual/category_images.json)."""
    table = read_json(MANUAL_DIR / "category_images.json", {})
    pool = table.get(post.get("cat") or "") if isinstance(table, dict) else []
    if not pool:
        return ""
    pid = post["id"]
    pick = pool[int(hashlib.md5(pid.encode("utf-8")).hexdigest(), 16) % len(pool)]
    src = ROOT / str(pick).lstrip("/")
    if not src.exists():
        return ""
    dest = IMG_DIR / f"{pid}.jpg"
    shutil.copyfile(src, dest)
    post["img"] = f"/assets/img/{pid}.jpg"
    size = probe_image(dest.read_bytes())
    if size:
        post["imgW"], post["imgH"] = size
    post["imgFrom"] = "library"
    post["imgTries"] = 0
    return "library"


def refresh_thumbnail(post: dict, allow_network: bool = True) -> str:
    """썸네일을 '글자 없는 실사'로 맞춘다. 바꿨으면 body/manual/library, 그대로면 ''."""
    pid = post["id"]
    dest = IMG_DIR / f"{pid}.jpg"
    if post.get("imgFrom") in ("body", "manual", "verified", "library"):
        return ""  # 이미 실사로 확정된 글은 건드리지 않는다

    override = thumb_overrides().get(pid)
    if override:
        raw = _fetch_photo(str(override)) if allow_network else None
        if raw is not None:
            size = normalize_image(raw, dest)
            post["img"] = f"/assets/img/{pid}.jpg"
            if size:
                post["imgW"], post["imgH"] = size
            post["imgFrom"] = "manual"
            post["imgTries"] = 0
            return "manual"
        return ""

    imgs = post_image_meta(post["blog"], post.get("url") or "", pid, allow_network=allow_network)
    for _score, _idx, src in clean_photo_candidates(imgs)[:4]:
        raw = _fetch_photo(src)
        if raw is None:
            continue
        if looks_like_text_card(raw):
            continue  # 글자가 빽빽한 스펙·정답 카드
        size = normalize_image(raw, dest)
        if not dest.exists() or dest.stat().st_size < 2000:
            continue
        post["img"] = f"/assets/img/{pid}.jpg"
        if size:
            post["imgW"], post["imgH"] = size
        post["imgFrom"] = "body"
        post["imgTries"] = 0
        return "body"

    # 본문이 전부 카드인 글(일일 퀴즈·환율표 등)은 카테고리 실사로 채운다.
    return category_image(post)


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
    elif "type=" not in remote:
        # 네이버 썸네일은 크기 지정 파라미터가 없으면 404 를 리턴한다.
        candidates.insert(0, remote + "?type=w966")
        candidates.append(remote + "?type=w2")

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
    # 요약문도 기사 문체로 교정한다(메타 설명·검색 목록에 그대로 노출되는 글).
    post["excerpt"] = news_style.rewrite(clean_text(post.get("excerpt") or ""))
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
    # 사용자가 직접 지정한 카테고리(고정) → 그 외에는 최신 분류 규칙으로 계산
    locks = cfg.get("category_locks", {})
    valid = [c["name"] for c in cfg["categories"]]
    if post["id"] in locks:
        post["cat"] = locks[post["id"]]
        post["catLocked"] = True
    elif not post.get("catLocked") or post.get("cat") not in valid:
        post["cat"] = classify(cfg, post["blog"], post["title"])
    # 문을 닫은 글(앱테크·퀴즈·운세)은 고정 카테고리보다 우선해 내보내지 않는다.
    if post["cat"] not in valid:
        post["cat"] = ""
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
        if not post["cat"]:
            continue  # 앱테크성 글은 처음부터 데이터에 넣지 않는다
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
                "imgFrom": p.get("imgFrom") or "",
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


# ────────────────────────────── 제휴 배너 ──────────────────────────────
def banner_group(cfg: dict, cat: str) -> tuple[dict, list[dict]]:
    """카테고리 이름 → (배너 그룹 설정, 실제로 그릴 배너 목록).

    scripts/config.json 의 banners.categories 로 카테고리와 그룹을 잇고,
    그룹 items 에 {title, url, desc, cta, tag, slot, tone} 를 한 줄 추가하면
    그 카테고리 기사 사이드바와 카테고리 페이지에 바로 노출된다.
    제휴 링크가 아직 없는 항목(url 비어 있음)은 임의로 만들지 않고 건너뛴다.
    """
    bconf = cfg.get("banners") or {}
    gname = (bconf.get("categories") or {}).get(cat) or ""
    group = (bconf.get("groups") or {}).get(gname) or {}
    items: list[dict] = []
    for it in group.get("items") or []:
        if not str(it.get("url") or "").strip():
            continue
        if it.get("enabled") is False:
            continue
        items.append(it)
    return group, items


def banners_inner(cfg: dict, cat: str) -> str:
    """여행·쇼핑·리빙 페이지 사이드바에 들어갈 제휴 배너 묶음(없으면 빈 문자열)."""
    group, items = banner_group(cfg, cat)
    if not items:
        return ""

    cards: list[str] = []
    for it in items:
        main = str(it.get("slot") or "") == "main"
        tone = re.sub(r"[^a-z0-9-]", "", str(it.get("tone") or "").lower())
        cls = "bn bn-main" if main else "bn"
        if tone:
            cls += f" bn-tone-{tone}"
        desc = str(it.get("desc") or "").strip()
        cards.append(
            f'<a class="{cls}" href="{esc(it["url"].strip())}" target="_blank" rel="sponsored nofollow noopener">'
            f'<span class="bn-tag">{esc(it.get("tag") or "제휴")}</span>'
            f'<span class="bn-title">{esc(it.get("title") or "")}</span>'
            + (f'<span class="bn-desc">{esc(desc)}</span>' if desc else "")
            + f'<span class="bn-btn">{esc(it.get("cta") or "자세히 보기")} →</span>'
            + "</a>"
        )

    note = str(group.get("disclosure") or "").strip()
    return (
        f'<p class="bn-head">{esc(group.get("label") or "할인 혜택")}</p>'
        f'<div class="bn-list">{"".join(cards)}</div>'
        + (f'<p class="bn-note">{esc(note)}</p>' if note else "")
    )


def img_tag(post: dict, cls: str = "", eager: bool = False) -> str:
    src = post.get("img") or "/assets/img/fallback.svg"
    alt = esc(display_title(post))
    loading = 'loading="eager" fetchpriority="high"' if eager else 'loading="lazy"'
    dims = ""
    if post.get("imgW") and post.get("imgH"):
        dims = f' width="{post["imgW"]}" height="{post["imgH"]}"'
    return (
        f'<img src="{esc(src)}" alt="{alt}"{dims} {loading} decoding="async" '
        f'referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'/assets/img/fallback.svg\'">'
    )


def card_html(post: dict, cfg: dict, eager: bool = False, extra: bool = False) -> str:
    """목록 카드: 썸네일 + 카테고리 뱃지 + 굵은 제목 + 날짜만. 요약(excerpt)은 화면에 노출하지 않는다."""
    title = short_title(post, cfg)
    classes = "card" + (" extra" if extra else "")
    return (
        f'<a class="{classes}" href="/p/{esc(post["id"])}.html" aria-label="{esc(short_title(post, cfg))}">'
        f'<span class="card-img">{img_tag(post, eager=eager)}</span>'
        f'<span class="card-meta">{chip(post["cat"], cfg)}<time datetime="{esc(post["date"])}">{esc(fmt_date_ko(post["date"]))}</time></span>'
        f'<span class="card-title">{esc(title)}</span>'
        + "</a>"
    )


ADS = "ca-pub-7295173736023787"


def head_common(cfg: dict, ads: bool = True) -> str:
    ads_script = (
        f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={ADS}" crossorigin="anonymous"></script>'
        if ads
        else ""
    )
    return f"""<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light">
<script async src="https://www.googletagmanager.com/gtag/js?id={GA4_ID}"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){{dataLayer.push(arguments);}}
  gtag('js', new Date());
  gtag('config', '{GA4_ID}');
</script>
<meta name="google-adsense-account" content="{ADS}">
{ads_script}
<link rel="icon" href="/assets/img/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/assets/img/logo.png">
<meta name="theme-color" content="#F6F3EC">
<link rel="alternate" type="application/rss+xml" title="{html.escape(cfg['site']['name'])}" href="{cfg['site']['domain']}/rss.xml">"""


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
--ink:#18181B;--muted:#6B675E;--line:#E6E0D4;--bg:#F6F3EC;--surface:#FFFFFF;--soft:#F2EDE3;
--accent:#037A3B;--accent-soft:#E6F2EA;
--travel:#0f766e;--economy:#b45309;--living:#1d4ed8;--shopping:#be2350;
--radius:14px;--max:1120px;
--shadow:0 1px 2px rgba(24,24,27,.04),0 12px 26px -14px rgba(24,24,27,.20);
}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Pretendard Variable",Pretendard,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;font-size:16px;line-height:1.6;word-break:keep-all;overflow-wrap:break-word;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:inherit;text-decoration:none}
img{max-width:100%}
button{font:inherit}
.skip{position:absolute;left:-9999px;top:0}
.skip:focus{left:8px;top:8px;background:#fff;padding:10px 14px;z-index:99;border:1px solid var(--line);border-radius:8px}
.site-head{position:sticky;top:0;z-index:30;background:#FFFDF9;border-bottom:1px solid var(--line)}
@supports (backdrop-filter:blur(8px)){.site-head{background:rgba(255,253,249,.92);backdrop-filter:saturate(1.3) blur(10px)}}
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
.feed-head h1,.feed-head h2{font-size:1.25rem;font-weight:900;letter-spacing:-.02em;margin:0}
.feed-head .count{color:var(--muted);font-size:.84rem;font-weight:600}
.policy{max-width:760px;margin:0 auto;padding:34px 20px 70px}
.policy h1{font-size:1.7rem;font-weight:900;letter-spacing:-.03em;margin:0 0 10px}
.policy .policy-lead{color:var(--muted);font-size:.95rem;line-height:1.7;margin:0 0 8px}
.policy .policy-date{color:var(--muted);font-size:.84rem;font-weight:600;margin:0 0 26px}
.policy h2{font-size:1.12rem;font-weight:800;letter-spacing:-.02em;margin:30px 0 10px;padding-left:10px;border-left:4px solid var(--accent)}
.policy p{margin:0 0 12px;font-size:.95rem;line-height:1.8}
.policy ul{margin:0 0 12px;padding-left:20px;font-size:.95rem;line-height:1.8}
.policy li{margin:3px 0}
.policy a{color:var(--accent);text-decoration:underline;text-underline-offset:2px}
.policy .tbl{width:100%;border-collapse:collapse;font-size:.92rem;margin:0 0 14px}
.policy .tbl th,.policy .tbl td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
.search{margin-left:auto}
.search input{width:250px;max-width:100%;padding:10px 15px;border:1px solid var(--line);border-radius:999px;background:var(--soft);font-size:.92rem;color:var(--ink)}
.search input:focus{outline:2px solid var(--accent-soft);border-color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:22px 20px}
.card{display:flex;flex-direction:column;gap:9px;min-width:0;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:10px 10px 15px;box-shadow:var(--shadow);transition:transform .25s ease,box-shadow .25s ease}
.card:hover{transform:translateY(-2px);box-shadow:0 2px 4px rgba(24,24,27,.05),0 18px 34px -16px rgba(24,24,27,.28)}
.card-img{aspect-ratio:16/9;border-radius:9px;overflow:hidden;background:var(--soft);display:block}
.card-img img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .35s ease}
.card:hover .card-img img{transform:scale(1.03)}
.card-meta{display:flex;align-items:center;gap:8px;font-size:.78rem;color:var(--muted);font-weight:600}
.chip{font-size:.72rem;font-weight:800;padding:2px 7px;border-radius:5px}
.chip.travel{color:var(--travel);background:#e6f4f2}
.chip.economy{color:var(--economy);background:#fbf0e2}
.chip.living{color:var(--living);background:#e8eefc}
.chip.shopping{color:var(--shopping);background:#fce8ee}
.card-title{font-size:1.03rem;font-weight:800;line-height:1.42;letter-spacing:-.015em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.more-wrap{text-align:center;margin:32px 0 6px}
.more{border:1px solid var(--line);background:var(--surface);padding:13px 34px;border-radius:999px;font-weight:800;font-size:.95rem;cursor:pointer;color:var(--ink)}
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
.curation-lead{margin:0 0 24px;padding:13px 16px;border-left:3px solid var(--accent);background:var(--soft);border-radius:0 8px 8px 0;color:var(--muted);font-size:.92rem;line-height:1.7;letter-spacing:-.01em}
.curation-lead b{display:block;margin-bottom:3px;color:var(--accent);font-size:.74rem;font-weight:900;letter-spacing:.02em}
.body{font-size:1.06rem;line-height:1.9;color:var(--ink)}
.body p{margin:0 0 18px}
.body h2{font-size:1.24rem;line-height:1.45;font-weight:800;letter-spacing:-.02em;margin:32px 0 12px;padding-left:11px;border-left:4px solid var(--accent);scroll-margin-top:90px}
.body .lead{font-size:1.15rem;line-height:1.85;font-weight:600;color:var(--ink)}
.src{margin:30px 0 0;padding:0;background:none;border:0}
.src-note{margin:0 0 12px;font-size:.9rem;color:var(--muted);line-height:1.65}
.src .fine{margin:12px 0 0;font-size:.78rem;color:var(--muted);line-height:1.6}
.cta{display:flex;align-items:center;justify-content:center;background:var(--accent);color:#fff;font-weight:800;padding:16px 24px;border-radius:10px;font-size:1.02rem;letter-spacing:-.01em;max-width:460px}
.cta:hover{background:#025E2E}
.keywords{margin:26px 0 0;display:flex;gap:6px;flex-wrap:wrap}
.keywords span{font-size:.77rem;color:var(--muted);background:var(--soft);border:1px solid var(--line);padding:4px 9px;border-radius:999px}
.pn{display:flex;gap:16px;justify-content:space-between;margin:28px 0;border-top:1px solid var(--line);padding-top:16px;font-size:.9rem}
.pn a{max-width:49%;color:var(--muted);font-weight:600}
.pn a:hover{color:var(--accent)}
.pn .next{margin-left:auto;text-align:right}
.related h2{font-size:1.1rem;margin:36px 0 16px;font-weight:900}
.related .grid{grid-template-columns:repeat(2,1fr)}
.back{display:inline-block;margin-top:32px;font-weight:800;color:var(--accent)}
.notice{margin:18px 0 0;padding:14px 16px;border-left:3px solid var(--accent);background:var(--soft);color:var(--muted);font-size:.86rem;line-height:1.6}
/* ── 제휴 할인 배너 (여행·쇼핑·리빙) ── */
.art-wrap{max-width:var(--max);margin:0 auto;padding:22px 20px 72px;display:grid;grid-template-columns:minmax(0,1fr) 300px;grid-template-areas:"main side" "rest side";gap:0 36px;align-items:start}
.art-wrap .art{padding:0;max-width:none;margin:0}
.art-main{grid-area:main;min-width:0}
.art-rest{grid-area:rest;min-width:0}
.art-side{grid-area:side;align-self:start;position:sticky;top:96px;min-width:0}
.cat-wrap{max-width:var(--max);margin:0 auto;padding:6px 20px 60px;display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:0 36px;align-items:start}
.cat-main{min-width:0}
.cat-side{align-self:start;position:sticky;top:96px;min-width:0}
.bn-head{font-size:.8rem;font-weight:900;letter-spacing:.01em;color:var(--muted);margin:0 0 10px;padding-bottom:8px;border-bottom:1px solid var(--line)}
.bn-list{display:grid;gap:12px}
.bn{--bn:var(--accent);display:flex;flex-direction:column;gap:5px;position:relative;overflow:hidden;padding:15px 16px 14px 19px;background:var(--surface);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);transition:transform .2s ease,box-shadow .2s ease}
.bn::before{content:"";position:absolute;left:0;top:0;bottom:0;width:4px;background:var(--bn)}
.bn:hover{transform:translateY(-2px);box-shadow:0 2px 4px rgba(24,24,27,.05),0 18px 34px -16px rgba(24,24,27,.28)}
.bn-tag{font-size:.67rem;font-weight:900;letter-spacing:.06em;color:var(--bn)}
.bn-title{font-size:.97rem;font-weight:800;line-height:1.4;letter-spacing:-.01em;color:var(--ink)}
.bn-desc{font-size:.78rem;line-height:1.55;color:var(--muted)}
.bn-btn{margin-top:5px;align-self:flex-start;font-size:.76rem;font-weight:900;color:var(--bn)}
.bn-main{--bn:#037A3B;padding:20px 18px 18px;border:0;background:linear-gradient(140deg,#083f27 0%,#0a6b41 58%,#118a52 100%);box-shadow:0 16px 32px -20px rgba(8,63,39,.8)}
.bn-main::before{display:none}
.bn-main .bn-tag{color:#b9e3c8}
.bn-main .bn-title{color:#fff;font-size:1.1rem;line-height:1.38}
.bn-main .bn-desc{color:rgba(255,255,255,.84)}
.bn-main .bn-btn{align-self:stretch;text-align:center;margin-top:9px;padding:9px 10px;border-radius:9px;background:rgba(255,255,255,.16);color:#fff}
.bn-tone-mrt{--bn:#0f768f;background:linear-gradient(180deg,#f0f9fb,#fff)}
.bn-tone-agoda{--bn:#2f5fb3;background:linear-gradient(180deg,#f1f5fc,#fff)}
.bn-tone-yeogi{--bn:#c2185b;background:linear-gradient(180deg,#fdf1f5,#fff)}
.bn-tone-hotdeal{--bn:#b85c00;background:linear-gradient(180deg,#fdf6ec,#fff)}
.bn-tone-coupang{--bn:#1f5fa8;background:linear-gradient(180deg,#f1f6fc,#fff)}
.bn-tone-gmarket{--bn:#0d7a54;background:linear-gradient(180deg,#eff9f4,#fff)}
.bn-tone-oliveyoung{--bn:#6d8f1f;background:linear-gradient(180deg,#f6faee,#fff)}
.bn-note{margin:12px 2px 0;font-size:.7rem;line-height:1.6;color:var(--muted)}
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
@media (max-width:940px){
.art-wrap{grid-template-columns:minmax(0,1fr);grid-template-areas:"main" "side" "rest";gap:0}
.art-side,.cat-side{position:static;top:auto}
.art-side{margin:20px 0 8px}
.cat-wrap{grid-template-columns:minmax(0,1fr)}
.cat-side{margin:24px 0 8px}
}
@media (min-width:601px) and (max-width:940px){
.bn-list{grid-template-columns:repeat(2,1fr)}
.bn-main{grid-column:1/-1}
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
.art-wrap{padding:18px 16px 60px}
.cat-wrap{padding:6px 16px 48px}
.related .grid{grid-template-columns:1fr 1fr;gap:16px 12px}
.foot-in{grid-template-columns:1fr;gap:18px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important;scroll-behavior:auto!important}}
"""

FONT_LINK = (
    '<link rel="preload" as="style" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">'
    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css" media="print" onload="this.media=\'all\'">'
)


def build_day() -> str:
    """상단 기준일 — 기사 날짜가 아니라 이 빌드를 만든 날(KST)을 쓴다.

    새 글이 아직 없는 아침에도 화면이 전날 날짜에 머물지 않도록 한다(예나님 지시 2026-12-19).
    깃허브 액션이 하루 세 번 다시 빌드하므로 그때마다 그날 날짜로 바뀐다.
    """
    return datetime.now(KST).strftime("%Y-%m-%d")


def site_header(cfg: dict, active: str, is_home: bool, latest: str, total: int) -> str:
    word = "<h1 class=\"brand-name\">" if is_home else "<span class=\"brand-name\">"
    word_end = "</h1>" if is_home else "</span>"
    nav = ['<a href="/"%s>전체</a>' % (' aria-current="page"' if active == "전체" else "")]
    for c in cfg["categories"]:
        on = ' aria-current="page"' if active == c["name"] else ""
        nav.append(f'<a href="{category_url(cfg, c["name"])}"{on}>{esc(c["name"])}</a>')
    day = build_day()
    date_line = f"{fmt_date_ko(day)} {weekday_ko(day)} 기준 · 전체 {total:,}개 기사"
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
      <a href="/privacy.html">개인정보처리방침</a>
      <a href="/terms.html">이용약관</a>
      <a href="/sitemap.xml">사이트맵</a>
      <a href="/robots.txt">로봇 정책</a>
      <span style="display:block;padding:2px 0">{base.replace('https://', '')}</span>
    </div>
    <div class="copy">© {datetime.now(KST).year} {esc(cfg['site']['name'])}. 기사 요약과 이미지의 저작권은 원출처에 있으며, 전체 내용은 원문에서 확인할 수 있습니다.</div>
  </div>
</footer>"""


def html_shell(cfg: dict, head: str, body: str, body_class: str = "", ads: bool = True) -> str:
    return f"""<!doctype html>
<html lang="ko">
<head>
{head_common(cfg, ads)}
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
<meta name="naver-site-verification" content="e3321626f884fc6e30553931523da8d227be9ba0" />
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
    return '<a class="card" href="/p/'+esc(p.id)+'.html" aria-label="'+esc(p.title)+'">'
      +'<span class="card-img">'+img+'</span>'
      +'<span class="card-meta">'+chip+'<time datetime="'+esc(p.date)+'">'+dfmt(p.date)+'</time></span>'
      +'<span class="card-title">'+esc(p.homeTitle||p.title)+'</span></a>';
  }}
  function load(){{
    if(!loading){{
      loading=fetch('/data.json',{{credentials:'same-origin'}}).then(function(r){{return r.json();}}).then(function(d){{
        all=(d.posts||[]).map(function(p){{return p;}});
        var slugs={{'여행':'travel','경제':'economy','리빙':'living','쇼핑':'shopping'}};
        all.forEach(function(p){{p.catSlug=slugs[p.cat]||'';}});
        if(all.length){{
          // 상단 기준일은 빌드한 날짜(서버가 그린 값)를 그대로 둔다. 기사 날짜로 덮어쓰지 않는다.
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
      var list=all.filter(function(p){{return !p.dup && (p.title+' '+p.excerpt).toLowerCase().indexOf(needle)>=0;}});
      if(hero) hero.hidden=true;
      feed.innerHTML=list.length?list.map(card).join(''):'<p class="empty">검색 결과가 없습니다. 다른 검색어로 시도하시기 바랍니다.</p>';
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
    # 같은 날 같은 주제(퀴즈·운세·환율·금시세 등) 중복 글은 목록에서 빼고 대표 1건만 보여 준다.
    visible = [p for p in cat_posts if not p.get("dup")]
    latest = visible[0]["date"] if visible else (posts[0]["date"] if posts else "")
    title = f"{cat} 뉴스 - {site['name']}"
    desc = CATEGORY_INTRO.get(cat, "") + f" {len(visible):,}개 기사를 모았습니다."
    cards = "".join(card_html(p, cfg, eager=i < 3, extra=i >= CATEGORY_BATCH) for i, p in enumerate(visible))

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

    aside = banners_inner(cfg, cat)
    cat_main = f"""<nav class="crumb" aria-label="위치"><a href="/">홈</a><span>›</span><span>{esc(cat)}</span></nav>
  <div class="feed-head">
    <h1>{esc(cat)} 기사</h1>
    <span class="count">{len(visible):,}개</span>
    <div class="search"><a class="more" href="/" style="text-decoration:none;display:inline-block">전체 기사 보기</a></div>
  </div>
  <p class="tagline" style="margin:0 0 20px">{esc(CATEGORY_INTRO.get(cat, ''))}</p>
  <section class="grid" id="feed">{cards or '<p class="empty">아직 등록된 기사가 없습니다.</p>'}</section>
  <div class="more-wrap"><button type="button" class="more" id="more"{" hidden" if len(visible) <= CATEGORY_BATCH else ""}>기사 더 보기</button></div>"""

    if aside:
        main_html = f"""<main class="cat-wrap" id="main">
  <div class="cat-main">
  {cat_main}
  </div>
  <aside class="cat-side" aria-label="제휴 할인 배너">
    {aside}
  </aside>
</main>"""
    else:
        main_html = f"""<main class="wrap" id="main">
  {cat_main}
</main>"""

    body = f"""{site_header(cfg, cat, False, latest or posts[0]['date'] if posts else '', len(posts))}
{main_html}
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
    art_title = display_title(post)
    title = f"{art_title} | {site['name']}"
    desc = description_text(post, 150) or f"{art_title} - {site['name']}"
    image_url = base + (post.get("img") or "/assets/img/logo.png")
    body_html = ""
    guide_blocks = manual_guide_blocks(post)
    if guide_blocks:
        # 홈페이지형 가이드: 확정 원고 그대로(소제목 h2 · 불릿 li · 문단 p) 렌더링한다.
        first_p = True
        for kind, text in guide_blocks:
            if kind == "h2":
                body_html += f"<h2>{esc(text)}</h2>"
            elif kind == "li":
                body_html += f'<p style="margin:0 0 8px;padding-left:16px;text-indent:-16px">• {esc(text)}</p>'
            else:
                cls = ' class="lead"' if first_p else ""
                body_html += f"<p{cls}>{esc(text)}</p>"
                first_p = False
    else:
        body_lines = load_body(post)
        if body_lines:
            blocks, _chars = select_blocks(collapse_toc_runs(build_article_blocks(body_lines)))
            blocks = merge_fragment_headings(blocks)
            # 제목 바로 아래에 제목과 똑같은 말이 한 번 더 나오면 지운다(상단 중복 제거).
            blocks = dedupe_first_block(blocks, art_title)
            first_p = True
            for kind, text in blocks:
                if kind == "h2":
                    body_html += f"<h2>{esc(text)}</h2>"
                else:
                    cls = ' class="lead"' if first_p else ""
                    body_html += f"<p{cls}>{esc(text)}</p>"
                    first_p = False
    if not body_html:
        for i, text in enumerate(paragraphs(post.get("excerpt") or "")):
            cls = ' class="lead"' if i == 0 else ""
            body_html += f"<p{cls}>{esc(text)}</p>"
    if not body_html:
        body_html = f'<p class="lead">{esc(art_title)}에 대한 자세한 내용은 원문에서 확인할 수 있습니다.</p>'

    same = [p for p in posts if p["cat"] == cat and p["id"] != post["id"] and not p.get("dup")][:4]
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

    # 후기·리뷰 같은 블로그 태그는 키워드 칩으로도 노출하지 않는다.
    REVIEW_TAG = re.compile(r"(후기|리뷰|내돈내산|써\s?보|개봉)")
    tags = [t for t in (post.get("tags") or []) if t and not REVIEW_TAG.search(t)][:8]
    tag_html = ""
    if tags:
        tag_html = '<div class="keywords" aria-label="키워드">' + "".join(f"<span>{esc(t)}</span>" for t in tags) + "</div>"

    # 원문 글 주소를 확인할 수 없는 예전 글은 블로그 자체로 안내한다(깨진 링크 방지).
    has_source = bool(url_log_no(post.get("url") or ""))
    source_href = post["url"] if has_source else cfg["blogs"].get(post.get("blog", ""), {}).get("url", post["url"])
    source_label = "네이버 블로그 원문 전체보기 ›" if has_source else "원출처 블로그에서 확인 ›"

    ld_article = jsonld(
        {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": art_title[:110],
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
<meta property="og:title" content="{esc(art_title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{esc(image_url)}">
<meta property="og:url" content="{url}">
<meta property="article:published_time" content="{esc(iso_published(int(post['ts'])))}">
<meta property="article:section" content="{esc(cat)}">
<meta name="twitter:card" content="summary_large_image">
{ld_article}
{ld_crumb}"""

    aside = banners_inner(cfg, cat)
    # 위치 표시는 '홈 › 카테고리'까지만. 기사 제목은 바로 아래 h1이 이미 보여 준다.
    # (SEO용 JSON-LD BreadcrumbList 의 3단계 항목은 그대로 둔다.)
    crumb = (
        f'<nav class="crumb" aria-label="위치"><a href="/">홈</a><span>›</span>'
        f'<a href="{category_url(cfg, cat)}">{esc(cat)}</a></nav>'
    )
    lead_text = (cfg.get("curation_leads") or {}).get(cat) or CURATION_LEADS.get(cat, "")
    curation = (
        f'<p class="curation-lead"><b>인포투데이 {esc(cat)} 큐레이션</b>{esc(lead_text)}</p>'
        if lead_text
        else ""
    )
    article_head = f"""<article>
    <div>{chip(cat, cfg)}</div>
    <h1>{esc(art_title)}</h1>
    <div class="byline">
      <time datetime="{esc(post['date'])}">{esc(fmt_date_ko(post['date']))} {esc(weekday_ko(post['date']))}</time>
      <span>·</span><span>{esc(site['publisher'])}</span>
    </div>
    <figure class="hero-img" style="margin:22px 0">{img_tag(post, eager=True)}</figure>
    {curation}
    <div class="body">{body_html}</div>
    <div class="src">
      <p class="src-note">사진과 세부 내용은 원문에서 이어집니다.</p>
      <a class="cta" href="{esc(source_href)}" target="_blank" rel="sponsored nofollow noopener">{esc(source_label)}</a>
      <p class="fine">이 기사는 공개된 원출처의 정보를 일부 요약해 정리했습니다. 전체 내용과 세부 조건은 원문에서 확인할 수 있습니다.</p>
    </div>
    {tag_html}
  </article>"""
    article_tail = f"""{pn}
    <section class="related">
      <h2>같은 {esc(cat)} 기사 더 보기</h2>
      <div class="grid">{''.join(card_html(p, cfg) for p in same)}</div>
    </section>
    <a class="back" href="{category_url(cfg, cat)}">← {esc(cat)} 기사 목록으로</a>"""

    if aside:
        # 여행·쇼핑·리빙: 본문 우측 사이드바(데스크톱) / 본문 CTA 아래(모바일)에 제휴 배너
        main_html = f"""<main class="art-wrap" id="main">
  <div class="art-main art">
    {crumb}
    {article_head}
  </div>
  <aside class="art-side" aria-label="제휴 할인 배너">
    {aside}
  </aside>
  <div class="art-rest art">
    {article_tail}
  </div>
</main>"""
    else:
        main_html = f"""<main class="art" id="main">
  {crumb}
  {article_head}
  {article_tail}
</main>"""

    body = f"""{site_header(cfg, cat, False, posts[0]['date'] if posts else post['date'], len(posts))}
{main_html}
{site_footer(cfg)}"""

    return html_shell(cfg, head, body)


def render_policy(cfg: dict, kind: str, posts: list[dict]) -> str:
    """개인정보처리방침(/privacy.html)과 이용약관(/terms.html).

    애드센스 정책과 개인정보 보호법이 요구하는 쿠키·제3자 광고·문의처 고지를 담는다.
    사이트는 회원가입·입력 폼이 없어 직접 수집하는 개인정보가 없다.
    """
    site = cfg["site"]
    base = site["domain"]
    today = datetime.now(KST)
    today_txt = f"{today.year}년 {today.month}월 {today.day}일"
    name = esc(site["name"])

    if kind == "privacy":
        title = f"개인정보처리방침 | {site['name']}"
        h1 = "개인정보처리방침"
        desc = f"{site['name']}(news.infotoday.kr)의 개인정보처리방침입니다. 수집 항목, 쿠키와 제3자 광고(Google AdSense), 제휴 링크, 문의처를 안내합니다."
        lead = (
            f'{name}({base.replace("https://", "")}, 이하 “사이트”)는 이용자의 개인정보를 소중히 다루며 '
            "「개인정보 보호법」 등 관련 법령을 지킵니다. 이 방침은 사이트가 어떤 정보를 다루고, "
            "어떤 쿠키와 광고가 쓰이는지 알려 드립니다."
        )
        body = f"""<h2>1. 수집하는 개인정보</h2>
<p>사이트는 회원가입이나 로그인 절차가 없고, 이름·전화번호·주소처럼 이용자를 알아볼 수 있는 정보를 입력받지 않습니다. 검색어는 이용자 브라우저 안에서만 쓰이고 서버에 저장하지 않습니다.</p>
<p>앞으로 댓글이나 문의 창구를 열게 되면 그때 필요한 최소한의 정보만 받고, 받기 전에 이 방침에 먼저 적겠습니다.</p>

<h2>2. 자동으로 수집되는 정보</h2>
<p>사이트를 열면 아래 정보가 자동으로 남을 수 있습니다. 통계와 광고 게재 목적으로 쓰이며, 특정 개인을 알아보는 데는 쓰지 않습니다.</p>
<ul>
<li>접속 기록: IP 주소, 브라우저·기기 종류, 접속 시각</li>
<li>이용 기록: 방문한 페이지, 머문 시간, 유입 경로</li>
<li>쿠키와 이와 비슷한 기술로 저장되는 값</li>
</ul>

<h2>3. 쿠키와 제3자 광고</h2>
<p>사이트는 방문 통계를 보기 위해 Google Analytics를, 광고 게재를 위해 Google AdSense를 사용합니다. Google을 비롯한 제3자 광고 사업자는 쿠키를 사용해 이용자가 이 사이트나 다른 사이트를 방문한 기록을 바탕으로 광고를 표시할 수 있습니다.</p>
<ul>
<li>Google의 광고 쿠키 사용 중지: <a href="https://adssettings.google.com" target="_blank" rel="noopener">Google 광고 설정</a></li>
<li>제3자 광고 사업자 쿠키 일괄 차단: <a href="https://www.aboutads.info/choices/" target="_blank" rel="noopener">aboutads.info</a></li>
<li>Google의 광고 관련 정보 처리: <a href="https://policies.google.com/technologies/ads" target="_blank" rel="noopener">Google 정책 안내</a> · <a href="https://policies.google.com/privacy" target="_blank" rel="noopener">Google 개인정보처리방침</a></li>
</ul>

<h2>4. 제휴 링크</h2>
<p>기사와 사이드 영역의 배너·링크 가운데 일부는 여행·쇼핑 제휴 프로그램을 통해 제공됩니다. 그 링크로 예약이나 구매가 이루어지면 사이트가 일정액의 수수료를 받을 수 있습니다. 링크를 눌러 이동한 사이트에서 이용자가 입력한 정보는 그 사이트의 개인정보처리방침을 따르며, 사이트는 그 내용을 받지 않습니다.</p>

<h2>5. 보유 및 파기</h2>
<p>사이트가 직접 모아 보관하는 개인정보가 없으므로 따로 파기할 대상도 없습니다. Google Analytics와 AdSense가 처리하는 정보의 보관 기간과 방식은 Google 정책을 따릅니다.</p>

<h2>6. 이용자의 권리</h2>
<p>브라우저 설정에서 쿠키 저장을 막거나 이미 저장된 쿠키를 지울 수 있고, Google 광고 설정에서 맞춤 광고를 끌 수 있습니다. 쿠키를 막으면 기사 검색이나 ‘더 보기’ 같은 일부 기능이 불편해질 수 있습니다.</p>

<h2>7. 문의처</h2>
<p>이 방침이나 기사 내용(정정·삭제 요청)에 대해 물으실 것이 있으면 원출처 블로그의 해당 게시글 댓글로 알려 주십시오. 확인한 뒤 처리하겠습니다.</p>

<h2>8. 방침 변경</h2>
<p>내용이 바뀌면 이 페이지에 바뀐 내용과 시행일을 적어 알립니다. 이용자에게 불리한 변경은 시행일보다 먼저 알립니다.</p>"""
    else:
        title = f"이용약관 | {site['name']}"
        h1 = "이용약관"
        desc = f"{site['name']}(news.infotoday.kr) 이용약관입니다. 콘텐츠의 성격과 저작권, 제휴 링크, 외부 링크, 책임의 한계를 안내합니다."
        lead = (
            f'이 약관은 {name}({base.replace("https://", "")}, 이하 “사이트”)가 제공하는 뉴스 요약·정보 콘텐츠를 '
            "이용할 때 사이트와 이용자 사이에 적용됩니다."
        )
        body = f"""<h2>1. 목적</h2>
<p>이 약관은 사이트가 제공하는 콘텐츠의 이용 조건과, 사이트와 이용자의 권리·의무를 정하는 것을 목적으로 합니다.</p>

<h2>2. 콘텐츠의 성격</h2>
<p>사이트는 운영자가 직접 쓴 블로그 글을 뉴스 형식으로 요약·정리해 보여 주는 정보 안내 사이트입니다. 언론사나 공공기관의 공식 사이트가 아니며, 원문을 대신하지 않습니다.</p>
<p>기사에 적힌 금액·일정·조건은 작성 시점을 기준으로 한 내용이고 이후에 바뀔 수 있습니다. 실제 신청이나 구매 전에 해당 기관·판매처의 공식 안내에서 다시 확인하셔야 합니다.</p>

<h2>3. 저작권</h2>
<p>기사 요약과 이미지의 저작권은 원출처(운영 블로그와 원저작자)에 있습니다. 사이트의 편집과 구성에 대한 권리는 운영자에게 있습니다.</p>
<p>출처를 밝히지 않은 전재·복제, 자동 수집과 재배포는 허락하지 않습니다. 인용하실 때에는 출처로 사이트 주소를 밝혀 주십시오.</p>

<h2>4. 제휴 링크</h2>
<p>일부 링크는 제휴 프로그램을 통해 제공되며, 그 링크를 통한 예약·구매에 대해 사이트가 수수료를 받을 수 있습니다. 이 수수료는 이용자가 내는 금액에 영향을 주지 않으며, 해당 기사와 배너에 제휴 링크임을 표시합니다.</p>

<h2>5. 외부 링크</h2>
<p>사이트에서 이동한 외부 사이트의 내용, 서비스, 개인정보 처리에 대해서는 그 사이트의 운영자가 책임집니다. 사이트는 외부 사이트의 내용을 보증하지 않습니다.</p>

<h2>6. 책임의 한계</h2>
<p>사이트는 정확한 정보를 적으려 노력하지만 내용의 완전성과 최신성을 보장하지 않습니다. 사이트의 정보를 믿고 내린 결정으로 생긴 손해에 대해 사이트는 책임지지 않습니다. 다만 운영자의 고의나 중대한 과실이 있는 경우에는 관련 법령에 따릅니다.</p>

<h2>7. 약관 변경</h2>
<p>약관이 바뀌면 이 페이지에 바뀐 내용과 시행일을 적어 알립니다. 바뀐 뒤에도 사이트를 계속 이용하시면 바뀐 약관에 동의하신 것으로 봅니다.</p>

<h2>8. 준거법</h2>
<p>이 약관은 대한민국 법률에 따라 해석되며, 분쟁은 관련 법령이 정한 절차에 따릅니다.</p>"""

    url = f"{base}/{kind}.html"
    head = f"""<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<meta name="robots" content="index,follow">
<link rel="canonical" href="{url}">
<meta property="og:site_name" content="{esc(site['name'])}">
<meta property="og:type" content="website">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{base}/assets/img/og-cover.png">
<meta name="twitter:card" content="summary_large_image">"""

    article = f"""{site_header(cfg, '', False, posts[0]['date'] if posts else '', len(posts))}
<main class="policy" id="main">
  <h1>{esc(h1)}</h1>
  <p class="policy-lead">{lead}</p>
  <p class="policy-date">시행일 {today_txt} · {name}</p>
  {body}
</main>
{site_footer(cfg)}"""
    # 정책 페이지에는 광고 스크립트를 넣지 않는다(자동 광고가 약관 본문을 가리지 않게).
    return html_shell(cfg, head, article, ads=False)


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


def render_feed(cfg: dict, posts: list[dict], limit: int = 50) -> str:
    base = cfg["site"]["domain"]
    items = []
    for p in posts[:limit]:
        items.append(
            f"<item><title>{esc(short_title(p, cfg))}</title><link>{esc(base)}/p/{esc(p['id'])}.html</link>"
            f"<guid isPermaLink=\"true\">{esc(base)}/p/{esc(p['id'])}.html</guid>"
            f"<pubDate>{datetime.fromtimestamp(int(p['ts']), KST).strftime('%a, %d %b %Y %H:%M:%S +0900')}</pubDate>"
            f"<description>{esc(description_text(p, 200))}</description></item>"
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
    for page in ("privacy", "terms"):
        rows.append(
            f"<url><loc>{base}/{page}.html</loc><lastmod>{latest}</lastmod>"
            f"<changefreq>yearly</changefreq><priority>0.3</priority></url>"
        )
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
            draw.text((92, 350), "여행 · 경제 · 리빙 · 쇼핑", font=sub, fill=(93, 103, 115))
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
    ap.add_argument("--list-pages", type=int, default=2, help="블로그 목록 API 탐색 페이지 수(기본 2, 초기 보강은 5 이상)")
    ap.add_argument("--max-images", type=int, default=0, help="이번 실행에서 새로 받을 썸네일 수 상한(0=제한 없음)")
    ap.add_argument("--no-travel-img", action="store_true", help="여행 썸네일 교체를 건너뜀")
    ap.add_argument("--max-travel", type=int, default=0, help="이번 실행에서 교체할 여행 썸네일 수 상한(0=제한 없음)")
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
        # RSS는 블로그당 최신 50건까지만 주므로, 목록 API로 그 밖의 최근 글을 보충한다.
        for blog_id in cfg["blogs"]:
            extra = fetch_post_list(blog_id, pages=args.list_pages)
            log(f"  · 목록 {blog_id}: {len(extra)}건 (최근 {args.list_pages}페이지)")
            incoming.extend(extra)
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

    # 사용자 지정 제외 글(비공개·삭제 등)은 데이터·목록·사이트맵에서 빼고 개별 페이지도 지운다.
    excluded = set(cfg.get("exclude_ids", []))
    if excluded:
        removed = [p["id"] for p in posts if p["id"] in excluded]
        posts = [p for p in posts if p["id"] not in excluded]
        for pid in removed:
            stale = P_DIR / f"{pid}.html"
            if stale.exists():
                stale.unlink()
        if removed:
            log(f"· 제외 글 {len(removed)}건 삭제: {', '.join(removed)}")

    # 사용자가 직접 지정한 카테고리 고정값 적용(새로 수집된 글 포함)
    locks = cfg.get("category_locks", {})
    for p in posts:
        if p["id"] in locks:
            p["cat"] = locks[p["id"]]
            p["catLocked"] = True

    # 카테고리에 맞지 않는 글(앱테크·퀴즈·운세 등)은 데이터·목록·사이트맵·RSS에서 내리고
    # 개별 페이지도 지운다. 예나님 지시: "카테고리별로 그 카테고리에 맞는 내용만".
    valid_cats = [c["name"] for c in cfg["categories"]]
    dropped = [p for p in posts if p.get("cat") not in valid_cats or blocked_title(cfg, p.get("title") or "")]
    if dropped:
        posts = [p for p in posts if p not in dropped]
        for p in dropped:
            stale = P_DIR / f"{p['id']}.html"
            if stale.exists():
                stale.unlink()
        log(f"· 카테고리 밖·앱테크성 글 {len(dropped)}건 내림")

    # 이전 빌드에만 남아 있는 페이지(내린 글·없어진 카테고리)도 함께 정리한다.
    keep_ids = {p["id"] for p in posts}
    for stale in P_DIR.glob("*.html"):
        if stale.stem not in keep_ids:
            stale.unlink()
    keep_slugs = {c["slug"] for c in cfg["categories"]}
    for stale in C_DIR.glob("*.html"):
        if stale.stem not in keep_slugs:
            stale.unlink()

    if not args.no_images:
        downloaded = 0
        for p in posts:
            if args.max_images and downloaded >= args.max_images:
                break
            before = p.get("img") or ""
            ensure_image(p, allow_network=not args.offline)
            if not before and p.get("img"):
                downloaded += 1
        log(f"· 썸네일 확보: {downloaded}건 새로 저장 (전체 {sum(1 for p in posts if p.get('img'))}건)")

        # 전 카테고리: 글자 박힌 카드·쿠폰 배너 대신 본문 실사(없으면 카테고리 기본 실사)로 맞춘다.
        upgraded = 0
        if not args.no_travel_img:
            for p in posts:
                if args.max_travel and upgraded >= args.max_travel:
                    break
                if refresh_thumbnail(p, allow_network=not args.offline):
                    upgraded += 1
        if upgraded:
            log(f"· 썸네일 실사 교체: {upgraded}건 (본문 실사 / 카테고리 기본 실사)")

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
                "imgFrom": p.get("imgFrom") or "",
                "imgW": p.get("imgW"),
                "imgH": p.get("imgH"),
                "tags": p.get("tags") or [],
                "imgRemote": p.get("imgRemote") or "",
                "imgTries": int(p.get("imgTries") or 0),
                "imgFrom": p.get("imgFrom") or "",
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
    # 네이버 서치어드바이저·RSS 리더 등록용 표준 주소
    write_text(ROOT / "rss.xml", render_feed(cfg, posts, limit=50))
    write_text(ROOT / "404.html", render_404(cfg, posts))
    write_text(ROOT / "privacy.html", render_policy(cfg, "privacy", posts))
    write_text(ROOT / "terms.html", render_policy(cfg, "terms", posts))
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
    log("  - 정책 페이지: privacy.html · terms.html")
    log(f"  - 이미지 파일: {len(list(IMG_DIR.glob('*')))}개")
    log(f"  - 최신 기사: {posts[0]['date']} · {short_title(posts[0], cfg)[:40]}" if posts else "  - 기사 없음")
    log(f"  - 카테고리 분포: {', '.join(f'{k} {v}' for k, v in counts.items())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
