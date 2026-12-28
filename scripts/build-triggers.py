#!/usr/bin/env python3
"""inbox/wiki → recall 훅이 쓸 트리거 인덱스(triggers.json)·낱말 역색인(recall-lex.json)·증상 문구(symptoms.json) 생성.

Role: 결정적 빌드. LLM 호출 없음 — frontmatter 와 본문을 읽어 색인한다.
Key Features: 엔티티 별칭 정규화, 한국어 동의어, 의도 키워드, 위험 트리거 제외, 랭킹, volatile 표식,
              supersedes 엣지 제외, open conflict 색인, 읽힘률(r) 집계, harness shadow 색인, 낱말 역색인,
              증상 문구 색인, 새 분류(type·when·symptoms·scope) 읽기, 제품 하위 페이지(`entity:`)
Dependencies: 표준 라이브러리 + scripts/recall_text.py(낱말 규칙·역색인 — 프롬프트 훅과 공유), scripts/note_schema.py(분류 규칙), scripts/kit_paths.py(위키 폴더)
Notes:
  - `status: ingested` 는 **어느 주장 단위의 range 가 인용할 때만** 제외 — 그 주장으로 소환되니 중복이다.
    아무도 인용 안 하는 ingested 노트는 계속 포함한다. 빼면 지식이 어디에도 안 남는다.
    페이지가 인용하지만 평문단·출처 목록 같은 단위 밖에서만 인용하는 노트도 원본 항목으로 되살린다.
    전에는 "페이지가 인용하면 제외" 라 이런 노트 113건이 노트로도 주장으로도 소환되지 않았다. 되살리는 것은
    INDEXED_KINDS 뿐이다 — 흡수된 harness 는 주입되지 않으므로 되살려도 shadow 기록만 는다.
  - 역색인 은 항목마다 (강한 글, 약한 글)의 낱말 목록이다. 제목 한 줄에는 증상·원인 낱말이 없어 증상
    질문이 정답 주장에 닿지 못했다. 강한 글 = 제목 t + range 가 인용한 노트들의 제목, 약한 글 = range 본문(원본
    노트는 노트 본문, 페이지 통째 항목은 없음). 인용은 `range` 로만 판정한다 — 전체 범위로 재면 상위 소제목이 하위
    주장의 낱말까지 가져가 더 구체적인 하위를 이긴다. 번호는 **정렬이 끝난** notes 의 번호라 정렬 뒤에 만든다.
  - 역색인은 triggers.json 에 넣지 않고 같은 폴더의 recall_text.LEX_NAME 에 따로 쓴다(커밋하지 않음). 노트 하나만
    늘어도 번호가 밀려 거의 전부 바뀌므로, 커밋되는 파일에 두면 저장소가 커밋마다 최대 445KB 늘었다. 역색인을 안 쓰는
    도구 훅이 Bash 호출마다 그만큼 더 읽는 것도 피한다. 두 파일의 짝은 `key`(recall_text.index_key)로 맞춘다 —
    git 되돌리기·pull 로 triggers.json 만 바뀌면 key 가 어긋나고, 훅은 다시 빌드할 때까지 제목만으로 돈다.
  - `pj` 는 주장 단위가 인용한 노트들의 project 목록('unknown' 제외, 비면 생략). 주장 항목의 `p` 는 늘 'wiki' 라
    어느 프로젝트에서 겪은 일인지 알 수 없었다. `p` 의 뜻은 그대로 둔다 — 도구 훅·실패 훅이 읽는다.
  - `status: superseded` 와 누군가 `supersedes:` 로 지목한 dedup_key 는 제외 — 뒤집힌 주장이 recall 을 타면
    오염 비용이 크다. 옛 노트를 편집하지 않고도 빠지게 하는 것이 이 엣지의 목적(감사 추적 보존).
  - kind decision/domain-fact 는 제외 — 각각 사람검색·전용스킬 담당이라 훅 대상 아님.
  - kind harness 는 색인에 **넣되** `shadow: true` 를 단다. 훅은 shadow 를 주입 목록에서 빼고 매칭만
    로그에 남긴다 — 색인에서 통째로 빼면 주입 기록이 원리적으로 0이라 승격 후보 감지가 영영 0건이 된다
    . 상시 주입 비용은 shadow 로 0을 유지한다.
  - `.recall.log` 가 있으면 항목에 `r: [주입, 읽힘]` 을 단다. 야간 리포트가 읽는다.
    로그는 gitignore 라 클론마다 다르지만 색인도 로컬 빌드라 문제없다.
  - `wiki/conflicts/` 는 `status: open` 일 때만 색인하고 `conflict` 표식을 단다 — 훅이 [모순 미해결] 꼬리표를 붙인다.
  - 노트 추가·수정 후 재실행. 훅은 산출물만 읽으므로 빌드 안 하면 반영 안 됨.
  - 주장 단위 항목: entities/concepts/topics 페이지를 `##`/`###` 소제목·`- **굵은 글머리**` 단위로
    쪼개 항목(`a`=anchor, `c`=1)을 따로 만든다. 노트 723건이 페이지에 흡수된 뒤 소환 단위가 "H1 — 인용문
    110자"가 돼 행동 지침이 안 됐고, 허브 페이지(claude-code·github)가 주입을 독식했다. 단위가 있는 페이지
    항목엔 `hub: 1` 을 달아 훅이 감점한다. anchor 규약은 평가기·훅과 공유하는 계약이니 `anchor_of` 를 함부로
    바꾸지 말 것.
  - entity 페이지는 파일명만 트리거한다. 선언 entities 합집합은 concepts/topics 에만 — github.md 가
    claude-code 를 부수 선언했다고 claude-code 매칭에 끌려오던 오발 차단.
  - `r` 은 (세션, 파일) 쌍 단위 [주입 세션 수, 읽힘 세션 수]. READ_MEASURE_SINCE 이전 로그는 무시한다.
  - `--out <경로>` 로 산출 위치를 바꿀 수 있다(측정 중인 기본 색인을 건드리지 않고 시험 빌드할 때). 역색인은 그 경로와
    같은 폴더에 쓰므로 **다른 폴더**를 줘야 한다 — `_generated/` 안의 다른 이름을 주면 실사용 역색인을 덮는다.
  - 빌드는 산출 폴더마다 하나씩만 돈다(build_lock). 정본화·야간·캡처 훅이 저마다 이 스크립트를 부른다.
  - 중첩 단위: 하위 단위(`- **글머리**`·`###`)를 품은 소제목 단위는 남기되(anchor 보존) 근거 범위
    `range` 를 "하위 단위가 덮지 않는 자기 줄"로 좁힌다. 안 좁히면 상위 `##` 가 하위 글머리 인용의 엔티티·
    날짜를 전부 물려받아 엔티티 +10 으로 더 구체적인 하위 주장을 이겼다(상위 101건, 그중 굵은 글머리 2개+
    64건). 삭제안은 기각 — 상위 101건 중 40건이 하위 앞에 자기 문단을 갖고 인용 32줄이 상위에만 있다.
    lint 의 커버리지는 `_mk_unit` 에 넘기는 슬라이스(전체 범위)로 재므로 이 변경과 무관하다.
  - 새 분류: 자동 색인에 넣을지는 note_schema.auto_eligible 하나로 정한다. `type` 을 단 노트는 type 이, 안 단
    옛 노트는 kind 가 정하므로 새 칸이 없는 자료에서는 산출이 전과 같다. `k` 칸은 훅·집계가 옛 kind 값으로 읽어 그 말로 옮겨 적는다.
  - `when`(노트)과 `언제:` 줄(페이지 주장)은 제목과 같은 무게의 강한 글이다. 표시되는 제목 `t` 에는 넣지 않는다.
  - symptoms.json 은 도구 출력에 **글자 그대로** 나온 오류 문구로 소환하는 색인이다. 노트의 `symptoms` 와 페이지 주장의 `증상:` 줄에서
    모은다. fact·decision 노트의 것은 뺀다 — 그 둘은 자동으로 띄우지 않기로 한 분류다. harness 는 넣는다: 문구가 실제로 나온 때에만
    뜨므로 상시 주입이 아니다. 제목은 색인과 같은 것을 써서 어느 통로로 떠도 같은 주장으로 보인다.
  - `pe` 는 frontmatter 에 `entity: <제품>` 을 단 하위 페이지의 제품 이름이다. 파일명(`braze-sdk`) 대신 이것이 트리거가 되고,
    실패 훅이 "그 제품 자기 페이지" 를 가릴 때 쓴다. `entity:` 가 없는 페이지에는 달지 않는다.
  - `근거` 등 출처성 소제목은 NO_BULLET_HEADINGS — 링크 목록이라 주장이 아니다.
"""
import os, re, json, glob, sys, time, datetime, argparse, contextlib, fcntl, hashlib, unicodedata

# wiki-lint·ingest-plan·canonicalize 는 이 파일을 경로로 불러온다. 그때는 이 폴더가 모듈 검색 경로에 없을 수 있다
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import note_schema
import recall_text

from kit_paths import INBOX, WIKI  # noqa: E402
OUT = os.path.join(WIKI, "wiki", "_generated", "triggers.json")
RECALL_LOG = os.path.join(INBOX, ".recall.log")
SYMPTOMS_NAME = "symptoms.json"   # 색인과 같은 폴더에 둔다
SYMPTOM_MIN = 8          # 이보다 짧은 문구는 아무 출력에나 들어 있다(노트 규약의 하한과 같다)

# 훅이 색인하는 kind — 나머지는 소환 경로가 따로 있다. 페이지는 이 표로, 노트는 note_schema.auto_eligible 로 정한다
INDEXED_KINDS = ("platform", "verification", "craft-visual")

# 색인은 되지만 주입은 안 되는 kind. 매칭만 세어 승격 후보를 뽑는 shadow 카운터용.
# harness 승격(~/.claude/CLAUDE.md)은 상시 주입이라 오염 비용이 최대 — 사람만 판단한다
SHADOW_KINDS = ("harness",)

# 같은 대상의 표기 흔들림 흡수. 왼쪽(변형) → 오른쪽(정본)
ENTITY_ALIAS = {
    "gh": "github", "codex": "codex-cli", "google-chrome": "chrome",
    "gcp-secret-manager": "secret-manager", "nodejs": "node",
    "nano-banana-pro": "nano-banana", "radix-ui": "radix",
}

# 트리거로 쓰면 오발이 확실한 것 — 노트는 남되 엔티티 소환만 끈다
# meta: 단위 밖 인용 노트를 되살리며 새로 들어온 이름. 도구 훅이 HTML `<meta …>` 가 든 명령마다
# 광고 노트를 붙였다. 광고 쪽은 meta-ads·meta-ad-library 가 따로 있다
ENTITY_NOTRIGGER = {"head", "lab", "bash", "npm", "chrome", "meta"}

# 모델·하네스 버전이 만료축인 엔티티. 이 노트들만 소환 시 "관측 시점" 꼬리표가 붙는다.
# 플랫폼 지식(BigQuery·AppsFlyer)은 모델이 좋아져도 안 없어지므로 대상이 아니다 —
# 전부에 붙이면 꼬리표가 배경소음이 돼 정작 만료된 노트를 못 걸러낸다.
VOLATILE_ENTITIES = {
    "claude-code", "claude", "codex", "codex-cli", "opencode",
    "cursor", "pause-work", "superpowers", "gemini", "openai", "anthropic",
}
# 모델명 엔티티는 목록으로 관리하면 새 모델이 나올 때마다 누락된다 — 패밀리 접두사로 잡는다.
# `-|$` 로 앵커해서 "geminids" 같은 무관한 낱말이 걸리지 않게 한다.
VOLATILE_PAT = re.compile(
    r"^(gpt|claude|opus|sonnet|haiku|fable|gemini|llama|mistral|grok|qwen|deepseek|o[0-9])(-|$)")
# 동음이의어 예외 — bare `opus` 는 오디오 코덱(wiki/entities/opus.md)이다. 모델 노트는 `claude-opus-*`·`opus-4`
# 처럼 하이픈 접미가 붙으므로 bare 만 빼도 모델축 판정은 안 잃는다.
VOLATILE_EXCLUDE = {"opus"}


def is_volatile(entities):
    """만료축이 모델·하네스인가. 플랫폼 지식은 모델이 좋아져도 안 없어진다."""
    return any(e not in VOLATILE_EXCLUDE and (e in VOLATILE_ENTITIES or VOLATILE_PAT.match(e))
               for e in entities)

# 엔티티 매칭 패턴 오버라이드(정본 이름 대신). bare "opus" 는 모델명 언급("opus 로 돌려")에 오매칭된다 —
# 코덱 문맥 표기만 남긴다. ffmpeg `-c:a libopus` 는 libopus 로 계속 잡힌다.
PATTERN_OVERRIDE = {"opus": ["libopus", "opus codec", "opus 코덱"]}

# 한국어 프롬프트에서도 잡히게. 정본 엔티티 ← 한국어 표기들
KO_SYNONYM = {
    "bigquery": ["빅쿼리"], "appsflyer": ["앱스플라이어"], "amplitude": ["앰플리튜드"],
    "braze": ["브레이즈"], "google-sheets": ["구글시트", "구글 시트", "스프레드시트"],
    "naver-blog": ["네이버 블로그", "네이버블로그"], "apps-script": ["앱스스크립트", "앱스 스크립트"],
    "dooray": ["두레이"], "vercel": ["베르셀"], "github": ["깃허브"], "git": ["깃"],
    "claude-code": ["클로드 코드", "클코"], "playwright": ["플레이라이트"],
    "youtube": ["유튜브"], "tiktok-creative-center": ["틱톡"], "meta-ads": ["메타 광고"],
    # "메타 광고 라이브러리" 는 meta-ads 별칭에만 걸려 스크래핑 함정(meta-ad-library)이 안 떴다
    "meta-ad-library": ["광고 라이브러리", "ad library"],
}

# kind 기반 의도 트리거. 찾기는 역색인 겹침으로 고르므로 이 표를 읽지 않는다.
# 1글자 한국어는 금지(검색의 '색' 처럼 다른 낱말에 박혀 오발).
INTENT = {
    "verification": ["검증", "테스트", "리뷰", "게이트", "검수", "회귀", "커버리지", "채점",
                     "통과 기준", "재현", "regression", "coverage", "assert", "eval", "lint", "qa"],
    "craft-visual": ["디자인", "레이아웃", "폰트", "타이포", "컬러", "색상", "대비", "여백",
                     "시안", "목업", "정렬", "그림자", "아이콘", "로고", "배너", "mockup", "spacing"],
}


def parse(path):
    txt = open(path, encoding="utf-8").read()
    if not txt.startswith("---\n"):
        return None
    end = txt.find("\n---\n", 4)
    if end < 0:
        return None
    fm = {}
    for line in txt[4:end].split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip()
    body = txt[end + 5:]
    fm["_body"] = body
    m = re.search(r"^#\s+(.+)$", body, re.M)
    fm["_title"] = m.group(1).strip() if m else ""
    # wiki 페이지 제목은 고유명사뿐이라("BigQuery") 주입해도 정보가 없다 → 첫 blockquote 요약을 붙인다
    b = re.search(r"^>\s+(.+)$", body, re.M)
    fm["_blurb"] = re.sub(r"\[\[([^\]|]+\|)?([^\]]+)\]\]", r"\2", b.group(1)).strip() if b else ""
    return fm


def canon(e):
    e = note_schema.canon_entity(e)      # 저장 때 쓰는 이름표. `next.js` 처럼 갈린 표기도 같은 제품으로 모은다
    e = ENTITY_ALIAS.get(e, e)
    return None if e in ENTITY_NOTRIGGER else e


# 주장 단위가 아닌 "틀" 소제목. 괄호·가운뎃점 꼬리 변형까지 같은 것으로 본다(_heading_in).
GENERIC_HEADINGS = (
    "무엇", "핵심 사실", "History", "연결", "출처", "관련", "참고", "개요", "요약", "교훈",
    "쓸 만한 형태", "하면 안 되는 것", "현재 thesis", "thesis", "미해결", "적용", "규칙",
    "대응 원칙", "주의·트레이드오프", "반례·열린 질문", "설계 원칙",
    "근거", "소스", "참고 자료", "Sources", "References",
)
# 이 소제목 **아래의** 굵은 글머리도 단위로 안 만든다 — 링크 목록·출처 목록·변경 이력이라 주장이 아니다.
# 핵심 사실·교훈 아래 글머리는 진짜 주장이므로 여기 넣지 않는다.
# 근거·소스·참고 자료·Sources·References 는 출처 목록 절의 다른 이름이다. 정본화가 쓸 수 있는 이름이라 같이 막는다.
# 정확 일치·괄호 꼬리만 보므로 "판단 근거 — …" 같은 주장 소제목은 안 걸린다(_heading_in).
SOURCE_LIST_HEADINGS = ("근거", "소스", "참고 자료", "Sources", "References")
NO_BULLET_HEADINGS = ("연결", "출처", "History", "관련", "참고") + SOURCE_LIST_HEADINGS
UNIT_MIN_LEN = 12          # 이보다 짧은 소제목·글머리는 "훅 (Hooks)" 같은 분류명이라 지침이 안 된다
UNIT_T_SHORT = 25          # 이보다 짧으면 본문 첫 문장을 붙여야 주입 1줄만으로 뜻이 선다
UNIT_T_MAX = 160

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
BULLET_RE = re.compile(r"^- \*\*(.+?)\*\*(.*)$")
NUM_RE = re.compile(r"^\d+\.\s*")
WIKILINK_RE = re.compile(r"\[\[([^\]|]+\|)?([^\]]+)\]\]")
# 단위 범위 안의 inbox 노트 인용. `[[stem]]`·`[[stem|별칭]]`·맨 파일명 모두 잡고, 실재 노트로 거른다
CITE_RE = re.compile(r"(\d{4}-\d{2}-\d{2}-[^\s\]\|#,()'\"`]+)")


def anchor_of(text):
    """주장 단위 anchor. 평가기·훅과 공유하는 계약 — 규칙을 바꾸면 세 곳이 동시에 깨진다."""
    return re.sub(r"[^0-9a-z가-힣]+", "-", text.lower()).strip("-")[:60]


def _heading_in(text, names):
    """정확 일치 또는 괄호·가운뎃점 꼬리 변형("출처 (사례 5~9)", "미해결 · open question").
    맨 공백 접두로 넓히면 "규칙 위반이 …" 같은 진짜 주장 소제목까지 삼킨다."""
    return any(text == g or text.startswith((g + " (", g + "(", g + " ·")) for g in names)


def _is_generic(text):
    """틀 소제목인가(번호 뗀 텍스트 기준)."""
    return _heading_in(text, GENERIC_HEADINGS)


def _blocks_bullets(text):
    """이 소제목 아래 글머리를 단위에서 뺄 것인가."""
    return _heading_in(text, NO_BULLET_HEADINGS)


def _plain(s):
    """주입 1줄 표시용 — wikilink 를 표시텍스트로 풀고 굵게 표식만 뗀다(백틱은 유지)."""
    return WIKILINK_RE.sub(r"\2", s).replace("**", "").strip()


def _weak_text(s):
    """역색인의 약한 글 — wikilink 표적과 노트 파일명을 뺀다(표시글은 남긴다).

    표적은 연결 표시일 뿐인데 그대로 두면 `[[bigquery]]` 를 곁다리로 건 주장이 전부 그 낱말을 가진 것으로 잡힌다.
    """
    s = WIKILINK_RE.sub(lambda m: m.group(2) if m.group(1) else " ", s)
    return CITE_RE.sub(" ", s)


def _first_sentence(s, limit=80):
    """본문 첫 문장 limit 자까지. 문장 경계를 못 찾으면 그냥 자른다."""
    # 글머리 꼬리가 `**X**: …`·`**X** — …` 둘 다 있다 — 구분자를 안 떼면 "X — — …" 로 겹친다
    s = _plain(re.sub(r"^\s*(?:[-*>]\s+|[:：—–]+\s*)+", "", s.strip()))
    s = re.split(r"(?<=[.!?。])\s", s, maxsplit=1)[0]
    return s[:limit].rstrip()


def _body_lines(path):
    """frontmatter 를 뗀 본문 줄 목록."""
    txt = open(path, encoding="utf-8").read()
    if txt.startswith("---\n"):
        end = txt.find("\n---\n", 4)
        if end >= 0:
            txt = txt[end + 5:]
    return txt.split("\n")


def extract_units(lines):
    """본문 → 주장 단위 목록 [{kind, text, anchor, title, range_text}].

    단위 ① `##`/`###` 소제목(틀 소제목 제외) — 범위는 같은 레벨 이하 다음 소제목 직전.
    단위 ② 들여쓰기 없는 `- **X**` — 범위는 다음 `^- ` 또는 `^#` 직전.
    코드펜스 안의 `#`(셸 주석)·`- **` 는 구조가 아니므로 전부 건너뛴다.
    하위 단위를 품은 소제목 단위의 `range` 는 하위 단위 범위를 뺀 자기 줄만 남긴다(_own_ranges).
    """
    # 1패스: 펜스 밖 구조 줄만 표시 — 범위 종료 판정이 펜스 안 `#` 에 속지 않게
    in_fence, struct = False, []
    for ln in lines:
        if ln.startswith("```"):
            in_fence = not in_fence
            struct.append(None)
            continue
        if in_fence:
            struct.append(None)
            continue
        h = HEAD_RE.match(ln)
        if h:
            struct.append(("h", len(h.group(1))))
        elif ln.startswith("- "):
            struct.append(("b", 0))
        else:
            struct.append(None)

    units, stack, seen = [], {}, {}   # stack: 레벨 → 번호 뗀 소제목 텍스트
    spans = []                         # units 와 평행 — (시작, 끝, 소제목 단위 여부). range 재계산용

    def _end(i, stop):
        j = i + 1
        while j < len(lines) and not stop(struct[j]):
            j += 1
        return j

    for i, ln in enumerate(lines):
        st = struct[i]
        if not st:
            continue
        if st[0] == "h":
            level = st[1]
            raw = HEAD_RE.match(ln).group(2).strip()
            text = NUM_RE.sub("", raw)
            for lv in list(stack):
                if lv >= level:
                    del stack[lv]
            # 틀 소제목 아래(출처·History 등)의 하위 소제목도 주장이 아니다
            parent_blocked = any(_blocks_bullets(t) for t in stack.values())
            stack[level] = text
            if level not in (2, 3) or parent_blocked or _is_generic(text) or len(text) < UNIT_MIN_LEN:
                continue
            j = _end(i, lambda s: s is not None and s[0] == "h" and s[1] <= level)
            # 본문 첫 줄이 하위 굵은 글머리면 건너뛴다 — 짧은 소제목에 하위 주장 문장이 붙으면
            # 같은 주장이 상위·하위 두 항목 제목으로 겹친다
            body = next((l for l in lines[i + 1:j]
                         if l.strip() and not HEAD_RE.match(l) and not _is_unit_bullet(l)), "")
            units.append(_mk_unit(raw, text, body, lines[i:j], seen))
            spans.append((i, j, True))
            continue
        # 글머리
        m = BULLET_RE.match(ln)
        if not m or any(_blocks_bullets(t) for t in stack.values()):
            continue
        x = m.group(1).replace("`", "")
        if len(x) < UNIT_MIN_LEN:
            continue
        j = _end(i, lambda s: s is not None and (s[0] == "h" or s[0] == "b"))
        rest = m.group(2)
        if not rest.strip(" :："):
            rest = next((l for l in lines[i + 1:j] if l.strip()), "")
        units.append(_mk_unit(x, NUM_RE.sub("", m.group(1)), rest, lines[i:j], seen))
        spans.append((i, j, False))
    _own_ranges(units, spans, lines)
    return units


def _is_unit_bullet(ln):
    """단위가 될 굵은 글머리 줄인가(길이 문턱 포함). 차단 절 여부는 호출자가 이미 걸렀다."""
    m = BULLET_RE.match(ln)
    return bool(m and len(m.group(1).replace("`", "")) >= UNIT_MIN_LEN)


def _own_ranges(units, spans, lines):
    """하위 단위를 품은 소제목 단위의 range 를 '하위가 덮지 않는 줄'로 좁힌다(제자리 수정).

    range 는 인용 노트 → 엔티티·날짜·volatile 상속의 근거다. 전체 범위를 쓰면 상위가 하위 인용을 전부
    물려받아 엔티티 매칭으로 하위 주장을 이긴다. 하위 앞 문단·하위 사이·뒤 평글머리 같은 자기 줄의 인용은
    그대로 상위 몫이라 증발하지 않는다. 소제목 줄 자체는 남겨 range 가 비지 않게 한다.
    """
    for k, (i, j, is_head) in enumerate(spans):
        if not is_head:
            continue
        kids = [(a, b) for (a, b, _) in spans if i < a < j]
        if not kids:
            continue
        drop = set()
        for a, b in kids:
            drop.update(range(a, min(b, j)))
        units[k]["range"] = "\n".join(lines[n] for n in range(i, j) if n not in drop)


def _mk_unit(anchor_src, text, body, rng, seen):
    """단위 1개 조립. anchor 충돌은 문서 순서상 뒤의 것에 -2, -3."""
    a = anchor_of(anchor_src)
    seen[a] = seen.get(a, 0) + 1
    if seen[a] > 1:
        a = f"{a}-{seen[a]}"
    t = _plain(text)
    if len(t) < UNIT_T_SHORT:
        fs = _first_sentence(body)
        if fs:
            t = f"{t} — {fs}"
    return {"anchor": a, "t": t[:UNIT_T_MAX], "range": "\n".join(rng)}


# 페이지 주장 아래 들여쓴 줄. 규약: `  - 증상: \`문구\`, \`문구\``. 문구에 역따옴표가 있으면 겹역따옴표로 감싼다
SYMPTOM_LINE = re.compile(r"^\s+(?:- )?증상:\s*(.+)$", re.M)
WHEN_LINE = re.compile(r"^\s+(?:- )?언제:\s*(.+)$", re.M)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")


def symptom_phrases(rng):
    """주장 범위의 `증상:` 줄 → 문구 목록. 역따옴표로 감싼 것만 문구다 — 줄에 덧붙인 설명은 오류 글이 아니다."""
    out = []
    for line in SYMPTOM_LINE.findall(rng):
        for m in CODE_SPAN.finditer(line):
            s = m[2]
            # 겹역따옴표 안쪽의 빈칸 하나는 마크다운 표기일 뿐이다
            if len(m[1]) > 1 and s.startswith(" ") and s.endswith(" "):
                s = s[1:-1]
            out.append(s)
    return out


def unquote(s):
    """frontmatter 한 줄 값의 바깥 따옴표를 뗀다."""
    s = (s or "").strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'" else s


def build_symptoms(found):
    """[(문구, 항목 이름, 제목, 페이지 주장인가)] → (symptoms.json 내용, 너무 짧아 버린 문구들).

    같은 문구가 둘에 있으면 페이지 주장이 이긴다 — 노트는 겪은 그때의 글이고 주장은 그 뒤로 고쳐진 글이다.
    """
    items, short = {}, []
    for s, p, t, _ in sorted(found, key=lambda x: not x[3]):     # 안정 정렬이라 같은 쪽끼리는 모은 순서
        if len(s.strip()) < SYMPTOM_MIN:
            short.append(s)
        else:
            items.setdefault(s, {"s": s, "p": p, "t": t})
    return {"v": 1, "items": [items[s] for s in sorted(items)]}, short


def collect_wiki_pages(note_info, symptoms):
    """정제된 wiki 페이지를 색인. ingest 가 진행될수록 recall 이 여기로 옮겨간다.

    이게 없으면 ingest 가 노트를 status: ingested 로 바꾸면서 색인에서 빼기만 해
    소환 가능한 지식이 0으로 수렴한다. entity 페이지는 파일명 자체가 트리거다.
    note_info: 인용 노트 stem → {t, w, p, d, e, vol, o, hv}. 주장 단위의 낱말·프로젝트·날짜·엔티티·volatile 근거.
    symptoms: build_symptoms 의 재료 목록. 주장의 `증상:` 줄을 여기에 덧붙인다.
    반환: (항목 목록, 주장 단위 수, hub 페이지 수, 주장 단위가 인용한 노트 stem 집합)
    항목의 `_lex` 는 역색인 재료 (강한 글, 약한 글)이고 main 이 정렬 뒤 떼어 낸다. 없으면 제목만 쓴다.
    """
    out, n_units, n_hub, unit_cited = [], 0, 0, set()
    for sub, default_kind in (("entities", "platform"), ("concepts", "verification"), ("topics", "verification")):
        for path in sorted(glob.glob(os.path.join(WIKI, "wiki", sub, "*.md"))):
            fm = parse(path)
            if not fm or not fm.get("_title"):
                continue
            stem = os.path.basename(path)[:-3]
            # 폴더 기본값이 아니라 페이지가 선언한 kind 를 우선 — 안 그러면 concepts/ 로 응집된
            # craft-visual 지식이 verification 으로 색인돼 원래 의도 소환이 죽는다
            kind = fm.get("kind", "") if fm.get("kind", "") in INDEXED_KINDS else default_kind
            # 엔티티 트리거: entity 페이지는 파일명만 트리거한다. 선언 entities 를 합치면 github.md
            # (`[github, vercel, git, claude-code, bigquery]`)가 claude-code 매칭에 끌려와 허브가 독식한다.
            # concepts/topics 만 선언 entities 합집합 — 싱글턴 엔티티를 concept 로 응집하면 파일명 트리거가
            # 없어 엔티티축 소환이 통째로 사라진다
            # `entity:` 를 단 페이지는 큰 제품 페이지를 나눈 것이라 파일명이 아니라 그 제품이 주제다
            owner = unquote(fm.get("entity", "")) if sub == "entities" else ""
            subject = owner or stem
            if sub == "entities":
                ent = [c for c in [canon(subject)] if c]
            else:
                ent = []
                raw_ents = re.sub(r"[\[\]]", "", fm.get("entities", "")).split(",")
                for e in (canon(x.strip()) for x in raw_ents if x.strip()):
                    if e and e not in ent:
                        ent.append(e)
            blurb = fm.get("_blurb", "")
            title = f"{fm['_title']} — {blurb[:110]}" if blurb else fm["_title"]
            page = {
                "t": title,
                "f": os.path.relpath(path, WIKI),
                "k": kind,
                "p": "wiki",
                "v": "high",          # 정제본은 원노트보다 우선 — 더 넓고 교차참조돼 있다
                "d": fm.get("updated", fm.get("created", "")),
                "e": ent,
                "w": 1,               # wiki 페이지 표식. 훅이 랭킹 가산에 쓴다
            }
            # entity 페이지는 파일명이 곧 주제라 stem 만 본다. concept·topic 은 여러 층을
            # 가로지르는 집계 페이지라 volatile 엔티티가 하나 섞였다고 페이지 전체가
            # 모델 의존인 건 아니다 — silent-failure(엔티티 14종 중 2종만 volatile)나
            # git.md(부수 엔티티로 claude-code 선언) 가 그 오탐 사례다.
            if sub == "entities" and is_volatile([subject]):
                page["vol"] = 1
            if owner:
                page["pe"] = owner
            out.append(page)

            units = extract_units(_body_lines(path))
            if units:
                page["hub"] = 1       # 단위가 대신 소환되므로 페이지 통째 주입은 훅이 감점한다
                n_hub += 1
            n_units += len(units)
            for u in units:
                cited = []
                for s in CITE_RE.findall(u["range"]):
                    s = s[:-3] if s.endswith(".md") else s
                    if s in note_info and s not in cited:
                        cited.append(s)
                unit_cited.update(cited)
                infos = [note_info[s] for s in cited]
                ue = list(ent)
                for inf in infos:
                    for e in inf["e"]:
                        if e not in ue:
                            ue.append(e)
                dates = [inf["d"] for inf in infos if inf["d"]]
                item = {
                    "t": u["t"],
                    "f": page["f"],
                    "a": u["anchor"],
                    "c": 1,           # 주장 단위 표식
                    "k": kind,
                    "p": "wiki",
                    "v": "high",
                    # 단위의 신선도는 페이지 updated 가 아니라 근거 노트의 관측일이다 — 페이지는 다른 절
                    # 수정만으로도 updated 가 갱신돼 오래된 주장이 최신처럼 보인다
                    "d": max(dates) if dates else page["d"],
                    "e": ue,
                    "w": 1,
                    "_lex": (" ".join([u["t"]] + WHEN_LINE.findall(u["range"])
                                      + [x for inf in infos for x in (inf["t"], inf["w"]) if x]),
                             _weak_text(u["range"])),
                }
                if owner:
                    item["pe"] = owner
                if fm.get("status") != "superseded":
                    symptoms += [(s, nid(item), item["t"], True) for s in symptom_phrases(u["range"])]
                pj = list(dict.fromkeys(inf["p"] for inf in infos if inf["p"] not in ("", "unknown")))
                if pj:
                    item["pj"] = pj
                vols = [inf for inf in infos if inf["vol"]]
                if vols:
                    item["vol"] = 1
                    latest = max(vols, key=lambda inf: inf["d"])
                    if latest.get("o"):
                        item["o"] = latest["o"]
                    if latest.get("hv"):
                        item["hv"] = latest["hv"]
                elif not infos and page.get("vol"):
                    item["vol"] = 1
                out.append(item)
    return out, n_units, n_hub, unit_cited


# supersedes·인용 스캔 대상. conflicts 도 포함해야 Conflict 페이지가 건 엣지가 유효하다
PAGE_DIRS = ("entities", "concepts", "topics", "sources", "conflicts")


def _page_paths():
    """wiki 정제 페이지 전체 경로."""
    out = []
    for sub in PAGE_DIRS:
        out += sorted(glob.glob(os.path.join(WIKI, "wiki", sub, "*.md")))
    return out


def _multi(v):
    """`a, b` / `[a, b]` 둘 다 받는 다중값 파싱. frontmatter 표기가 흔들려도 엣지가 끊기면 안 된다."""
    return [x.strip() for x in re.sub(r"[\[\]]", "", v or "").split(",") if x.strip()]


def collect_supersedes():
    """노트·페이지가 `supersedes:` 로 지목한 dedup_key 집합.

    뒤집은 쪽만 선언하면 옛 노트는 손대지 않고 색인에서 빠진다 — 파일은 감사 추적으로 남기고
    recall 만 오염을 피하는 구조. 자기 자신 지목은 무시한다(전체 침묵 방지).
    """
    targets = set()
    for path in sorted(glob.glob(os.path.join(INBOX, "*.md"))) + _page_paths():
        fm = parse(path)
        if not fm:
            continue
        own = fm.get("dedup_key", "")
        for k in _multi(fm.get("supersedes", "")):
            if k and k != own:
                targets.add(k)
    return targets


def collect_cited_text():
    """wiki 페이지 본문 전체. 노트 파일명이 여기 있으면 '인용됨'으로 본다.

    wiki-lint.py 의 고아 승격 판정과 같은 규칙 — 두 곳이 어긋나면 lint 가 경고한 노트를
    색인은 계속 빼는 식으로 조용히 갈린다.
    """
    return "\n".join(open(p, encoding="utf-8").read() for p in _page_paths())


def collect_conflict_pages():
    """`wiki/conflicts/` 중 status: open 만 색인. resolved 는 이미 승자 페이지로 흡수됐다.

    conflict 파일명은 엔티티명이 아니므로 파일명 트리거를 쓰지 않고 선언된 entities 만 쓴다.
    """
    out, closed = [], 0
    for path in sorted(glob.glob(os.path.join(WIKI, "wiki", "conflicts", "*.md"))):
        fm = parse(path)
        if not fm or not fm.get("_title"):
            continue
        if fm.get("status") != "open":
            closed += 1
            continue
        kind = fm.get("kind", "")
        if kind not in INDEXED_KINDS:
            kind = "platform"
        ent = [e for e in (canon(x) for x in _multi(fm.get("entities", ""))) if e]
        blurb = fm.get("_blurb", "")
        title = f"{fm['_title']} — {blurb[:110]}" if blurb else fm["_title"]
        out.append({
            "t": title,
            "f": os.path.relpath(path, WIKI),
            "k": kind,
            "p": "wiki",
            "v": "high",          # 미해결 모순은 알고 시작해야 하므로 우선순위를 낮추지 않는다
            "d": fm.get("updated", fm.get("created", "")),
            "e": ent,
            "w": 1,
            "conflict": True,     # 훅이 [모순 미해결] 꼬리표를 붙이는 근거
        })
    return out, closed


# `.recall.log` 파싱용. 형식은 훅이 소유하므로 느슨하게 — 필드가 늘어도(budget=·dedup=) 안 깨지게
# 줄 전체에서 `.md` 토큰만 긁는다. ent=·proj= 값에는 `.md` 가 없어 오탐이 안 난다.
# 훅이 주장 단위를 `x.md#anchor` 로 남기면 anchor 까지 받는다(단위별 주입 집계).
SID_RE = re.compile(r"\bsid=(\S+)")
MD_RE = re.compile(r"[^\s,|#]+\.md(?:#[0-9a-z가-힣-]+)?")
LOG_HEAD_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})[^\]]*\]\s+(\S+)")
INJ_TYPES = ("주입", "툴주입", "실패주입", "문구주입")   # 실패주입: PostToolUseFailure 훅, 문구주입: 출력의 오류 문구
READ_TYPES = ("읽힘",)
EXCLUDED_SID_PREFIX = ("eval", "test", "syn", "cmp", "final", "probe", "harn")   # 측정·테스트 실행분
# 이보다 오래된 기록은 읽힘률에 세지 않는다
READ_MEASURE_SINCE = "2026-10-15"


def collect_recall_stats():
    """`.recall.log` → (주입 세션 집합, 읽힘 세션 집합). 키는 basename 또는 basename#anchor.

    읽힘률은 "주입된 게 실제로 쓰였나" 의 유일한 결정적 신호다(모델 자기보고는 못 믿는다).
    집계 단위는 (세션, 파일) 쌍 — 한 세션에서 같은 파일이 여러 번 주입·읽혀도 1회. 이벤트 수로 세면
    오래 도는 세션 하나가 비율을 지배한다. 훅 로그의 sid 는 앞 8자라 그대로 세션 키로 쓴다.
    `sid=eval…` 줄은 측정 실행분이라 뺀다 — 안 빼면 eval 을 돌릴수록 색인 가중치가
    측정 트래픽 쪽으로 끌려간다.
    로그가 없거나 형식이 갈려도 빌드는 성공해야 한다 — 색인은 로그의 부산물이 아니다.
    """
    inj, read = {}, {}
    try:
        lines = open(RECALL_LOG, encoding="utf-8").read().splitlines()
    except Exception:
        return inj, read
    for line in lines:
        h = LOG_HEAD_RE.match(line)
        if not h or h.group(1) < READ_MEASURE_SINCE:
            continue
        typ = h.group(2)
        if typ in INJ_TYPES:
            bucket = inj
        elif typ in READ_TYPES:
            bucket = read
        else:
            continue            # shadow·툴침묵 등은 읽힘률 축이 아니다
        m = SID_RE.search(line)
        if m and m.group(1).startswith(EXCLUDED_SID_PREFIX):
            continue
        # sid 없는 줄은 줄 자체를 세션으로 본다 — 합쳐버리면 서로 다른 발화가 1회로 뭉개진다
        sid = m.group(1) if m else line[:21]
        for tok in MD_RE.findall(line):
            name, _, anc = tok.partition("#")
            key = os.path.basename(name) + (f"#{anc}" if anc else "")
            bucket.setdefault(key, set()).add(sid)
    return inj, read


def attach_read_rates(notes, inj, read):
    """항목에 `r: [주입 세션 수, 읽힘 세션 수]` 을 단다. 기록이 없는 항목은 필드를 안 달아 색인을 안 불린다.

    주장 단위는 주입 키가 `파일#anchor` 다. 읽힘은 파일 단위로만 관측되므로(Read/cat 은 anchor 가 없다)
    단위의 읽힘은 "그 단위가 주입된 세션 중 파일이 읽힌 세션" 으로 센다 — 안 그러면 허브 페이지
    하나를 읽은 기록이 그 페이지의 모든 단위에 복사된다.
    """
    hit_inj = hit_read = 0
    for n in notes:
        name = os.path.basename(n["f"])
        rs = read.get(name, set())
        if n.get("a"):
            isess = inj.get(f"{name}#{n['a']}", set())
            i, r = len(isess), len(isess & rs)
        else:
            # 로그는 basename 만 남기므로 동명 파일은 구분이 안 된다 — 양쪽에 같은 값을 단다
            i, r = len(inj.get(name, set())), len(rs)
        if not i and not r:
            continue
        n["r"] = [i, r]
        if i:
            hit_inj += 1
        if r:
            hit_read += 1
    return hit_inj, hit_read


def nid(note):
    """항목 이름 — `경로#anchor`, 주장 단위가 아니면 경로. 프롬프트 훅의 nid 와 같은 규칙이다."""
    return note["f"] + ("#" + note["a"] if note.get("a") else "")


TMP_STALE_SEC = 3600     # 빌드는 몇 초면 끝난다. 이보다 묵은 임시 파일은 강제 종료된 빌드가 남긴 것이다


def write_outputs(files):
    """[(경로, 글)] 을 전부 임시 파일에 쓴 뒤 적힌 순서대로 바꿔치기한다.

    훅은 모든 세션에서 수시로 이 파일들을 읽는다. 제자리에 쓰면 반쯤 쓰인 JSON 을 만나고, 하나씩 쓰고 바꾸면
    디스크가 찼을 때 한쪽만 새것이 된다. 실패하면 임시 파일을 지우고 예외를 그대로 올린다(호출자가 종료 코드를 본다).
    """
    tmps = []
    try:
        for path, text in files:
            for old in glob.glob(glob.escape(path) + ".tmp*"):
                try:
                    # 최근 것은 동시에 도는 다른 빌드의 것일 수 있어 건드리지 않는다
                    if time.time() - os.path.getmtime(old) > TMP_STALE_SEC:
                        os.unlink(old)
                except OSError:
                    pass        # 그사이 주인이 바꿔치기했다
            tmps.append(f"{path}.tmp{os.getpid()}")
            with open(tmps[-1], "w", encoding="utf-8") as f:
                f.write(text)
        for (path, _), tmp in zip(files, tmps):
            os.replace(tmp, path)
    finally:
        for tmp in tmps:
            if os.path.exists(tmp):
                os.unlink(tmp)


def nfc(name):
    """프로젝트 이름을 합친 표기로. 맥 경로에서 온 이름은 한글 자모가 풀려 있어 같은 프로젝트가 둘로 갈린다.

    훅 네 개(프롬프트·도구·실패·캡처)의 norm_project 와 짝이다. 여기만 고치면 자모가 풀린 경로의 세션은 일치가 0 이 된다.
    """
    return unicodedata.normalize("NFC", name)


BUILD_LOCK_WAIT = 30     # 이만큼 기다려도 안 풀리면 잠금 없이 간다 — 무인 경로를 세우는 것보다 짝이 잠깐 어긋나는 편이 낫다


@contextlib.contextmanager
def build_lock(folder):
    """산출 폴더에 잠금을 걸고 빌드 하나씩만 돌린다. 폴더 자체에 걸어 새 파일이 안 생기고, 프로세스가 죽으면 풀린다.

    겹치면 색인과 역색인이 서로 다른 빌드의 것으로 남는다. 자료를 읽기 **전에** 걸어야 한다 — 쓸 때만 걸면
    늦게 끝난 빌드가 먼저 읽은 옛 자료로 새 색인을 덮는다.
    """
    os.makedirs(folder, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY)
    try:
        end = time.time() + BUILD_LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= end:
                    print("   다른 빌드가 끝나지 않아 잠금 없이 진행한다")
                    break
                time.sleep(0.1)
            except OSError:
                break               # 잠금을 지원하지 않는 디스크 — 기다려도 소용없다
        yield
    finally:
        os.close(fd)


def main():
    ap = argparse.ArgumentParser(description="inbox/wiki → triggers.json 색인 빌드")
    # 기본 색인은 훅이 실시간으로 읽는 파일이다 — 기준선 측정·시험 빌드는 다른 경로로 뽑는다
    ap.add_argument("--out", default=OUT, help=f"산출 경로 (기본: {OUT}). 역색인도 같은 폴더에 쓴다")
    out_path = ap.parse_args().out
    with build_lock(os.path.dirname(os.path.abspath(out_path))):
        build(out_path)


def build(out_path):
    notes = []
    absorbed = []    # (stem, 항목) — 페이지가 인용한 ingested 노트. 뺄지는 주장 단위를 다 뽑은 뒤에 정한다
    symptoms = []    # build_symptoms 의 재료
    note_info = {}   # 인용 노트 stem → 주장 단위가 물려받을 제목·프로젝트·날짜·엔티티·volatile 근거
    skipped = {"ingested": 0, "kind": 0, "bad": 0,
               "superseded": 0, "supersedes": 0, "conflict_closed": 0}
    superseded_keys = collect_supersedes()
    cited = collect_cited_text()
    for path in sorted(glob.glob(os.path.join(INBOX, "*.md"))):
        if os.path.basename(path) == "README.md":
            continue
        fm = parse(path)
        if not fm or not fm.get("_title"):
            skipped["bad"] += 1
            continue
        stem = os.path.basename(path)[:-3]
        if fm.get("status") == "superseded":
            skipped["superseded"] += 1
            continue
        # dedup_key 없는 옛 노트는 파일명에서 날짜를 떼 대신 쓴다 — 규약상 둘은 같은 값이다
        dkey = fm.get("dedup_key") or re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem)
        if dkey in superseded_keys:
            skipped["supersedes"] += 1
            continue
        raw_ents = re.sub(r"[\[\]]", "", fm.get("entities", "")).split(",")
        ents = [c for c in (canon(e.strip()) for e in raw_ents if e.strip()) if c]
        # 페이지에 흡수돼 색인에서 빠지는 노트도 여기엔 남긴다 — 주장 단위가 이 노트의 관측일·엔티티를
        # 물려받아야 "언제 누가 겪었나"가 소환 1줄에 살아남는다. 뒤집힌 노트는 근거로 쓰지 않는다
        note_info[stem] = {
            "t": fm["_title"], "w": unquote(fm.get("when")), "p": nfc(fm.get("project", "")),
            "d": fm.get("captured", ""), "e": ents, "vol": is_volatile(ents),
            "o": fm.get("observed_with", ""), "hv": fm.get("harness_version", ""),
        }
        # 아무도 안 녹인 ingested 노트까지 빼면 지식이 어디에도 안 남는다.
        # 페이지가 인용한 노트는 여기서 결정하지 않고 absorbed 로 미룬다 — 주장 단위가 인용했는지는 아직 모른다
        is_absorbed = fm.get("status") == "ingested" and stem in cited
        kind = fm.get("kind", "")
        ntype = note_schema.note_type(fm)
        pullonly = ntype not in note_schema.AUTO_TYPES      # fact·decision — 당겨 쓰기로만 나온다
        if not pullonly:
            symptoms += [(s, os.path.relpath(path, WIKI), fm["_title"], False)
                         for s in note_schema.parse_list(fm.get("symptoms"))]
        auto = note_schema.auto_eligible(fm)
        # 항상 적용할 규칙(`scope: always`)은 harness 와 같은 취급이다 — 주입하지 않고 맞은 횟수만 세어 승격 근거로 쓴다
        shadow = not auto and not pullonly and (
            fm.get("scope", "") == "always" or kind in SHADOW_KINDS)
        if auto and kind not in INDEXED_KINDS:
            kind = note_schema.TYPE_TO_KIND[ntype]      # 옛 kind(harness 등)를 그대로 두면 훅이 주입에서 뺀다
        elif shadow:
            kind = SHADOW_KINDS[0]
        if is_absorbed and not auto:
            skipped["ingested"] += 1
            continue
        if not auto and not shadow:
            skipped["kind"] += 1
            continue
        n = {
            "t": fm["_title"],
            "f": os.path.relpath(path, WIKI),
            "k": kind,
            "p": nfc(fm.get("project", "unknown")),
            "v": fm.get("value", "medium"),
            "d": fm.get("captured", ""),
            "e": ents,
            "_lex": (" ".join(x for x in (fm["_title"], note_info[stem]["w"]) if x), _weak_text(fm["_body"])),
        }
        # 주입은 안 하고 매칭만 센다. 이 표식이 없으면 harness 노트가 상시 주입돼 오염 비용이 최대가 된다
        if shadow:
            n["shadow"] = True
        # 만료축이 모델인 노트만 표식. observed_with 는 없을 수 있고(소급 미적용),
        # 그때는 captured 날짜만으로도 "언제 관측된 것인가"는 전달된다
        # 캡처 훅은 observed_with·harness_version 을 **모든 노트**에 쓴다(출처 기록).
        # 색인에는 volatile 항목에만 옮긴다 — 플랫폼 지식에까지 관측 꼬리표가 붙으면 배경소음이 된다
        if is_volatile(ents):
            n["vol"] = 1
            if fm.get("observed_with"):
                n["o"] = fm["observed_with"]
            # 하네스 버전 축 — 모델이 아니라 Claude Code 버전에서 동작이 갈리는 지식의 관측 시점
            if fm.get("harness_version"):
                n["hv"] = fm["harness_version"]
        # 모순이 걸렸지만 아직 승자가 안 갈린 노트. 색인에선 안 빼고 훅이 꼬리표만 단다 —
        # 빼버리면 "다툼이 있다"는 사실 자체가 소환되지 않아 같은 오판을 반복한다
        if fm.get("status") == "contested":
            n["conflict"] = True
        if is_absorbed:
            absorbed.append((stem, n))
        else:
            notes.append(n)

    wiki_pages, n_units, n_hub, unit_cited = collect_wiki_pages(note_info, symptoms)
    # 주장 단위가 인용한 노트는 그 주장으로 소환되니 뺀다. 단위 밖에서만 인용된 노트는 원본으로 되살린다
    returned = [n for stem, n in absorbed if stem not in unit_cited]
    skipped["ingested"] += len(absorbed) - len(returned)
    notes += returned
    conflicts, skipped["conflict_closed"] = collect_conflict_pages()
    wiki_pages += conflicts
    notes += wiki_pages

    # 읽힘률은 랭킹과 무관하게 항목에만 붙인다 — 점수 반영은 훅이 한다(야간 집계면 충분)
    recall_inj, recall_read = collect_recall_stats()
    hit_inj, hit_read = attach_read_rates(notes, recall_inj, recall_read)
    shadow_n = sum(1 for n in notes if n.get("shadow"))

    # 랭킹: high 먼저, 그다음 최신순. 훅은 앞에서부터 K개만 집는다
    notes.sort(key=lambda n: (n["v"] != "high", n["d"]), reverse=False)
    notes.sort(key=lambda n: (0 if n["v"] == "high" else 1, -_datekey(n["d"])))

    # 역색인 번호는 notes 배열의 번호다 — 정렬 앞에서 만들면 훅이 엉뚱한 항목을 집는다
    texts = [n.pop("_lex", (n["t"], "")) for n in notes]
    lex = recall_text.build_lexicon(texts)
    lex["key"] = recall_text.index_key(notes)

    by_entity, by_kind, by_project = {}, {}, {}
    for i, n in enumerate(notes):
        for e in n["e"]:
            by_entity.setdefault(e, []).append(i)
        by_kind.setdefault(n["k"], []).append(i)
        by_project.setdefault(n["p"], []).append(i)

    # 엔티티 → 매칭 패턴들(정본 + 한국어 동의어). 훅이 이걸로 정규식을 만든다
    patterns = {e: PATTERN_OVERRIDE.get(e, [e]) + KO_SYNONYM.get(e, []) for e in by_entity}

    out = {
        "generated": datetime.date.today().isoformat(),
        "count": len(notes),
        "notes": notes,
        "by_entity": by_entity,
        "by_kind": by_kind,
        "by_project": by_project,
        "patterns": patterns,
        "intent": INTENT,
    }
    dumps = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    lex_path = os.path.join(os.path.dirname(os.path.abspath(out_path)), recall_text.LEX_NAME)
    sym, sym_short = build_symptoms(symptoms)
    sym_path = os.path.join(os.path.dirname(os.path.abspath(out_path)), SYMPTOMS_NAME)
    # 역색인 먼저. 둘 사이 짧은 틈에는 key 가 어긋나 훅이 제목 대체 경로로 간다. 증상 색인은 번호를 안 써 순서와 무관하다
    write_outputs([(sym_path, dumps(sym)), (lex_path, dumps(lex)), (out_path, dumps(out))])

    size = os.path.getsize(out_path)
    print(f"✅ {out_path}")
    print(f"   색인 {len(notes)}건 (inbox {len(notes)-len(wiki_pages)} + wiki페이지 {len(wiki_pages)}"
          f", 그중 open conflict {len(conflicts)})"
          f" | 제외: ingested·주장에 흡수됨 {skipped['ingested']}, "
          f"kind대상외 {skipped['kind']}, 파싱실패 {skipped['bad']}")
    print(f"   뒤집힘 제외: superseded {skipped['superseded']}, "
          f"supersedes지목 {skipped['supersedes']}, conflict closed {skipped['conflict_closed']}")
    print(f"   엔티티 {len(by_entity)}종 | 프로젝트 {len(by_project)}개 | {size/1024:.1f}KB")
    print(f"   kind: " + " / ".join(f"{k} {len(v)}" for k, v in sorted(by_kind.items())))
    noent = sum(1 for n in notes if not n["e"])
    print(f"   엔티티 없는 항목 {noent}건 → 낱말 겹침으로만 소환")
    print(f"   읽힘률 집계(since {READ_MEASURE_SINCE}, 세션 단위): 주입 기록 있는 항목 {hit_inj}, "
          f"읽힘 있는 항목 {hit_read}, shadow {shadow_n}")
    print(f"   주장 단위 {n_units}건 | hub 페이지 {n_hub}개 | 단위 밖 인용 복귀 {len(returned)}건")
    print(f"   역색인 {recall_text.LEX_NAME} 낱말 {len(lex['post'])}종 | {os.path.getsize(lex_path)/1024:.1f}KB")
    print(f"   증상 문구 {SYMPTOMS_NAME} {len(sym['items'])}개")
    if sym_short:
        print(f"⚠️ {SYMPTOM_MIN}자보다 짧아 버린 증상 문구 {len(sym_short)}개: " + ", ".join(repr(s) for s in sym_short[:5]))
    # 허브 쏠림 확인용 — 한 엔티티에 항목이 몰리면 그 엔티티 언급마다 후보가 폭증한다
    top = sorted(by_entity.items(), key=lambda kv: -len(kv[1]))[:5]
    print(f"   엔티티별 항목 수 상위5: " + ", ".join(f"{e} {len(v)}" for e, v in top))


def _datekey(d):
    try:
        return int(d.replace("-", ""))
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
