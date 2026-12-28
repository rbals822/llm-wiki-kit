#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Role: 노트끼리, 노트와 페이지 주장이 얼마나 비슷한지 잰다. 캡처 훅(저장 때 중복 검사)과 정본화·배치 계획(비슷한 기존 주장)이 나눠 쓴다
Key Features: TF-IDF 코사인(LLM 호출 0), 같은 세션·날·제품끼리만 비교, 담김 판정, 비슷한 주장 상위 N개, 시간 예산
Dependencies: 표준 라이브러리만. 주장 단위는 scripts/build-triggers.py 의 extract_units 를 호출자가 넘긴다
Notes:
  - 유사도 정의: 낱말 = 영숫자 2자 이상 + 한글 두 글자씩, 제목 3배·슬러그 2배·
    본문 1배, (1+ln tf)·ln(N/df), 노트 30% 이상에 나오는 낱말 제외. 바꾸면 0.5·0.4 기준을 다시 재야 한다.
    같은 스냅샷에서 이 파일로 다시 재 107쌍(0.5 이상 36쌍)이 나오는 것을 확인했다.
  - **비슷하다고 옛 노트를 자동으로 빼지 않는다.** 0.5 이상 36쌍 거의 전부가 서로 상대에게 없는 수치·조건을 갖고 있었다.
    옛 노트가 새 노트에 사실상 통째로 담길 때만 supersedes 를 권하고, 나머지는 이어만 두고 정본화가 한 주장으로 합친다.
  - 훅은 시스템 파이썬 3.9 로 돈다. 2행의 coding 선언을 지우지 않는다(canonicalize.py Notes 참조).
"""
import collections
import math
import os
import re
import time

STRONG = 0.5             # 이 이상은 같은 교훈으로 본다(표본 12쌍 중 11쌍)
WEAK = 0.4               # 0.4~0.5 는 절반만 같은 교훈이었다. 후보로만 남긴다
COMMON = 0.3             # 이 비율 넘게 나오는 낱말은 세지 않는다
CONTAINED = 0.9          # 옛 노트의 낱말(희소도 가중)이 이만큼 새 노트에 있으면 담겼다고 본다
WORD_RE = re.compile(r"[a-z0-9_]{2,}|[가-힣]{2,}")
HARD_RE = re.compile(r"\d[\d.,:]*\d|\d|[A-Za-z_][\w./\-]{3,}")     # 수치와 식별자 — 하나라도 빠지면 담긴 것이 아니다


class OutOfTime(Exception):
    """시간 예산을 넘었다. 호출자는 검사를 건너뛴다."""


def tokens(s):
    """낱말 목록. 한글은 조사가 붙어 흔들리므로 두 글자씩 자른다."""
    out = []
    for w in WORD_RE.findall(s.lower()):
        if "가" <= w[0] <= "힣":
            out += [w[i:i + 2] for i in range(len(w) - 1)]
        else:
            out.append(w)
    return out


def bag(title, slug, body):
    return collections.Counter(tokens(title) * 3 + tokens(slug.replace("-", " ")) * 2 + tokens(body))


class Space:
    """문서 모음 하나의 낱말 무게."""

    def __init__(self, bags):
        self.n = len(bags)
        self.df = collections.Counter(w for b in bags for w in b)

    def vec(self, b):
        v = {}
        for w, k in b.items():
            # 새 노트에만 있는 낱말은 모음에 한 번 나온 것으로 친다
            df = self.df.get(w, 0) or 1
            if df < self.n * COMMON or self.n < 10:
                v[w] = (1 + math.log(k)) * math.log(max(self.n, 2) / min(df, max(self.n, 2) - 1))
        z = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / z for w, x in v.items()}


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0.0) for w, x in a.items())


def _names(raw):
    return {x.strip() for x in re.sub(r"[\[\]]", "", raw or "").split(",") if x.strip()}


def load_notes(inbox, deadline=None):
    """inbox 노트 → [{stem, key, day, session, ents, status, title, body}]. 읽지 못한 파일은 건너뛴다."""
    out = []
    for name in sorted(os.listdir(inbox)):
        if not name.endswith(".md") or name == "README.md":
            continue
        if deadline and time.monotonic() > deadline:
            raise OutOfTime()
        try:
            with open(os.path.join(inbox, name), encoding="utf-8") as f:
                txt = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        end = txt.find("\n---\n", 4)
        if not txt.startswith("---\n") or end < 0:
            continue
        fm = dict(re.findall(r"^([a-z_]+):[ \t]*(.*?)[ \t]*$", txt[4:end], re.M))
        body, stem = txt[end + 5:], name[:-3]
        m = re.search(r"^#\s+(.+)$", body, re.M)
        out.append({"stem": stem, "key": fm.get("dedup_key") or stem[11:], "day": fm.get("captured") or stem[:10],
                    "session": fm.get("session", ""), "ents": _names(fm.get("entities")), "status": fm.get("status", ""),
                    "title": m.group(1) if m else "", "body": body})
    return out


def _related(a, b):
    """비교할 사이인가 — 같은 세션, 같은 날, 같은 제품 중 하나. 107쌍 중 103쌍, 0.5 이상 36쌍 중 35쌍이 여기 든다."""
    return (bool(a["session"]) and a["session"] not in ("unknown", "?") and a["session"] == b["session"]) \
        or a["day"] == b["day"] or bool(a["ents"] & b["ents"])


def contained(old, new, space):
    """옛 글이 새 글에 사실상 통째로 들었나. 수치·식별자는 하나도 빠지면 안 된다."""
    hard = lambda s: {x.strip(".,:/-").replace(",", "") for x in HARD_RE.findall(s)}
    if not hard(old["body"]) <= hard(new["body"]):
        return False
    has, words = set(tokens(new["body"])), set(tokens(old["body"]))
    w = {x: math.log(max(space.n, 2) / (space.df.get(x, 0) or 1)) for x in words}
    total = sum(w.values())
    return total > 0 and sum(v for x, v in w.items() if x in has) / total >= CONTAINED


def similar_notes(new, notes, limit=3, deadline=None):
    """새 노트와 비슷한 기존 노트 [(key, 점수, 담겼나)] 점수순. 뒤집힌 노트와 자기 자신은 뺀다.
    new 는 load_notes 의 항목과 같은 모양이다."""
    bags = {}
    for n in notes:
        if deadline and time.monotonic() > deadline:
            raise OutOfTime()
        bags[n["stem"]] = bag(n["title"], n["stem"][11:], n["body"])
    space = Space(list(bags.values()))
    q = space.vec(bag(new["title"], new["key"], new["body"]))
    out = []
    for n in notes:
        if n["stem"] == new["stem"] or n["status"] == "superseded" or not _related(new, n):
            continue
        s = cosine(q, space.vec(bags[n["stem"]]))
        if s >= WEAK:
            out.append((n["key"], round(s, 2), s >= STRONG and contained(n, new, space)))
    return sorted(out, key=lambda x: (-x[1], x[0]))[:limit]


# ---------- 노트 ↔ 페이지 주장 ----------

def claim_space(claims):
    """주장 목록 [{p, t, text}] 에 벡터를 단다 → (Space, 벡터 목록)."""
    bags = [bag(c["t"], "", c["text"]) for c in claims]
    space = Space(bags)
    return space, [space.vec(b) for b in bags]


def similar_claims(title, slug, body, claims, space, vecs, limit=5, floor=0.12):
    """노트와 비슷한 기존 주장 [(점수, 주장)] 상위 limit 개. floor 아래는 낱말 몇 개가 우연히 겹친 것이라 뺀다."""
    q = space.vec(bag(title, slug, body))
    got = sorted(((cosine(q, v), i) for i, v in enumerate(vecs)), key=lambda x: (-x[0], x[1]))[:limit]
    return [(round(s, 2), claims[i]) for s, i in got if s >= floor]


def collect_claims(bt, wiki):
    """wiki 페이지의 주장 단위 [{p: 경로, a: anchor, t: 제목, text: 글, cites: 인용 노트들, bullet: 굵은 글머리인가}].
    bt 는 build-triggers.py 모듈이다 — 소환이 보는 단위와 여기서 세는 단위가 같아야 한다."""
    out = []
    for sub in ("entities", "concepts", "topics"):
        folder = os.path.join(wiki, "wiki", sub)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if not name.endswith(".md"):
                continue
            for u in bt.extract_units(bt._body_lines(os.path.join(folder, name))):
                cites = {c[:-3] if c.endswith(".md") else c for c in bt.CITE_RE.findall(u["range"])}
                out.append({"p": f"wiki/{sub}/{name}", "a": u["anchor"], "t": u["t"], "text": u["range"],
                            "cites": cites, "bullet": u["range"].startswith("- **")})
    return out


def marked_similar(raw):
    """frontmatter 의 `similar: [key 0.66, key2 0.43]` → [(key, 점수)]. 점수가 없거나 깨졌으면 0."""
    out = []
    for x in re.sub(r"[\[\]]", "", raw or "").split(","):
        m = re.match(r"\s*(\S+)(?:\s+(\d(?:\.\d+)?))?\s*$", x)
        if m:
            out.append((m.group(1), float(m.group(2) or 0)))
    return out


def subpages(wiki):
    """제품 → 하위 페이지 경로들. frontmatter 에 `entity: <제품>` 이 있는 entities 페이지다(`<제품>.md` 는 입구)."""
    out, folder = {}, os.path.join(wiki, "wiki", "entities")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith(".md"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            head = f.read(3000)
        end = head.find("\n---\n", 4)
        m = re.search(r"^entity:[ \t]*([^\s#]+)", head[:end], re.M) if head.startswith("---\n") and end > 0 else None
        owner = m.group(1).strip("\"'") if m else ""
        if owner and owner != name[:-3]:
            out.setdefault(owner, []).append(f"wiki/entities/{name}")
    return out
