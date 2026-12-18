#!/usr/bin/env python3
"""뉴스 기사 문체 교정기 (표준 라이브러리 전용).

블로그 원문을 그대로 옮겨 온 기사 본문·요약에는 해요체(~요)와 개인적인 구어체,
AI가 쓴 듯한 상투어가 그대로 남는다. 이 모듈은 그것을 뉴스 기사 문체
(`~입니다 / ~습니다`체)로 바꾸고, 상투적인 도입·마무리 문장을 걷어낸다.

    from news_style import rewrite, rewrite_title
    rewrite("확인해 보세요!")        -> "확인할 수 있습니다."
    rewrite_title("…꼭 확인하세요!")  -> "…꼭 확인해야 한다"

원칙
- 사실 문장은 살리고, 수다·감탄·인사·AI 상투어 문장은 버린다.
- 고유명사·숫자·단위·인용문은 건드리지 않는다.
- 이미 `~입니다/~습니다`체인 문장은 그대로 둔다(여러 번 돌려도 결과가 같다).
"""

from __future__ import annotations

import re

# ────────────────────────────── 한글 음절 처리 ──────────────────────────────
CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = (
    "", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ",
    "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
)
HANGUL_FIRST, HANGUL_LAST = 0xAC00, 0xD7A3


def _split(ch: str) -> tuple[str, str, str]:
    code = ord(ch) - HANGUL_FIRST
    return CHO[code // 588], JUNG[(code % 588) // 28], JONG[code % 28]


def _join(cho: str, jung: str, jong: str = "") -> str:
    return chr(HANGUL_FIRST + CHO.index(cho) * 588 + JUNG.index(jung) * 28 + JONG.index(jong))


def _has_jong(ch: str) -> bool:
    return _is_hangul(ch) and _split(ch)[2] != ""


def _add_jong(ch: str, jong: str) -> str:
    cho, jung, _ = _split(ch)
    return _join(cho, jung, jong)


def _drop_jong(ch: str) -> str:
    cho, jung, _ = _split(ch)
    return _join(cho, jung, "")


def _is_hangul(ch: str) -> bool:
    return bool(ch) and HANGUL_FIRST <= ord(ch) <= HANGUL_LAST


# ────────────────────────────── 어미 활용 ──────────────────────────────
def polite(stem: str, q: bool = False) -> str:
    """용언 어간 → `~습니다 / ~ㅂ니다` (q=True 면 `~습니까 / ~ㅂ니까`).

    `좋-`→좋습니다, `하-`→합니다, `되-`→됩니다, `살-`→삽니다(ㄹ 탈락),
    `크-`→큽니다, `있-`→있습니다.
    """
    if not stem or not _is_hangul(stem[-1]):
        return stem
    cho, jung, jong = _split(stem[-1])
    tail = "니까" if q else "니다"
    if jong == "ㄹ":  # 살다 → 삽니다, 알다 → 압니다
        body = stem[:-1] + _join(cho, jung, "")
        return body[:-1] + _add_jong(body[-1], "ㅂ") + tail
    if jong == "":  # 하다 → 합니다, 되다 → 됩니다
        return stem[:-1] + _add_jong(stem[-1], "ㅂ") + tail
    return stem + ("습" if q else "습") + tail


# 평서형(신문 표제) 어미. 표제는 `~한다`체를 쓴다.
ADJ_STEMS = {
    "있", "없", "같", "많", "좋", "나쁘", "크", "작", "예쁘", "바쁘", "기쁘", "슬프",
    "아프", "다르", "빠르", "느리", "높", "낮", "길", "짧", "넓", "좁", "쉽", "어렵",
    "무섭", "반갑", "가깝", "멀", "무겁", "가볍", "덥", "춥", "따뜻하", "시원하", "적",
    "귀엽", "새롭", "외롭", "부럽", "즐겁", "아깝", "고맙", "싱겁", "깨끗하", "조용하",
    "편하", "다양하", "중요하", "충분하", "비슷하", "간단하", "복잡하", "정확하",
}


def plain(stem: str, past: bool = False, imperative: bool = False) -> str:
    """용언 어간 → 신문 표제용 `~다 / ~한다 / ~해야 한다`."""
    if not stem or not _is_hangul(stem[-1]):
        return stem
    if imperative:
        return aya(stem) + "야 한다"
    if past:
        return stem + "다"
    if stem in ADJ_STEMS or stem.endswith("하"):
        return stem + "다"
    if _has_jong(stem[-1]):
        if _split(stem[-1])[2] == "ㄹ":  # 살다 → 산다
            return stem[:-1] + _drop_jong(stem[-1]) + _add_jong(_drop_jong(stem[-1]), "ㄴ") + "다"
        return stem + "다"
    cho, jung, jong = _split(stem[-1])
    return stem[:-1] + _add_jong(stem[-1], "ㄴ") + "다"


def aya(stem: str) -> str:
    """어간 + `~아/어` (모음 조화·축약 처리) — `챙기-`→챙겨, `보-`→봐, `하-`→해, `서두르-`→서둘러."""
    if not stem or not _is_hangul(stem[-1]):
        return stem
    cho, jung, jong = _split(stem[-1])
    last = stem[-1]
    if jong == "":
        if last == "르" and len(stem) >= 2:  # 르 불규칙: 서두르 + 어 → 서둘러
            prev = stem[-2]
            if _is_hangul(prev) and _split(prev)[2] == "":
                return stem[:-2] + _add_jong(prev, "ㄹ") + "러"
        if last == "하":  # 하 + 여 → 해
            return stem[:-1] + _join(cho, "ㅐ")
        if jung == "ㅏ" or jung == "ㅗ":
            if jung == "ㅗ":  # 보 + 아 → 봐
                return stem[:-1] + _join(cho, "ㅘ")
            return stem  # 가 + 아 → 가
        if jung in ("ㅓ", "ㅕ", "ㅐ", "ㅔ", "ㅙ", "ㅚ"):
            return stem  # 서 + 어 → 서
        if jung == "ㅣ":  # 챙기 + 어 → 챙겨
            return stem[:-1] + _join(cho, "ㅕ")
        if jung == "ㅜ":  # 두 + 어 → 둬
            return stem[:-1] + _join(cho, "ㅝ")
        if jung == "ㅡ":  # 크 + 어 → 커
            return stem[:-1] + _join(cho, "ㅓ")
        if jung in ("ㅘ", "ㅝ"):
            return stem
        return stem + "어"
    if jong == "ㅎ":  # 그렇 + 어 → 그래
        return stem[:-1] + _join(cho, "ㅐ")
    return stem + "아" if jung in ("ㅏ", "ㅗ") else stem + "어"


# 해요체에서 어간을 되돌릴 때 규칙으로 풀리지 않는 불규칙 활용(ㅂ·ㅎ·ㅅ·ㄷ·르 등).
IRREGULAR = {
    # ㅂ 불규칙
    "쉬워": "쉽", "어려워": "어렵", "더워": "덥", "추워": "춥", "가까워": "가깝",
    "반가워": "반갑", "무서워": "무섭", "고마워": "고맙", "아까워": "아깝", "매워": "맵",
    "미워": "밉", "귀여워": "귀엽", "새로워": "새롭", "무거워": "무겁", "가벼워": "가볍",
    "뜨거워": "뜨겁", "차가워": "차갑", "서투워": "서툽", "부러워": "부럽", "외로워": "외롭",
    "즐거워": "즐겁", "기여워": "기엽", "싱거워": "싱겁", "어지러워": "어지럽",
    # ㅎ 불규칙
    "그래": "그렇", "이래": "이렇", "저래": "저렇", "어때": "어떻", "빨개": "빨갛",
    "파래": "파랗", "하얘": "하얗", "노래": "노랗", "시커메": "시커멓",
    # 르 불규칙
    "몰라": "모르", "불러": "부르", "흘러": "흐르", "빨라": "빠르", "말라": "마르",
    "달라": "다르", "둘러": "두르", "졸라": "조르", "갈라": "가르", "들러": "들르",
    # ㄷ 불규칙
    "들어": "듣", "깨달아": "깨닫", "싣어": "싣", "실어": "싣",
    # ㅅ 불규칙
    "지어": "짓", "부어": "붓", "저어": "젓",
    # ㅜ 불규칙
    "푸르러": "푸르",
    # ㅡ 불규칙(모음 축약): 예쁘+어→예뻐, 크+어→커
    "예뻐": "예쁘", "바빠": "바쁘", "나빠": "나쁘", "기뻐": "기쁘", "슬퍼": "슬프",
    "아파": "아프", "고파": "고프", "배고파": "배고프", "커": "크", "써": "쓰",
    "켜": "키", "펴": "피", "쳐": "치", "져": "지",
    # 기타 자주 쓰는 형태
    "돼": "되", "봐": "보", "와": "오", "줘": "주", "쥐": "주", "워": "우",
    "다녀": "다니", "보여": "보이", "생겨": "생기", "느껴": "느끼", "베여": "베이",
}


def stem_of(w: str) -> str | None:
    """해요체 어절에서 `요`를 뗀 부분(w)을 용언 어간으로 되돌린다."""
    if not w:
        return None
    if w in IRREGULAR:
        return IRREGULAR[w]
    if w.endswith("하"):
        return w
    last = w[-1]
    if not _is_hangul(last):
        return None
    cho, jung, jong = _split(last)
    if jong:
        return w  # 받침 있는 어간: 좋아→좋, 먹어→먹
    if last in ("아", "어") and cho == "ㅇ":
        return w[:-1] or None
    if jung == "ㅕ":
        return w[:-1] + _join(cho, "ㅣ")
    if jung == "ㅘ":
        return w[:-1] + _join(cho, "ㅗ")
    if jung == "ㅝ":
        return w[:-1] + _join(cho, "ㅜ")
    if jung in ("ㅙ", "ㅚ"):
        return w[:-1] + _join(cho, "ㅚ")
    if jung == "ㅐ":
        return w[:-1] + _join(cho, "ㅏ")
    return w


# ────────────────────────────── 문장 다듬기 규칙 ──────────────────────────────
SLANG_RE = re.compile(
    r"(ㅋ{2,}|ㅎ{2,}|ㅠ{2,}|ㅜ{2,}|\^\^|\^\.?\^|ㅇㅋ|ㄹㅇ)"
)
SMILEY_RE = re.compile(r"(?<=[가-힣0-9)\]])\s*[:;]-?[)\](]|[)\]](?=\s|$)")
TILDE_TAIL_RE = re.compile(r"(?<=[가-힣])~+\s*$")
BANG_RE = re.compile(r"[!]{2,}|[?]{2,}")

# AI 상투어·수다·인사 문장은 통째로 버린다(사실 정보가 없는 문장).
DROP_PATTERNS = [
    # 도입·마무리 상투어
    r"이번 (?:글|포스팅|기사)에서는", r"이 글에서는", r"지금부터", r"아래에서 (?:자세히|하나씩)",
    r"알아보실까", r"살펴보실까",
    r"한눈에 (?:보기|정리|확인)", r"오늘 글 한눈에", r"결론적으로", r"요약하자면",
    r"정리하자면", r"마지막으로 (?:정리|요약)", r"총정리", r"완벽 ?정리",
    r"도움이 (?:되셨|됐|되었)", r"읽어 ?주셔서", r"감사합니다", r"구독", r"이웃 ?추가",
    r"공감 ?(?:버튼|부탁)", r"댓글 ?(?:부탁|남겨)", r"다음 (?:글|포스팅|편)에서",
    # 인사·추임새
    r"안녕하세요", r"반갑습니다", r"좋은 ?하루", r"행복한 ?하루", r"편안한 ?(?:하루|밤|주말)",
    r"(?:주말|연휴|휴일) ?(?:되세요|보내세요|잘 ?보내)", r"되시길 ?바랍니다",
    r"즐거운 ?(?:하루|여행|주말)", r"오늘도 ?(?:좋은|화이팅)",
    r"ㅠ|ㅜ{2,}", r"원망", r"되세요", r"보내세요", r"(?:하루|밤|주말|토요일|일요일|휴일) ?되시",
    # 클릭 유도·상투적 권유
    r"지금 바로", r"바로 확인", r"확인해 ?보세요", r"놓치지 ?마", r"놓치면 ?안",
    r"후회 ?없(?:는|이|게)", r"믿고 ?보", r"실패 ?없", r"꼭 ?(?:확인|기억|챙기)하세요",
    r"체크해 ?보세요", r"살펴보세요", r"알아보세요", r"클릭", r"저장해 ?두",
    # 독자에게 묻는 수사적 질문
    r"아셨나요", r"아시겠(?:죠|습니까|어요)", r"알고 ?계셨", r"궁금하시", r"어떠세요",
    r"어떠신가요", r"그렇죠", r"그쵸", r"맞죠", r"아시죠", r"보셨나요", r"느끼셨",
    r"다들", r"여러분",
]

# ──────────────────── 블로그 후기 표현 제거 (뉴스는 후기 매체가 아니다) ────────────────────
# 제목·요약·본문에 남는 '후기·내돈내산·솔직 리뷰·써보니' 같은 개인 체험 표현은
# 뉴스·정보 가이드에 어울리지 않으므로 지우거나 안내형 표현으로 바꾼다.
REVIEW_REPLACE = [
    (r"내돈내산\s*후기", "구매 정보"),
    (r"솔직\s*후기", "사용 정보"),
    (r"솔직\s*리뷰", "사용 정보"),
    (r"실사용\s*후기", "사용 정보"),
    (r"시식\s*후기", "시식 정보"),
    (r"섭취\s*후기", "섭취 정보"),
    (r"이용\s*후기", "이용 정보"),
    (r"방문\s*후기", "방문 정보"),
    (r"구매\s*후기", "구매 정보"),
    (r"주문\s*후기", "구매 정보"),
    (r"사용\s*후기", "사용 정보"),
    (r"한\s?달\s*후기", "한 달 사용 정보"),
    (r"일주일\s*후기", "일주일 사용 정보"),
    (r"(?:직접\s*)?써\s?보니", "확인한 결과"),
    (r"(?:직접\s*)?써\s?보면", "확인하면"),
    (r"(?:직접\s*)?먹어\s?보니", "확인한 결과"),
    (r"다녀왔(?:습니다|어요|다|고|는데)?", "다녀온 곳입니다"),
    (r"내돈내산", "직접 구매"),
    (r"실사용기", "사용 정보"),
    (r"솔직\s*담백(?:하게|한)?", "담백하게"),
    (r"솔직(?:하게|히|한|한\s*점|스럽게)?", ""),
    (r"\s*후기(?:입니다|이에요|를|가|는|도|처럼|들)?", ""),
    (r"\s*리뷰(?:입니다|이에요|를|가|는|도|처럼|\s?\d[\d,]*\s?개)?", ""),
]

# 사실 없이 체험담만 늘어놓는 문장은 통째로 버린다.
REVIEW_DROP = [
    r"후기\s?보러", r"후기\s?보기", r"후기(?:들|를|을)?\s?(?:읽|보|찾|검색)",
    r"내돈내산", r"실사용", r"써\s?보(?:니|며|면|면서|고|려고|기로|았|겠)",
    r"먹어\s?보(?:니|며|면|면서|고|려고|라고|라는|았|겠)", r"다녀왔", r"개봉기",
    r"사용해\s?보(?:니|면|며|면서|라고|라는|기로|았|겠)", r"썼(?:는데|더니|습니다)",
    r"(?:한\s?달|일주일|2주|한달)\s?(?:동안|간|쯤)?\s?(?:써|사용|먹어)",
    r"솔직(?:하게|히|한|담백)", r"리뷰(?:가|도|는|를)?\s?\d[\d,]*\s?(?:개|건)", r"구매(?:를\s?고민|하러)",
    r"써\s?봤", r"느낀\s?건", r"아쉬운\s?점도\s?있", r"직접\s?(?:쓰|사용)고\s?있", r"만족도가?\s?(?:높|좋)았",
    r"주문(?:했|한|해서)", r"직접\s?(?:마셔|써|먹어|입어)",
    r"제가\s?(?:직접|써|사|먹|가)", r"엄마랑\s?(?:둘이|같이)?\s?(?:다녀|가|왔)",
]
REVIEW_DROP_RE = re.compile("|".join(f"(?:{p})" for p in REVIEW_DROP))


def strip_review(text: str) -> str:
    """제목·요약·문장에서 후기 표현을 지우거나 안내형으로 바꾼다."""
    if not text:
        return ""
    out = text
    for pat, rep in REVIEW_REPLACE:
        out = re.sub(pat, rep, out)
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+([,.!?…])", r"\1", out)
    out = re.sub(r"([,.!?…])\s*[,.]+", r"\1", out)
    out = re.sub(r"[·,|｜]\s*$", "", out.strip())
    return out.strip(" ,·|｜")


def drop_review_voice(line: str) -> str:
    """한 줄에서 체험담·후기 문장만 걷어 낸다(사실 문장은 남긴다)."""
    if not line:
        return ""
    if not REVIEW_DROP_RE.search(line):
        return line
    kept = []
    for sent in SENT_SPLIT.split(line):
        s = sent.strip()
        if not s:
            continue
        if REVIEW_DROP_RE.search(s) and not re.search(r"\d{2,}", s.replace(" ", "")):
            continue
        kept.append(s)
    return " ".join(kept).strip()


DROP_RE = re.compile("|".join(f"(?:{p})" for p in DROP_PATTERNS))

# 문장 안에서 다듬는 표현(버리지 않고 바꾼다).
REPLACE_RULES = [
    (r"정리해 ?(?:드릴게요|드리겠습니다|드립니다|보았습니다|봤습니다|보겠습니다)", "정리합니다"),
    (r"알려 ?(?:드릴게요|드리겠습니다|드립니다)", "알려드립니다"),
    (r"해 ?드(?:릴게요|릴께요|리겠습니다|립니다)", "합니다"),
    (r"소개해 ?(?:드릴게요|드리겠습니다|드립니다)", "소개합니다"),
    (r"말씀드리겠습니다|말씀드릴게요", "밝힙니다"),
    (r"알아보겠습니다|알아볼게요|알아보도록 하겠습니다", "살펴봅니다"),
    (r"살펴보겠습니다|살펴볼게요", "살펴봅니다"),
    (r"(?<![가-힣])(?:암튼|아무튼)\s*,?\s*", ""),
    (r"[#*]{2,}\s*", ""),
    (r"(?:^|\s)#{1,6}\s*", " "),
    (r"마음에 들어(?:요)?", "마음에 듭니다"),
    (r"이번 글에서는\s*", ""),
    (r"(?<![가-힣])여러분(?:들)?\s*", ""),
    (r"(?<![가-힣])저는\s+", ""),
    (r"(?<![가-힣])제가\s+", ""),
    (r"(?<![가-힣])저도\s+", ""),
    (r"(?<![가-힣])내가\s+", ""),
    (r"(?<![가-힣])저희(?:는|가|의)?\s+", ""),
    (r"(?<![가-힣])저의\s+", ""),
    (r"지 마시고", "지 말고"),
    (r"지 마시고는", "지 말고"),
    (r"(?<![가-힣])제 생각에는\s*", "일반적으로 "),
    (r"(?<![가-힣])제 기준(?:으로는|에서는|으로)?\s*", "기준상 "),
    (r"솔직히\s*", ""),
    (r"솔직\s*후기", "사용 후기"),
    (r"개인적으로\s*", ""),
    (r"정말(?:로)?\s*", ""),
    (r"진짜(?:로)?\s*", ""),
    (r"완전(?:히)?\s*", ""),
    (r"엄청\s*", "매우 "),
    (r"무지\s*", "매우 "),
    (r"겁나\s*", "매우 "),
    (r"너무\s*", "매우 "),
    (r"딱\s*", ""),
    (r"그냥\s*", ""),
    (r"막상\s*", "실제로 "),
    (r"(?<![가-힣])막\s+", ""),
    (r"진심(?:으로)?\s*", ""),
    (r"꿀팁(?:입니다|이에요|이죠|!)?\s*", ""),
    (r"(?<=[가-힣])\s*!!+", "."),
    (r"(?<=[가-힣])~+\s*", ""),
]


def _clean_slang(text: str) -> str:
    text = SLANG_RE.sub("", text)
    text = SMILEY_RE.sub("", text)
    text = BANG_RE.sub("", text)
    text = TILDE_TAIL_RE.sub("", text)
    return text


def apply_replacements(text: str) -> str:
    for pat, rep in REPLACE_RULES:
        text = re.sub(pat, rep, text)
    return re.sub(r"\s{2,}", " ", text).strip()


def droppable(sentence: str) -> bool:
    """정보 없이 상투어·수다·후기 체험담으로만 된 문장인지."""
    s = sentence.strip()
    if not s:
        return True
    # 개인 체험담(후기·내돈내산·써보니·다녀왔)은 숫자 사실이 없는 한 버린다.
    if REVIEW_DROP_RE.search(s) and not re.search(r"\d{2,}", s.replace(" ", "")):
        return True
    if DROP_RE.search(s):
        # 상투 표현이 있어도 사실 정보가 길게 붙은 문장은 살린다.
        return len(s) < 90 or bool(re.search(r"(?:하세요|해 보세요|보세요|드릴게요|드리겠습니다|않으실까요)\W*$", s))
    return False


# ────────────────────────────── 서술어 변환 ──────────────────────────────
def _tail_convert(tail: str, q: bool) -> str:
    """문장 끝 서술부를 뉴스체로 바꾼다. tail 은 문장부호를 뗀 나머지."""
    if not tail:
        return tail
    words = tail.split(" ")
    last = words[-1]
    head = tail[: len(tail) - len(last)]
    new = _convert_word(last, q)
    return head + new


def _convert_word(word: str, q: bool) -> str:
    if not word or not _is_hangul(word[-1]):
        return word

    def cut(n: int) -> str:
        return word[:-n] if n else word

    # ── 회상·전언·이유 등 요체 어미 ──
    for suf in ("더라고요", "더라구요"):
        if word.endswith(suf):
            base = cut(len(suf))
            return _pred(base, q)
    if word.endswith("거든요"):
        base = cut(3)
        return _pred(base, q)
    if word.endswith("잖아요"):
        base = cut(3)
        return _pred(base, q)
    if word.endswith("네요"):
        return _pred(cut(2), q)
    if word.endswith("군요"):
        return _pred(cut(2), q)
    if word.endswith("지요"):
        # 간접 의문(쌓였는지요·먹을지요)은 명사형 어미를 떼고 서술형으로 옮긴다.
        if len(word) >= 4 and word[-3:-1] in ("는지", "은지", "던지", "을지"):
            return _pred(cut(3), q)
        return _pred(cut(2), q)
    if word.endswith("죠"):
        return _pred(cut(1), q)
    if word.endswith("텐데요"):
        return cut(3) + ("것입니까" if q else "것입니다")
    if word.endswith("는데요") or word.endswith("던데요"):
        return _pred(cut(3), q)
    if word.endswith("은데요"):
        return _pred(cut(3), q)
    if word.endswith("데요") and len(word) >= 3 and _is_hangul(word[-3]) and _split(word[-3])[2] == "ㄴ":
        base = cut(2)  # 아닌데요 → 아닌
        base = base[:-1] + _drop_jong(base[-1])  # 아닌 → 아니
        return _pred(base, q)
    if word.endswith(" 바랍니다") or word == "바랍니다" or word.endswith("하시기 바랍니다"):
        return word  # 이미 ~합니다체 권유형(적립하시기 바랍니다) — 다시 돌려도 그대로 둔다
    if word.endswith("답니다") or word.endswith("랍니다"):
        base = cut(3)
        if base and _is_hangul(base[-1]) and _split(base[-1])[2] == "ㄴ":
            base = base[:-1] + _drop_jong(base[-1])  # 된답니다 → 되 → 됩니다
        return _pred(base, q)
    if word.endswith("입니다") or word.endswith("습니다") or word.endswith("ㅂ니다") or word.endswith("합니다"):
        return word
    if q and word.endswith("습니까") or q and word.endswith("ㅂ니까"):
        return word

    # ── 청유·의도 ──
    if word.endswith("을께요"):
        return cut(3) + ("겠습니까" if q else "겠습니다")
    if word.endswith("께요") and len(word) >= 3 and _is_hangul(word[-3]) and _split(word[-3])[2] == "ㄹ":
        base = cut(2)
        base = base[:-1] + _drop_jong(base[-1])
        return base + ("겠습니까" if q else "겠습니다")
    if word.endswith("을게요"):
        return cut(3) + ("겠습니까" if q else "겠습니다")
    if word.endswith("게요") and len(word) >= 3 and _is_hangul(word[-3]) and _split(word[-3])[2] == "ㄹ":
        base = cut(2)
        base = base[:-1] + _drop_jong(base[-1])
        return base + ("겠습니까" if q else "겠습니다")
    if word.endswith("을래요"):
        return cut(3) + ("겠습니까" if q else "겠습니다")
    if word.endswith("래요") and len(word) >= 3 and _is_hangul(word[-3]) and _split(word[-3])[2] == "ㄹ":
        base = cut(2)
        base = base[:-1] + _drop_jong(base[-1])
        return base + ("겠습니까" if q else "겠습니다")
    if word.endswith("을까요") or word.endswith("ㄹ까요"):
        base = word[:-3] if word.endswith("을까요") else word[:-3]
        return polite(_stem_or_self(base), True)
    if word.endswith("까요"):
        return polite(_stem_or_self(cut(2)), True)
    if word.endswith("겠어요"):
        return polite(cut(2), q)

    # ── 의문 ──
    if word.endswith("나요") or word.endswith("가요") and len(word) > 2:
        return polite(_stem_or_self(cut(2)), True)
    if word.endswith("으신가요") or word.endswith("신가요"):
        base = cut(4) if word.endswith("으신가요") else cut(3)
        return polite(base + "시", True)

    # ── 명령·권유 ──
    if word.endswith("마세요"):
        return cut(3) + "말아야 합니다"
    if word.endswith("하세요") or word.endswith("하십시오"):
        n = 3 if word.endswith("하세요") else 4
        return cut(n) + "해야 합니다"
    if word.endswith("으세요"):
        return aya(cut(3)) + "야 합니다"
    if word.endswith("세요"):
        return aya(cut(2)) + "야 합니다"
    if word.endswith("시죠"):
        return cut(2) + "해야 합니다"

    # ── 서술 ──
    if word.endswith("아니에요") or word.endswith("아니어요") or word.endswith("아니예요"):
        return "아닙니다"
    if word in ("거예요", "거에요", "것이에요", "거죠", "것이죠", "거야", "것이야"):
        return "것입니다"
    if word.endswith("이예요"):
        return cut(3) + "입니다"
    if word.endswith("이에요"):  # 점이에요 → 점입니다 (서술격 조사 '이'가 흡수된다)
        base = cut(3)
        if base.endswith("이"):
            return base + "입니다"
        return base + "입니다" if base else "입니다"
    if word.endswith("에요") or word.endswith("예요"):
        return cut(2) + "입니다"
    if word.endswith("이구요"):
        return _pred(cut(3), q)
    if word.endswith("고요"):
        base = cut(2)
        if base.endswith("고"):
            base = base[:-1]
        return _pred(base, q)
    if word.endswith("해요"):
        return cut(2) + "합니다"
    if word.endswith("여요"):
        return polite(cut(2) + "이", q)
    if word.endswith("어요") and len(word) >= 3 and _is_hangul(word[-2]) and _split(word[-2])[2] == "ㅆ":
        return polite(cut(2), q)
    if word.endswith("았어요") or word.endswith("었어요") or word.endswith("했어요") or word.endswith("였어요"):
        return polite(cut(2), q)
    if word.endswith("아니에요") or word.endswith("아니어요"):
        return "아닙니다"
    if word.endswith("요"):
        stem = stem_of(cut(1))
        if stem:
            return polite(stem, q)
        return word
    # 신문 평서체(~한다)로 적힌 문장도 기사체(~합니다)로 맞춘다.
    # 명사 + '이다'(정도다·9회다)를 용언으로 잘못 보지 않도록, 확실한 어미만 바꾼다.
    if word.endswith("다") and len(word) >= 2 and _is_hangul(word[-2]):
        base = word[:-1]
        sure = False
        if base.endswith("는다"):
            base = base[:-2]
            sure = True
        elif base.endswith("는"):
            base = base[:-1]
            sure = True
        elif _split(base[-1])[2] == "ㄴ":
            base = base[:-1] + _drop_jong(base[-1])
            sure = True
        elif _split(base[-1])[2] == "ㅆ":
            sure = True
        elif _split(base[-1])[2] not in ("", "ㄴ", "ㄹ"):
            sure = True  # 받침 있는 용언 어간(좋다·많다·먹다)
        elif base[-1] in "했았었였겠" or base.endswith(("하", "되", "있", "없", "이", "시")):
            sure = True
        elif base in ADJ_STEMS:
            sure = True
        if sure and base and _is_hangul(base[-1]):
            return polite(base, q)
        return word

    # 요체가 아닌 반말 어미
    if word.endswith("더라") or word.endswith("더군"):
        return polite(_stem_or_self(word[:-2]), q)
    if word.endswith("잖아") or word.endswith("거든"):
        return _pred(cut(2), q)
    return word


VERB_I = ("보이", "쓰이", "쌓이", "모이", "닦이", "놓이", "덮이", "깨이", "쐬이", "지이", "채이", "쏘이")


def _pred(base: str, q: bool) -> str:
    """`~더라고요·~네요·~죠` 앞부분을 서술어로 바꾼다. 명사+이다(차이더라고요)도 구분한다."""
    base = (base or "").strip()
    if not base:
        return base
    if base == "이":
        return "입니다" if not q else "입니까"
    if base.endswith("이") and not base.endswith(VERB_I):
        if len(base) >= 2 and _has_jong(base[-2]):  # 생각이 → 생각입니다
            return base[:-1] + ("입니까" if q else "입니다")
        return base + ("입니까" if q else "입니다")   # 차이 → 차이입니다
    return polite(_stem_or_self(base), q)


def _stem_or_self(base: str) -> str:
    """`~더라고요`·`~네요` 처럼 어간이 그대로 드러난 꼬리에서 어간을 정리한다."""
    base = base.strip()
    if not base or not _is_hangul(base[-1]):
        return base
    if base.endswith("하") or _has_jong(base[-1]):
        return base
    if base.endswith("았") or base.endswith("었") or base.endswith("했") or base.endswith("였"):
        return base
    if _is_hangul(base[-1]):
        # 편해 → 편하, 다양해 → 다양하
        if base.endswith("해"):
            return base[:-1] + "하"
    return base


# ────────────────────────────── 문장 단위 처리 ──────────────────────────────
SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+")
TAIL_PUNCT = re.compile(r"([.!?…]+|~+|[”\"’」』)]*)$")
CLAUSE_YO = re.compile(r"([가-힣]+요),(?=\s|$)")


IYEO = re.compile(r"([가-힣]+요)\s+(이며|이고)(?=[\s,])")


def _clause_fix(text: str) -> str:
    """문장 중간 `~요,` 절은 문어형으로 바꾼다(`~는데,` / `~습니다.`)."""
    text = IYEO.sub(lambda m: _convert_word(m.group(1), False) + ".", text)
    def repl(m: re.Match) -> str:
        w = m.group(1)
        if w.endswith(("는데요", "ㄴ데요", "은데요", "지만요", "면서요", "고요", "거든요", "서요", "다면요")):
            return w[:-1] + ","
        if w.endswith(("지요", "죠")):
            return w[:-1] + ","
        return _convert_word(w, False) + ". "

    return CLAUSE_YO.sub(repl, text)


def _inside_quote(sentence: str) -> bool:
    opens = sum(sentence.count(c) for c in "“‘「『")
    closes = sum(sentence.count(c) for c in "”’」』")
    return opens > closes


MID_YO = re.compile(
    r'(?<![가-힣])([가-힣]{1,14}(?:는데요|ㄴ데요|은데요|거든요|더라고요|더라구요|잖아요|겠어요|'
    r'하세요|으세요|세요|을게요|을래요|았어요|었어요|했어요|였어요|해요|이에요|예요|돼요|'
    r'드려요|보여요|아요|어요|여요|네요|군요|지요|죠))(?=[, ]+["“]?[가-힣0-9])'
)


def _mid_sentence_fix(text: str) -> str:
    """줄바꿈 때문에 문장부호 없이 이어진 ~요체를 문장 경계로 끊어 준다."""
    def repl(m: re.Match) -> str:
        word = m.group(1)
        if word.endswith(("는데요", "ㄴ데요", "은데요", "고요", "거든요")):
            return word[:-1] + ","
        if word.endswith("잖아요"):
            return word[:-3] + "습니다."
        if word.endswith("죠"):
            return word[:-1] + "습니다."
        return _convert_word(word, False) + "."

    return MID_YO.sub(repl, text)


def rewrite_sentence(sentence: str) -> str:
    s = sentence.strip()
    if not s:
        return ""
    if droppable(s):
        return ""
    s = _clean_slang(s)
    s = apply_replacements(s)
    s = _clause_fix(s)
    m = TAIL_PUNCT.search(s)
    punct = m.group(1) if m else ""
    core = s[: m.start()] if m else s
    if punct.startswith("!"):
        punct = "."
    if _inside_quote(core):
        # 인용문 안의 말투는 원문 그대로 둔다.
        return (core + punct).strip()
    q = "?" in punct
    core = _mid_sentence_fix(core)
    core = _tail_convert(core, q)
    if q and not core.endswith(("까", "니까")):
        pass
    return (core + punct).strip()


def rewrite(text: str, mode: str = "news") -> str:
    """요약·본문 문자열 전체를 뉴스체로 바꾼다."""
    if not text:
        return ""
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    out = []
    for sent in SENT_SPLIT.split(text):
        if not sent.strip():
            continue
        fixed = rewrite_sentence(sent)
        if fixed:
            out.append(fixed)
    joined = " ".join(out)
    joined = re.sub(r"\s{2,}", " ", joined).strip()
    # 명사형 어미가 남아 "쌓였는습니다"처럼 깨진 형태가 나오지 않게 한 번 더 바로잡는다.
    joined = re.sub(r"(?<=[가-힣])는(습니[다까])", r"\1", joined)
    joined = re.sub(r"(?:^|\s)[,·]+\s*", " ", joined)
    # 후기·체험담 표현은 뉴스 문체에 남기지 않는다.
    if mode == "news":
        joined = strip_review(joined)
    return joined.strip()


FINITE_TAIL = re.compile(r"(?:니다|겠습니다)$")


def finish_sentence(text: str) -> str:
    """서술형으로 끝났는데 마침표가 없는 줄에 마침표를 붙인다."""
    t = (text or "").rstrip()
    if not t or t.endswith((".", "?", "!", "…", "다.", ":", "·", ",")):
        return t
    if FINITE_TAIL.search(t):
        return t + "."
    return t


SENT_TAIL = re.compile(r"(?:다|요|까|죠|네|냐|니|함|음)[.!?…]?$|[.?!…]$")


def ends_sentence(text: str) -> bool:
    """문장이 끝난 줄인지(마침표·서술 어미로 끝나는지)."""
    t = (text or "").strip()
    return bool(SENT_TAIL.search(t))


def rewrite_title(title: str) -> str:
    """기사 제목을 신문 표제 문체로 다듬는다(`!`·`~` 제거, 요체 → `~한다`)."""
    t = (title or "").strip()
    if not t:
        return t
    t = SLANG_RE.sub("", t)
    t = re.sub(r"[?？]{2,}", "?", t)
    t = re.sub(r"\s*[!]{2,}\s*", ", ", t)      # 가운데 느낌표는 쉼표로
    t = re.sub(r"\s*!\s*$", "", t)              # 끝 느낌표는 지운다
    t = re.sub(r"\s*!\s*", ", ", t)
    t = re.sub(r"\s+([\"”’」』])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t)
    t = t.rstrip(" ,")
    t = re.sub(r"\s*~\s*", " ", t).strip()
    t = re.sub(r"\s{2,}", " ", t)
    # 제목에 남은 후기 표현(후기·내돈내산·솔직 리뷰·써보니)은 지운다.
    t = strip_review(t)
    t = re.sub(r"\s*[｜|]\s*(?=$)", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    tail = t.split(" ")[-1]
    if not _is_hangul(tail[-1]) if tail else True:
        return t
    if tail[-1] in "?!":
        return t
    if tail.endswith(("요", "죠", "네", "군", "다", "까", "지")):
        m = re.search(r"([가-힣]+)$", t)
        if not m:
            return t
        word = m.group(1)
        new = _title_word(word)
        t = t[: m.start()] + new
    return t.strip()


def _title_word(word: str) -> str:
    for suf in ("더라고요", "더라구요"):
        if word.endswith(suf):
            return plain(_stem_or_self(word[: -len(suf)]))
    if word.endswith("거든요"):
        return plain(_stem_or_self(word[:-3]))
    if word.endswith("네요") or word.endswith("군요"):
        return plain(_stem_or_self(word[:-2]))
    if word.endswith("지요") or word.endswith("죠"):
        return plain(_stem_or_self(word[:-2] if word.endswith("지요") else word[:-1]))
    if word.endswith("는데요"):
        return plain(_stem_or_self(word[:-3]))
    if word.endswith("마세요"):
        return word[:-3].rstrip() + " 말아야 한다".lstrip()
    if word.endswith("마요"):
        return word[:-2] + " 말아야 한다"
    if word.endswith("하세요") or word.endswith("하십시오"):
        return word[:-3] + "해야 한다"
    if word.endswith("으세요"):
        return aya(word[:-3]) + "야 한다"
    if word.endswith("세요"):
        return aya(word[:-2]) + "야 한다"
    if word.endswith("을께요"):
        return cut(3) + ("겠습니까" if q else "겠습니다")
    if word.endswith("께요") and len(word) >= 3 and _is_hangul(word[-3]) and _split(word[-3])[2] == "ㄹ":
        base = cut(2)
        base = base[:-1] + _drop_jong(base[-1])
        return base + ("겠습니까" if q else "겠습니다")
    if word.endswith("을게요"):
        return word[:-3] + "겠다"
    if word.endswith("겠어요"):
        return word[:-2] + "다"
    if word.endswith("예요"):
        return word[:-2] + "이다"
    if word.endswith("해요"):
        return word[:-2] + "한다"
    if word.endswith("어요"):
        if len(word) >= 3 and _split(word[-2])[2] == "ㅆ":
            return word[:-2] + "다"  # 아꼈어요 → 아꼈다
        stem = stem_of(word[:-1])
        return plain(stem) if stem else word
    if word.endswith("아요") or word.endswith("요"):
        stem = stem_of(word[:-1])
        return plain(stem) if stem else word
    return word


if __name__ == "__main__":  # 빠른 확인용
    tests = [
        "확인해 보세요!",
        "정리해 드릴게요.",
        "월급이 올랐어요.",
        "좋은 하루 되세요.",
        "어려워요.",
        "1분 만에 끝낼 수 있어요.",
        "많이 힘드셨죠?",
        "이제 어떻게 해야 하나요?",
        "지금 바로 확인해 보세요!",
        "꼭 기억해 두세요.",
        "제가 이용한 택시는 편했어요.",
    ]
    for t in tests:
        print(f"{t}  ->  {rewrite(t)}")
