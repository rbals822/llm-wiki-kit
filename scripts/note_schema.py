#!/usr/bin/env python3
"""
Role: 노트 분류의 정본. 새 `type` 과 옛 `kind` 를 함께 읽는 규칙을 빌더·정본화·캡처 훅·검색 도구가 나눠 쓴다
Key Features: note_type(새 값 우선, 없으면 kind 에서 옮김), auto_eligible(자동으로 띄워도 되는 노트인가), parse_list,
  이름표 통일(ENTITY_CANON·canon_entity), 새 칸을 쓰는 쪽의 규칙(new_fields·symptom_list·yaml_text), 분야→domain
Dependencies: 표준 라이브러리만
Notes:
  - 훅은 이 파일을 못 읽어도 멈추면 안 된다. 불러오기는 try 로 감싸고 실패하면 옛 규칙으로 돈다
  - 옛 노트를 한꺼번에 바꾸지 않는다. `type` 이 없으면 `kind` 로 정한다
  - ENTITY_CANON 은 **저장할 때** 고치는 표다. 빌더의 ENTITY_ALIAS(색인할 때 접는 표)와 결과가 어긋나면 같은 제품이
    둘로 갈린다. 두 표를 이어 적용해도 값이 같은지 tests/recall/test_capture.py 가 확인한다
"""
import json
import re

TYPES = ("pitfall", "method", "principle", "fact", "decision")
AUTO_TYPES = ("pitfall", "method", "principle")      # fact·decision 은 당겨 쓰기로만 나온다
KIND_TO_TYPE = {"platform": "pitfall", "verification": "method", "craft-visual": "principle",
                "harness": "principle", "decision": "decision", "domain-fact": "fact"}
# 옛 `kind` 만 읽는 코드가 남아 있는 동안 새 노트에도 kind 를 함께 적는다
TYPE_TO_KIND = {"pitfall": "platform", "method": "verification", "principle": "verification",
                "fact": "domain-fact", "decision": "decision"}


def note_type(fm):
    """frontmatter(dict) → type. 새 값이 유효하면 그것, 아니면 kind 에서 옮긴다."""
    t = str(fm.get("type") or "").strip()
    return t if t in TYPES else KIND_TO_TYPE.get(str(fm.get("kind") or "").strip(), "pitfall")


def auto_eligible(fm):
    """자동으로 띄워도 되나. `type` 을 새로 단 노트는 type 이, 안 단 옛 노트는 kind 가 정한다(harness 는 지금처럼 세기만).

    옛 harness 노트는 `type` 을 달아도 세기만 한다. 자동으로 띄워 보니 도움은 없고 헛알림만 늘었다. 검색과 오류 문구로는 그대로 찾힌다. 새 노트는 kind 가 type 에서 채워져 여기 걸리지 않는다.
    """
    if str(fm.get("scope") or "").strip() == "always" or str(fm.get("kind") or "").strip() == "harness":
        return False
    if str(fm.get("type") or "").strip() in TYPES:
        return note_type(fm) in AUTO_TYPES
    return str(fm.get("kind") or "").strip() in ("platform", "verification", "craft-visual")


def parse_list(raw):
    """`["a, b", 'c']` 또는 `[a, b]` 꼴 한 줄 목록 → 문자열 목록. 따옴표 안의 쉼표와 \\" 를 지킨다."""
    s = (raw or "").strip()
    if not (s.startswith("[") and s.endswith("]")):
        return []
    out = []
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\']|\'\')*)\'|([^,\s][^,]*)', s[1:-1]):
        if m[1] is not None:
            v = re.sub(r'\\(["\\])', r"\1", m[1])
        elif m[2] is not None:
            v = m[2].replace("''", "'")
        else:
            v = m[3].strip()
        if v:
            out.append(v)
    return out


# ---------- 이름표 ----------

# 같은 대상을 다르게 적은 것만 넣는다. 오른쪽은 되도록 페이지가 있는 이름이다.
# 비슷하지만 다른 것은 넣지 않는다: gh(CLI)↔github(서비스), gcloud(CLI)↔gcp, google-ads-api↔google-ads,
# naver-place(이용자 화면)↔naver-smartplace(업주 화면), better-sqlite3↔sqlite, claude-ai(앱)↔claude(모델), meta↔meta-ads.
ENTITY_CANON = {
    "next.js": "nextjs", "next-js": "nextjs", "nodejs": "node", "node.js": "node",
    "codex": "codex-cli", "google-chrome": "chrome", "google-apps-script": "apps-script",
    "gh-cli": "gh", "github-cli": "gh", "chrome-extension": "chrome-extensions", "mv3": "manifest-v3",
    "curl-cffi": "curl_cffi", "schema.org": "schema-org", "naver-searchad": "naver-search-ads", "google-cloud": "gcp",
    "google-cloud-pubsub": "cloud-pubsub", "skan": "skadnetwork", "numbers": "apple-numbers",
    "gcp-secret-manager": "secret-manager",
}


def canon_entity(e):
    """엔티티 이름 하나 → 정본 이름. 표에 없으면 그대로."""
    return ENTITY_CANON.get(e, e)


def canon_entities(names):
    """이름 목록을 정본으로 고치고, 고친 뒤 같아진 것을 하나로 접는다(순서 유지)."""
    return list(dict.fromkeys(canon_entity(e) for e in names))


# ---------- 새 칸 쓰기 ----------

SYMPTOM_MIN = 8          # 이보다 짧은 문구는 아무 출력에나 걸린다
SYMPTOM_MAX = 200
SYMPTOM_LIMIT = 5
WHEN_MAX = 160
EMPTY_WORDS = {"", "[]", "-", "없음", "none", "null", "n/a", "모름"}
# 블록에 domain 이 없을 때 분야에서 정한다. 분야별로 가장 흔한 값이다. 여기 없는 분야는 service-dev
AREA_DOMAIN = {"광고·매체": "marketing", "CRM·메시지": "marketing", "분석·계측": "marketing", "사업·업종 지식": "marketing",
               "디자인·이미지": "both", "협업·문서": "both"}


def yaml_text(s):
    """한 줄 글을 YAML 이 그대로 읽는 값으로. 콜론 등이 있어 깨질 때만 큰따옴표로 감싼다(Obsidian 이 속성을 읽는다)."""
    s = re.sub(r"\s+", " ", s).strip()
    if re.match(r"[\[\]{}\"'&*!|>%@`#,?-]", s) or ": " in s or " #" in s or s.endswith(":"):
        return json.dumps(s, ensure_ascii=False)
    return s


def symptom_list(raw):
    """블록·판정기의 symptoms(글 한 줄 또는 목록) → (쓸 문구, 버린 문구). 문구는 고치지 않는다 — 글자 그대로 맞춰야 한다."""
    if isinstance(raw, str):
        got = parse_list(raw)
        if not got and raw.strip().lower() not in EMPTY_WORDS and not raw.strip().startswith("["):
            got = [raw.strip().strip("\"'")]          # 대괄호 없이 문구 하나만 적은 것
    elif isinstance(raw, list):
        got = [x for x in raw if isinstance(x, str)]
    else:
        got = []
    keep, drop = [], []
    for s in (x.strip() for x in got):
        if s.lower() in EMPTY_WORDS or s in keep:
            continue
        ok = SYMPTOM_MIN <= len(s) <= SYMPTOM_MAX and not re.search(r"[\x00-\x1f]", s) and len(keep) < SYMPTOM_LIMIT
        (keep if ok else drop).append(s)
    return keep, drop


def new_fields(note):
    """캡처된 노트(dict) → (frontmatter 줄 목록, 버린 증상). 유효한 칸만 쓰고 없는 값은 만들지 않는다."""
    out = []
    t = str(note.get("type") or "").strip()
    if t in TYPES:
        out.append(f"type: {t}")
    when = note.get("when")
    if isinstance(when, str) and when.strip().strip("\"'").lower() not in EMPTY_WORDS:
        out.append("when: " + yaml_text(when.strip().strip('"')[:WHEN_MAX]))
    keep, drop = symptom_list(note.get("symptoms"))
    if keep:
        # parse_list 가 되돌리는 것은 \\ 와 \" 뿐이라 json.dumps 를 쓰지 않는다
        out.append("symptoms: [" + ", ".join('"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"' for s in keep) + "]")
    if str(note.get("scope") or "").strip().lower() == "always":
        out.append("scope: always")
    return out, drop


def kind_for(note, kinds):
    """옛 `kind` 를 읽는 코드를 위한 값. kind 가 유효하면 그것, 아니면 type 에서 채우고, 둘 다 못 쓰면 platform.
    type 칸에 옛 kind 값을 적은 블록도 받는다 — 칸 이름만 바뀐 때라 헷갈리기 쉽다."""
    k, t = str(note.get("kind") or "").strip(), str(note.get("type") or "").strip()
    if k in kinds:
        return k
    return TYPE_TO_KIND.get(t) or (t if t in kinds else "platform")
