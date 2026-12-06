# 인포투데이 뉴스 (news.infotoday.kr)

여행·경제·리빙·쇼핑·앱테크 생활 정보를 매일 모아 전하는 뉴스 사이트입니다.
세 개의 네이버 블로그(rkwhr83 · all-withyou · nj9415)에 올라온 글을 RSS로 받아
정적 페이지로 다시 만들어 GitHub Pages로 서빙합니다.

## 구조

| 경로 | 설명 |
| --- | --- |
| `index.html` | 메인. 최신 20건을 서버에서 그리고, `data.json`으로 검색·더 보기 |
| `data.json` | 전체 기사 목록(제목·요약·날짜·카테고리·썸네일 경로) |
| `p/{id}.html` | 기사별 정적 페이지(고유 title·canonical·OG·JSON-LD·애드센스) |
| `c/{slug}.html` | 카테고리 페이지(여행·경제·리빙·쇼핑·앱테크) |
| `assets/img/` | 썸네일(800px, 16:9) · `fallback.svg` · `logo.png` · `favicon.svg` |
| `scripts/build.py` | RSS 수집 → 병합 → 본문 수집 → 문체 교정 → 이미지 → 페이지·사이트맵 생성 |
| `scripts/news_style.py` | 뉴스 문체 교정기(`~요`체 → `~입니다/~습니다`체, AI 상투어·구어체 제거) |
| `scripts/STYLE.md` | 기사 문체 지침(뉴스 기사 전용 단정한 `~입니다/~습니다`체) |
| `scripts/config.json` | 블로그·카테고리·분류 키워드·홈판 제목(HOME_TITLES) 설정 |
| `scripts/verify.py` | 빌드 결과 검증(필수 태그·링크·보존 파일·용량) |
| `scripts/cache/*.txt` | 기사 본문 텍스트 캐시(재빌드 시 재사용) |
| `scripts/update-news.workflow.yml` | 매일 자동 갱신 GitHub Actions 워크플로 원본 |
| `sitemap.xml` · `feed.xml` · `404.html` | 자동 생성 |

## 빌드

```bash
python3 scripts/build.py              # RSS 수집 + 전체 재생성
python3 scripts/build.py --offline    # 네트워크 없이 현재 data.json으로만 재생성
python3 scripts/build.py --no-images  # 이미지 내려받기 생략
python3 scripts/verify.py             # 결과 검증
```

`build.py`는 표준 라이브러리만으로 동작하고, Pillow가 있으면 이미지를 800px·16:9로 다듬습니다
(없으면 원본 그대로 저장).

## 문체 (뉴스 기사 전용)

이 사이트는 블로그가 아니라 뉴스입니다. 제목·요약·본문은 **단정한 `~입니다 / ~습니다`체**로만
씁니다. `~요`체(해요체), `~더라고요·~거든요·~죠` 같은 친근한 구어체, `ㅋㅋ`·`ㅎㅎ`·느낌표 남발,
"이번 글에서는 ~ 알아보겠습니다"·"지금 바로 확인해 보세요"·"놓치지 마세요" 같은 AI 상투어는
쓰지 않습니다. 전체 규칙은 [`scripts/STYLE.md`](scripts/STYLE.md)에 있습니다.

이 규칙은 `scripts/build.py`가 매 빌드마다 `scripts/news_style.py`로 자동 적용합니다.
새 글이 RSS로 들어와도 요약·본문·제목이 같은 후처리를 거치므로 `~요`체가 다시 올라가지 않고,
`scripts/verify.py`가 남은 `~요`체·깨진 활용(`~합니니다`, `~엡니다`)을 발견하면 빌드를 멈춥니다.

## 절대 바꾸면 안 되는 파일

`CNAME`(news.infotoday.kr), `ads.txt`(pub-7295173736023787), `robots.txt`(Sitemap 주소).
`build.py`는 이 세 파일을 다시 쓰지 않고, 내용이 규칙과 다르면 빌드를 중단합니다.
애드센스 메타·스크립트와 검색엔진 소유권 확인 태그는 모든 페이지 템플릿에 고정돼 있습니다.

## 자동 갱신

`.github/workflows/update-news.yml` 이 매일 KST 07:30 / 12:30 / 20:30 에
빌드 → 검증 → 변경분 커밋·푸시를 실행하도록 작성돼 있습니다.

> 현재 저장소에는 이 워크플로 파일이 아직 올라가 있지 않습니다.
> Pickle GitHub 연결(App)에 `Workflows` 권한이 없어 푸시가 거부되기 때문입니다.
> 권한을 추가한 뒤 `scripts/update-news.workflow.yml` 을
> `.github/workflows/update-news.yml` 로 복사해 푸시하면 자동 갱신이 시작됩니다.

## 카테고리 분류

`scripts/config.json`의 `category_rules` 키워드 점수 + 블로그 기본 카테고리로 자동 분류합니다.
처음부터 사람이 정해 둔 기존 글은 `catLocked: true`로 고정돼 있고, 이후 수집분만 규칙을 다시 적용합니다.
같은 날 세 블로그가 같은 주제(일일 퀴즈·운세·환율 등)를 올리면 목록 첫 화면에서는 가장 최근 글만 보이고,
나머지는 `dup: true`로 표시해 개별 페이지·카테고리·검색에는 그대로 남깁니다.
