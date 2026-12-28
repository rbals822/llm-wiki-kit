#!/usr/bin/env python3
"""
Role: 노트 한 건을 위키의 raw/inbox 에 규격대로 쓴다. 저장 훅(stop_capture.py)이 불러 쓴다
Key Features: 슬러그 중복 방지, 이름표 통일, 새 칸(type·when·symptoms·scope), supersedes 검증, 분야·제목 채우기, 비슷한 노트 찾기
Dependencies: 표준 라이브러리, scripts/ 의 kit_paths.py·note_schema.py·note-area.py·note_similar.py
Notes:
  - 노트는 **먼저 쓰고 나서** 덧붙인다(enrich). 덧붙이다 죽거나 훅 제한 시간에 걸려도 내용은 남는다.
  - supersedes 는 raw/inbox 에 실재하는 dedup_key 만 적는다. 없는 키는 점검(wiki-lint)이 막아 정본화가 통째로 실패한다.
  - 비슷한 노트가 있어도 새 노트를 버리지 않는다. 비슷한 쌍도 거의 전부 서로에게 없는 수치·조건이 있었다.
    대신 `similar` 로 이어 두면 정본화가 기존 주장에 합친다.
"""
import datetime
import json
import os
import re
import sys
import time

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.dont_write_bytecode = True      # 플러그인 폴더에 .pyc 를 남기지 않는다
sys.path.append(SCRIPTS)
from kit_paths import INBOX, WIKI  # noqa: E402,F401
import oscompat  # noqa: E402

CAPTURE_LOG = os.path.join(INBOX, ".capture.log")
SIMILAR_BUDGET = 4.0        # 중복 검사에 쓸 시간(초), 한 프로세스 합계. Stop 훅은 10초에 잘리고 한 턴에 노트가 3건까지 온다

FRONTMATTER_KEY_RE = re.compile(r"^dedup_key:\s*(.+)$", re.M)
SLUG_SAFE_RE = re.compile(r"[^0-9a-zA-Z가-힣._-]+")
ENTITY_SAFE_RE = re.compile(r"[^0-9a-z._-]+")     # 밑줄은 이름의 일부다(curl_cffi)

# kind = "무엇이 이 지식을 소환하는가". recall 훅의 라우팅 축이므로 값이 흔들리면 안 됨
KINDS = ("platform", "verification", "craft-visual", "harness", "decision", "domain-fact")

# 엔티티는 고유 제품·서비스명만. 일반명사는 트리거로 쓰면 오발만 늘어 걸러낸다
ENTITY_STOPWORDS = {
    "css", "html", "api", "json", "sql", "http", "https", "ui", "ux", "db",
    "cli", "markdown", "yaml", "regex", "shell", "bash", "web", "app", "llm",
}


def log(msg):
    """캡처 동작 기록 — 기준 튜닝의 근거자료"""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(CAPTURE_LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


_MODULES = {}


def wiki_module(name):
    """scripts/ 의 모듈. 못 읽으면 None — 그 몫만 빠지고 노트 저장은 옛 규칙으로 계속된다."""
    if name not in _MODULES:
        _MODULES[name] = None
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "wiki_" + name.replace("-", "_"), os.path.join(SCRIPTS, name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _MODULES[name] = mod
        except Exception as e:
            log(f"모듈 로드 실패 {name}: {type(e).__name__}")
    return _MODULES[name]


def clean_entities(raw):
    """판정기가 준 엔티티를 recall 훅이 정규식으로 쓸 수 있게 정규화. 일반명사·중복 제거, 표기 흔들림 통일."""
    if not isinstance(raw, list):
        return []
    canon = getattr(wiki_module("note_schema"), "ENTITY_CANON", {})
    out = []
    for e in raw:
        if not isinstance(e, str):
            continue
        e = e.strip().lower()
        # curl_cffi 처럼 정본 이름에 밑줄이 든 것이 있어 이름을 고친 것은 다시 거르지 않는다
        e = canon.get(e) or canon.get(ENTITY_SAFE_RE.sub("-", e).strip("-.")) or ENTITY_SAFE_RE.sub("-", e).strip("-.")
        if not e or len(e) < 2 or e in ENTITY_STOPWORDS or e in out:
            continue
        out.append(e)
    return out[:3]


DUP_PREFIX_LEN = 40     # 슬러그는 60자에서 잘린다 — 끝만 다른 쌍(`...absolute-ratio`/`...absolute-ra`)이 정확일치를 통과했다


def slug_prefix_hit(slug):
    """앞 40자가 같은 기존 inbox 키(정확일치 포함)를 돌려준다. 없으면 None.

    파일명 `YYYY-MM-DD-<slug>.md` 에서 키를 뗀다. 40자 미만 슬러그는 정확일치와 같아진다. Stop 훅도 이 함수를 쓴다.
    """
    head = slug[:DUP_PREFIX_LEN]
    try:
        for n in os.listdir(INBOX):
            if n.endswith(".md") and re.match(r"^\d{4}-\d{2}-\d{2}-", n):
                key = n[11:-3]
                if key[:DUP_PREFIX_LEN] == head:
                    return key
    except Exception:
        pass
    return None


def inbox_key_aliases():
    """inbox 별칭 → 정본 dedup_key. 별칭 = frontmatter dedup_key·날짜 뗀 슬러그·파일 stem.

    wiki-lint 는 dedup_key 와 stem 만 대상으로 인정한다 — 날짜 뗀 슬러그로 지목돼도
    정본 dedup_key 로 바꿔 써야 lint blocking 을 피한다.
    """
    aliases = {}
    try:
        names = os.listdir(INBOX)
    except Exception:
        return aliases
    for name in names:
        if not name.endswith(".md") or name == "README.md":
            continue
        stem = name[:-3]
        try:
            head = open(os.path.join(INBOX, name), encoding="utf-8").read(800)
        except Exception:
            continue
        m = FRONTMATTER_KEY_RE.search(head)
        key = m.group(1).strip() if m else stem
        aliases[key] = key
        aliases.setdefault(stem, key)
        if re.match(r"^\d{4}-\d{2}-\d{2}-", stem):
            aliases.setdefault(stem[11:], key)
    return aliases


def resolve_supersedes(raw, own_slug):
    """블록·판정기의 supersedes(문자열 `a, b`·`[a, b]` 또는 리스트) → (기입할 키, 버린 키).
    실재하지 않거나 자기 자신을 가리키면 버린다 — 둘 다 wiki-lint blocking 이라 정본화가 통째로 실패한다."""
    if isinstance(raw, str):
        cands = [x.strip() for x in re.sub(r"[\[\]]", "", raw).split(",")]
    elif isinstance(raw, list):
        cands = [x.strip() for x in raw if isinstance(x, str)]
    else:
        return [], []
    cands = [c.strip("'\"") for c in cands if c.strip("'\"")]
    if not cands:
        return [], []
    aliases = inbox_key_aliases()
    kept, dropped = [], []
    for c in cands:
        key = aliases.get(c)
        if not key or key == own_slug:
            dropped.append(c)
        elif key not in kept:
            kept.append(key)
    return kept, dropped


def write_note(note, session_id, today, project, observed_model=None, origin="inline",
               harness_version=None):
    """판정 결과 1건을 inbox 규격 파일로 기록. 기존 파일 덮어쓰지 않음.
    observed_model·harness_version: 관측 모델과 Claude Code 버전. volatile 여부와 무관하게 모든 노트에 기록한다."""
    slug = SLUG_SAFE_RE.sub("-", (note.get("slug") or "").strip()).strip("-")[:60]
    body = (note.get("body") or "").strip()
    title = (note.get("title") or slug).strip()
    if not slug or not body:
        return None
    domain = note.get("domain") if note.get("domain") in ("marketing", "service-dev", "both") else None
    # 새 블록에는 value 가 없다. 색인(build-triggers.py 의 `v`)이 아직 읽어 기본값을 채운다
    value = note.get("value") if note.get("value") in ("high", "medium") else "medium"
    # kind 는 recall 라우팅 축 — 판정기가 헛값을 주면 platform 으로 떨어뜨린다(엔티티 트리거가 그나마 안전)
    schema, fields = wiki_module("note_schema"), []
    kind = note.get("kind") if note.get("kind") in KINDS else "platform"
    try:
        if schema:
            kind = schema.kind_for(note, KINDS)
            fields, bad = schema.new_fields(note)
            if bad:
                log(f"symptom-drop {slug} {len(bad)}건 (8자 미만·200자 초과·5건 초과)")
        else:
            fields = raw_fields(note)
    except Exception as e:
        log(f"새 칸 처리 실패 {slug}: {type(e).__name__}")
        fields = raw_fields(note)
    entities = clean_entities(note.get("entities"))

    fname = f"{today}-{slug}.md"
    path = os.path.join(INBOX, fname)
    if os.path.exists(path):
        return None
    supersedes, dropped = [], []
    try:
        supersedes, dropped = resolve_supersedes(note.get("supersedes"), slug)
    except Exception:
        pass    # 엣지 검증 실패가 노트 저장 자체를 막으면 안 된다 — 엣지 없이 저장
    if dropped:
        log(f"supersedes-drop {slug} → {', '.join(dropped)} (inbox 에 없음·자기참조)")
    content = (
        "---\n"
        f"captured: {today}\n"
        f"domain: {domain or 'service-dev'}\n"
        f"value: {value}\n"
        "status: pending\n"
        f"origin: {origin}\n"
        f"dedup_key: {slug}\n"
        f"project: {project or 'unknown'}\n"
        f"entities: [{', '.join(entities)}]\n"
        f"kind: {kind}\n"
        + "".join(f + "\n" for f in fields)
        # 관측 모델·하네스 버전은 **모든 노트**에 남긴다. 소급 백필이 불가능해 캡처 순간이
        # 유일한 기록 기회고, volatile 판정(kind·엔티티) 자체가 나중에 고쳐질 수 있다. 소환 꼬리표와 야간 충돌
        # 판정은 여전히 volatile 노트에만 쓴다 — 그 한정은 build-triggers(`o`/`hv` 를 vol 항목에만)와 nightly-prompt 가 한다
        + (f"observed_with: {observed_model}\n" if observed_model else "")
        + (f"harness_version: {harness_version}\n" if harness_version else "")
        + (f"supersedes: [{', '.join(supersedes)}]\n" if supersedes else "")
        + f"session: {session_id}\n"
        "---\n\n"
        f"# {title}\n\n{body}\n"
    )
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    enrich(path, slug, has_domain=bool(domain), superseding=bool(supersedes))
    return fname


def raw_fields(note):
    """note_schema 를 못 쓸 때 새 칸을 받은 글 그대로 남긴다. 버리면 다시 얻을 길이 없고, 잘못된 값은 점검기가 알린다."""
    return [f"{k}: {note[k].strip()}" for k in ("type", "when", "symptoms", "scope")
            if isinstance(note.get(k), str) and note[k].strip() and "\n" not in note[k]]


_similar_left = [SIMILAR_BUDGET]


def find_similar(path):
    """방금 쓴 노트와 비슷한 기존 노트 [(key, 점수, 담겼나)]. 시간이 모자라거나 실패하면 빈 목록."""
    sim, t0 = wiki_module("note_similar"), time.monotonic()
    if not sim:
        return []
    try:
        deadline = t0 + _similar_left[0]
        notes = sim.load_notes(INBOX, deadline)
        stem = os.path.basename(path)[:-3]
        me = next(n for n in notes if n["stem"] == stem)
        return sim.similar_notes(me, notes, deadline=deadline)
    except Exception as e:
        log(f"중복 검사 건너뜀 {os.path.basename(path)}: {type(e).__name__}")
        return []
    finally:
        _similar_left[0] -= time.monotonic() - t0


def enrich(path, slug, has_domain, superseding):
    """저장한 노트에 한국어 제목·분야·비슷한 노트를 더한다. 실패해도 노트는 그대로 남는다."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        top, low, area = [], [], wiki_module("note-area")
        try:
            top = area.note_props(text, os.path.basename(path)[:-3]) if area else []
        except Exception as e:
            log(f"분야 채우기 실패 {slug}: {type(e).__name__}")
        found = find_similar(path)
        if found:
            log(f"similar {slug} ~ " + ", ".join(f"{k} {s}" for k, s, _ in found))
            # 옛 노트가 통째로 담겼을 때만 뒤집힘 엣지를 단다. 엣지는 옛 노트를 소환에서 빼므로 애매하면 잇기만 한다
            whole = [k for k, _, inside in found if inside and k != slug]
            if whole and not superseding:
                low.append(f"supersedes: [{', '.join(whole)}]")
            low.append("similar: [" + ", ".join(f"{k} {s}" for k, s, _ in found) + "]")
        if not has_domain:
            name = next((x[6:] for x in top if x.startswith("area: ")), None)
            new = getattr(wiki_module("note_schema"), "AREA_DOMAIN", {}).get(name)
            if new:
                text = text.replace("\ndomain: service-dev\n", f"\ndomain: {new}\n", 1)
        head, body = text[4:].split("\n---\n", 1)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("---\n" + "\n".join(top + [head] + low) + "\n---\n" + body)
        oscompat.replace(tmp, path)
    except Exception as e:
        log(f"덧붙이기 실패 {slug}: {type(e).__name__}")
