#!/usr/bin/env python3
"""wiki + inbox 건강검진. 기계로 판정 가능한 것만 본다 — 모순 해소 같은 판단은 사람 몫.

Role: ingest 파이프라인의 검증 층. 사람이 기억해서 돌리는 구조는 이미 실패했다(5주 미실행).
Key Features: 색인 stale, frontmatter 결손, orphan 링크, index 미등재, 고아 승격, 근사중복,
              inbound 0 페이지, 빈 H2 절, index 죽은 링크, supersedes 대상 존재 검사,
              주장 단위 밖 인용(advisory — hub/단위 0 페이지 구분), 노트 새 칸(type·symptoms·scope·similar),
              너무 큰 제품 페이지(25,000자·주장 40개)
Dependencies: 표준 라이브러리 + scripts/build-triggers.py(주장 단위 규칙, importlib 로드 — 실패 시 그 검사만 생략),
              scripts/note_schema.py(새 칸의 값·목록 읽기)
Notes:
  - exit 1 = blocking(색인 stale·frontmatter 결손·supersedes 대상 부재). exit 0 = 통과 or advisory 만.
  - `--strict` 는 blocking 이 있으면 exit 1 — 현재 기본 동작과 같다. 무인 경로(nightly.sh)가
    "여기서 멈춰야 한다"를 호출부에 명시하려고 받는다. 기본값이 나중에 물러져도 야간은 안 물러진다.
  - "승격했는데 아무도 인용 안 하는 노트"가 핵심 지표다. status 만 ingested 로 바뀌고
    실제 페이지엔 안 녹은 경우 소환 색인에서만 빠져 지식이 조용히 증발한다.
  - 새 칸은 전부 선택이라 값이 틀려도 advisory 다. blocking 으로 두면 증상 하나를 짧게 적은 노트가 모든 정본화를 막는다.
    `value` 는 필수가 아니다. 읽는 곳이 색인의 `v` 하나뿐이고 없으면 medium 으로 읽는다.
  - 링크 추출은 코드펜스·인라인 코드를 뺀 본문에서 한다. `[[페이지]]` 같은 **문법 설명**이
    죽은 링크로 잡히면 경고가 영구 노이즈가 돼 실제 오타를 덮는다.
"""
import os, re, glob, json, sys, collections, subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import INBOX, WIKI  # noqa: E402
import oscompat  # noqa: E402
TRIGGERS = os.path.join(WIKI, "wiki", "_generated", "triggers.json")
REQ = ("captured", "domain", "status", "origin", "dedup_key", "project", "entities")
PAGE_MAX_CHARS, PAGE_MAX_CLAIMS = 25_000, 40      # 이보다 큰 제품 페이지는 하위 페이지로 나눈다
# 주장 목록이 아닌 절. 빌더의 NO_BULLET_HEADINGS 와 같은 뜻이고, 빌더를 못 읽을 때도 크기는 세려고 따로 둔다
NOT_CLAIMS_RE = re.compile(r"^(?:연결|출처|History|관련|참고|근거|소스|참고 자료|Sources|References)(?:$|[ (·])")

import note_schema  # noqa: E402
KINDS = {"platform", "verification", "craft-visual", "harness", "decision", "domain-fact"}

block, advise = [], []

# 링크·절 검사 대상 페이지. build-triggers.py 의 PAGE_DIRS 와 같아야 한다 —
# 갈리면 lint 가 통과시킨 페이지를 색인은 안 보는 식으로 조용히 어긋난다
PAGE_DIRS = ("entities", "concepts", "topics", "sources", "conflicts")

LINK_RE = re.compile(r"\[\[([^\]|#]+)")


def mask_code(txt):
    """코드펜스·인라인 코드를 자리표시자로 치환. 안의 `[[..]]` 는 링크가 아니라 문법 예시다.

    지우지 않고 치환하는 이유: 본문이 코드블록뿐인 절이 '빈 절'로 오판되면 안 된다.
    """
    txt = re.sub(r"```.*?```", "\n<code>\n", txt, flags=re.S)
    return re.sub(r"`[^`\n]*`", "<code>", txt)


def links_in(txt):
    """본문의 wikilink 대상들. 표 안에서 `\\]]` 로 이스케이프된 꼬리를 떼고 정규화."""
    return {l.strip().rstrip("\\") for l in LINK_RE.findall(txt) if l.strip().rstrip("\\")}


def multi(v):
    """`a, b` / `[a, b]` 둘 다 받는 다중값 파싱 (build-triggers.py 와 동일 규칙)."""
    return [x.strip() for x in re.sub(r"[\[\]]", "", v or "").split(",") if x.strip()]


def fm_of(path):
    t = open(path, encoding="utf-8").read()
    if not t.startswith("---\n"):
        return None, t
    e = t.find("\n---\n", 4)
    if e < 0:
        return None, t
    d = {}
    for line in t[4:e].split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            d[k.strip()] = v.strip()
    return d, t[e + 5:]


BUILDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build-triggers.py")
UNIT_DIRS = ("entities", "concepts", "topics")   # 빌더가 주장 단위로 쪼개는 폴더 (collect_wiki_pages 와 같음)


def load_builder(path=BUILDER):
    """색인 빌더를 모듈로 로드. 실패 시 None — lint 는 이 검사 하나 때문에 멈추면 안 된다."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_bt_for_lint", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)       # 빌더는 __main__ 가드가 있어 로드만으로 색인을 쓰지 않는다
        for name in ("extract_units", "_body_lines", "_mk_unit", "HEAD_RE", "NUM_RE",
                     "CITE_RE", "_heading_in", "NO_BULLET_HEADINGS"):
            getattr(mod, name)
        return mod
    except Exception:
        return None


class _SpanList(list):
    """슬라이스에 시작·끝 줄 번호를 달아 돌려주는 줄 목록.

    extract_units 의 반환값에는 줄 범위가 없고 범위 '텍스트'만 있다. 범위 규칙을 lint 에 복제하면
    빌더가 바뀔 때 두 판정이 조용히 갈린다 — 그래서 빌더가 _mk_unit 에 넘기는 `lines[i:j]` 슬라이스
    자체에서 i·j 를 읽는다. 빌더 파일은 건드리지 않는다.
    """

    def __getitem__(self, k):
        r = list.__getitem__(self, k)
        if isinstance(k, slice):
            r = _Span(r)
            r.span = range(*k.indices(len(self)))
        return r


class _Span(list):
    span = None


def unit_spans(bt, lines):
    """빌더 규칙 그대로 주장 단위를 뽑고, 단위들이 덮는 줄 번호 합집합과 단위 수를 돌려준다."""
    covered = set()
    orig = bt._mk_unit

    # 로드한 사본 모듈의 _mk_unit 만 감싼다 — extract_units 는 모듈 전역에서 이름을 찾으므로 이걸로 충분
    def _mk(anchor_src, text, body, rng, seen):
        if getattr(rng, "span", None) is not None:
            covered.update(rng.span)
        return orig(anchor_src, text, body, rng, seen)

    bt._mk_unit = _mk
    try:
        units = bt.extract_units(_SpanList(lines))
    finally:
        bt._mk_unit = orig
    return covered, len(units)


def claims_outside_units(paths=None, inbox_stems=None, bt=None):
    """주장 단위 밖에서 inbox 노트를 인용하는 줄을 센다.

    왜: recall 은 주장 단위(소제목·`- **굵은 글머리**`)로 소환한다. 단위 밖 문단·평글머리에 녹은
    지식은 페이지 통째(hub 감점)로만 나와 사실상 소환되지 않는다 — 인용은 됐으니 '고아 승격' 검사도
    못 잡는 증발 경로다. 야간이 이 수치를 보고 hub 페이지부터 형식을 고친다.
    paths·inbox_stems·bt 는 테스트 주입용. 반환: None(빌더 로드 실패) 또는
    {"lines": n, "pages": p, "hub_pages", "hub_lines", "zero_pages", "zero_lines", "top": [(rel, n, hub)]}.
    """
    bt = bt or load_builder()
    if bt is None:
        return None
    if paths is None:
        paths = sorted(p for sub in UNIT_DIRS
                       for p in glob.glob(os.path.join(WIKI, "wiki", sub, "*.md")))
    if inbox_stems is None:
        inbox_stems = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(INBOX, "*.md"))}

    per = []   # (rel, 줄수, hub 여부)
    for path in paths:
        lines = bt._body_lines(path)
        covered, n_units = unit_spans(bt, lines)
        stack, in_fence, n = {}, False, 0
        for i, ln in enumerate(lines):
            if ln.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            h = bt.HEAD_RE.match(ln)
            if h:
                level = len(h.group(1))
                for lv in [lv for lv in stack if lv >= level]:
                    del stack[lv]
                stack[level] = bt.NUM_RE.sub("", h.group(2).strip())
                continue
            # 연결·출처·History 절은 링크·이력 목록이라 주장 자리가 아니다 — 거기 인용은 정상
            if any(bt._heading_in(t, bt.NO_BULLET_HEADINGS) for t in stack.values()):
                continue
            if i in covered:
                continue
            cites = {s[:-3] if s.endswith(".md") else s for s in bt.CITE_RE.findall(ln)}
            if cites & inbox_stems:          # 실재 노트만 — 날짜형 다른 문자열 오탐 차단
                n += 1
        if n:
            per.append((oscompat.rel(path, WIKI) if path.startswith(WIKI) else path, n, n_units > 0))

    hub = [x for x in per if x[2]]
    zero = [x for x in per if not x[2]]
    return {
        "lines": sum(x[1] for x in per), "pages": len(per),
        "hub_pages": len(hub), "hub_lines": sum(x[1] for x in hub),
        "zero_pages": len(zero), "zero_lines": sum(x[1] for x in zero),
        "top": sorted(per, key=lambda x: (-x[1], x[0]))[:3],
    }


def check_new_fields(stem, fm, keys):
    """노트의 새 칸에서 읽는 쪽이 조용히 무시할 값을 알린다."""
    out = []
    t = fm.get("type")
    if t is not None and t not in note_schema.TYPES:
        out.append(f"type 무효({t or '없음'}): {stem}  → kind 로 읽힌다")
    if fm.get("scope") not in (None, "always"):
        out.append(f"scope 무효({fm['scope'] or '없음'}): {stem}  → always 만 쓴다")
    if "symptoms" in fm:
        got = note_schema.parse_list(fm["symptoms"])
        if not got and fm["symptoms"] != "[]":
            out.append(f"symptoms 를 읽을 수 없음: {stem}  → 한 줄 목록 [\"문구\"] 으로 적는다")
        short = [s for s in got if len(s) < note_schema.SYMPTOM_MIN]
        if short:
            out.append(f"증상이 {note_schema.SYMPTOM_MIN}자 미만 {len(short)}건: {stem}  → 아무 출력에나 걸린다")
    for key in multi(fm.get("similar", "")):
        if key.split(" ")[0] not in keys:
            out.append(f"similar 대상 없음: {stem} → {key.split(' ')[0]}")
    return out


def big_page(txt):
    """제품 페이지가 나눌 만큼 큰가 → (글자 수, 주장 수) 또는 None."""
    body = txt.split("\n---\n", 1)[-1] if txt.startswith("---\n") else txt
    claims, skip, fence = 0, 0, False
    for ln in body.split("\n"):
        if ln.startswith("```"):
            fence = not fence
        h = None if fence else re.match(r"^(#{1,6})\s+(.*)$", ln)
        if h and (not skip or len(h.group(1)) <= skip):
            skip = len(h.group(1)) if NOT_CLAIMS_RE.match(h.group(2)) else 0
        elif not fence and not skip and ln.startswith("- **"):
            claims += 1
    return (len(body), claims) if len(body) > PAGE_MAX_CHARS or claims > PAGE_MAX_CLAIMS else None


def main(strict=False):
    notes = {}
    for p in sorted(glob.glob(os.path.join(INBOX, "*.md"))):
        if os.path.basename(p) == "README.md":
            continue
        fm, body = fm_of(p)
        stem = os.path.basename(p)[:-3]
        if fm is None:
            block.append(f"frontmatter 없음: {stem}")
            continue
        for k in REQ:
            if k not in fm:
                block.append(f"{k} 누락: {stem}")
        if "kind" not in fm and fm.get("type") in note_schema.TYPES:
            advise.append(f"kind 없음(type={fm['type']}): {stem}  → 옛 kind 만 읽는 코드에서 빠진다")
        elif fm.get("kind") not in KINDS:
            if "kind" not in fm:
                block.append(f"kind 누락: {stem}")
            block.append(f"kind 무효({fm.get('kind') or '없음'}): {stem}  → 색인에서 조용히 빠진다")
        if not re.search(r"^#\s+\S", body, re.M):
            block.append(f"H1 없음: {stem}  → 소환 시 주입할 제목이 없다")
        notes[stem] = fm

    dk = collections.Counter(f.get("dedup_key", "") for f in notes.values())
    for k, v in dk.items():
        if v > 1 and k:
            advise.append(f"dedup_key 중복 {v}회: {k}")

    keys = set(notes) | set(dk)
    for stem, fm in notes.items():
        advise.extend(check_new_fields(stem, fm, keys))

    # wiki 페이지 수집 + 링크 감사
    pages, bodies, masked = {}, {}, {}
    for sub in PAGE_DIRS:
        for p in glob.glob(os.path.join(WIKI, "wiki", sub, "*.md")):
            stem = os.path.basename(p)[:-3]
            pages[stem] = oscompat.rel(p, WIKI)
            bodies[stem] = open(p, encoding="utf-8").read()
            masked[stem] = mask_code(bodies[stem])

    for stem, rel in sorted(pages.items()):
        big = big_page(bodies[stem]) if rel.startswith("wiki/entities/") else None
        if big:
            advise.append(f"큰 제품 페이지: {rel} {big[0]:,}자·주장 {big[1]}개  → 하려는 일로 하위 페이지를 나눈다(기준 {PAGE_MAX_CHARS:,}자·{PAGE_MAX_CLAIMS}개)")

    known = set(pages) | set(notes)
    inbound = collections.Counter()
    for stem, txt in masked.items():
        for link in links_in(txt):
            if link not in known:
                advise.append(f"orphan 링크: {pages[stem]} → [[{link}]]")
            if link != stem:      # 자기참조는 유입이 아니다
                inbound[link] += 1

    # inbound 0 페이지 — graph 상 섬. 소환은 되지만 사람이 탐색으로 도달할 길이 없다.
    # index.md 는 전부를 링크하므로 유입 계산에서 뺀다(빼지 않으면 이 검사가 항상 침묵).
    for stem, rel in sorted(pages.items()):
        if inbound[stem] == 0:
            advise.append(f"inbound 링크 0: {rel}  → 관련 페이지에서 링크 걸 것")

    # 빈 H2 절 — 템플릿만 남고 내용이 안 채워진 자리. 있으면 페이지가 미완성이라는 뜻
    for stem, rel in sorted(pages.items()):
        parts = re.split(r"^(##\s+.+)$", masked[stem], flags=re.M)
        for i in range(1, len(parts) - 1, 2):
            if not parts[i + 1].strip():
                advise.append(f"빈 H2 절: {rel} → {parts[i].strip()}")

    # index.md 미등재 + index 가 가리키는데 파일이 없는 링크
    try:
        idx_path = os.path.join(WIKI, "wiki", "index.md")
        idx_txt = open(idx_path, encoding="utf-8").read()
        for stem, rel in sorted(pages.items()):
            if stem not in idx_txt:
                advise.append(f"index.md 미등재: {rel}")
        for link in sorted(links_in(mask_code(idx_txt))):
            if link not in known:
                advise.append(f"index.md 죽은 링크: [[{link}]]  → 파일 없음(이름 변경·삭제 흔적)")
    except Exception:
        advise.append("index.md 를 읽을 수 없음")

    # supersedes 대상 존재 검사 — blocking.
    # 오타로 없는 dedup_key 를 지목하면 옛 노트가 색인에 그대로 남아 뒤집힘이 조용히 무효가 된다.
    dedup_keys = {f.get("dedup_key", "") for f in notes.values()} | set(notes)
    for src, fm in list(notes.items()) + [(s, fm_of(os.path.join(WIKI, pages[s]))[0] or {})
                                          for s in sorted(pages)]:
        own = fm.get("dedup_key", "")
        for key in multi(fm.get("supersedes", "")):
            if key == own:
                block.append(f"supersedes 자기참조: {src} → {key}")
            elif key not in dedup_keys:
                block.append(f"supersedes 대상 없음: {src} → {key}  → 뒤집힘이 색인에 반영 안 된다")

    # 승격했는데 아무 페이지도 인용 안 하는 노트 — 지식이 조용히 증발한 자리
    all_wiki = "\n".join(bodies.values())
    # harness·decision·domain-fact 는 승격 대상이 wiki 페이지가 아니다(CLAUDE.md·사람검색·전용스킬).
    # 이걸 안 빼면 정상 승격된 노트가 전부 "고아"로 잡혀 지표가 무의미해진다.
    orphaned = [s for s, f in notes.items()
                if f.get("status") == "ingested" and note_schema.auto_eligible(f)
                and s not in all_wiki]
    if orphaned:
        advise.append(f"승격됐으나 어느 페이지도 인용 안 함: {len(orphaned)}건 (예: {orphaned[:3]})")

    # 주장 단위 밖 인용 — advisory 만(rc 불변). 형식 문제지 색인 무결성 문제가 아니다.
    # 맨 앞에 넣는다: 비-strict 출력은 25건에서 잘려 요약 한 줄이 '외 N건'에 묻힌다
    cu = claims_outside_units(inbox_stems=set(notes))
    if cu is None:
        advise.insert(0, "주장 단위 검사 생략(빌더 로드 실패)")
    elif cu["lines"]:
        ex = ", ".join(f"{rel} {n}줄" for rel, n, _ in cu["top"])
        advise.insert(0, f"주장 단위 밖 인용: {cu['lines']}줄/{cu['pages']}페이지 "
                         f"(hub {cu['hub_lines']}줄/{cu['hub_pages']}페이지 · 단위 0 "
                         f"{cu['zero_lines']}줄/{cu['zero_pages']}페이지; 예: {ex}) "
                         f"→ '- **주장** — 근거' 형식으로")

    # 색인 stale — 훅은 빌드 산출물만 읽으므로 이게 밀리면 소환이 조용히 옛 상태를 본다
    try:
        tmtime = os.path.getmtime(TRIGGERS)
        newer = [os.path.basename(p) for p in glob.glob(os.path.join(INBOX, "*.md"))
                 if os.path.getmtime(p) > tmtime]
        newer += [os.path.basename(p) for p in glob.glob(os.path.join(WIKI, "wiki", "*", "*.md"))
                  if os.path.getmtime(p) > tmtime and "_generated" not in p]
        if newer:
            block.append(f"색인 stale: triggers.json 이후 수정된 파일 {len(newer)}건 "
                         f"→ build-triggers.py 재실행 필요")
    except Exception:
        block.append("triggers.json 없음 → build-triggers.py 실행 필요")

    print(f"[blocking {len(block)}건 / advisory {len(advise)}건]\n")
    for m in block:
        print("  ✗", m)
    if block and advise:
        print()
    # 무인 경로(--strict)는 사람이 스크롤하지 않는다 — 리포트에 넣으려면 전량이 필요하다
    cap = len(advise) if strict else 25
    for m in advise[:cap]:
        print("  ·", m)
    if len(advise) > cap:
        print(f"  · ... 외 {len(advise)-cap}건")
    # --strict 여부와 무관하게 blocking 이면 1. 플래그는 호출부의 의도 표명이지 동작 전환이 아니다
    return 1 if block else 0


if __name__ == "__main__":
    unknown = [a for a in sys.argv[1:] if a != "--strict"]
    if unknown:
        print(f"알 수 없는 인자: {unknown}  (지원: --strict)")
        sys.exit(2)
    sys.exit(main(strict="--strict" in sys.argv[1:]))
