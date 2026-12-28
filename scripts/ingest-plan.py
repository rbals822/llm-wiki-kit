#!/usr/bin/env python3
"""pending 노트 → ingest 배치 계획. LLM 호출 없는 결정적 계산.

Role: 어느 노트를 어느 배치에서 처리할지, 어느 wiki 페이지에 닿는지를 미리 확정한다.
Key Features: 엔티티 연결요소 배치 분할, 기존 페이지·하위 페이지 매칭, 근사중복 탐지, 비슷한 기존 주장, volatile 표식
Dependencies: 표준 라이브러리 + scripts/ 의 build-triggers.py·canonicalize.py(route)·note_schema.py·note_similar.py
Notes:
  - 배치 축은 **소유 페이지**다. 노트 단위 서로소는 애초에 불가능하다 — bigquery·
    appsflyer 같은 허브 엔티티 때문에 엔티티 그래프가 거대 연결요소 하나로 뭉쳐서
    연결요소로 잘라봐야 다시 쪼개는 순간 같은
    페이지를 두 배치가 건드린다. 필요한 불변식은 "노트가 안 겹친다"가 아니라
    "쓰는 페이지가 안 겹친다"이므로, 노트마다 소유 엔티티를 하나 정하고 그 페이지를
    가진 배치만 쓰게 한다. 남의 페이지는 인용만 하고 직접 고치지 않는다.
  - 소유 엔티티 = 그 노트의 엔티티 중 **전역 빈도가 가장 낮은 것**. 가장 구체적인
    축이라 응집이 잘 되고, 허브 엔티티로 쏠리지 않는다.
  - 기본은 **직렬**이다. 병렬은 초기 백로그를 밀 때만 명시적으로 켠다 — 직렬이면
    페이지 충돌 자체가 성립하지 않아 fragment 병합 규약이 필요 없다.
  - 페이지로 보낼 노트는 canonicalize.route() 가 정한다. 즉시 정본화와 야간이 다르게 가르면 노트가 영영 pending 으로 남는다.
    fact·decision(옛 domain-fact·decision)과 항상 적용할 규칙은 대상이 아니다.
  - 비슷한 기존 주장(`similar_claims`)은 앞의 SIMILAR_NOTES 건에만 붙인다. nightly.sh 가 이 출력을 60KB 에서 자르는데
    하루 상한이 25건이라 그 뒤는 쓰이지 않는다.
  - 계획만 만든다. 페이지를 쓰지도 status 를 바꾸지도 않는다.
"""
import os, re, json, glob, sys, argparse, difflib, collections

SIMILAR_NOTES = 25        # 야간 하루 상한과 같다
DUP_RATIO = 0.82          # 이 위면 근사중복 후보로 플래그. 0.90 쌍이 실제로 방치된 전례가 있다
DEFAULT_MAX = 25          # 배치당 노트 상한. 넘으면 워커 컨텍스트가 넘쳐 품질이 떨어진다

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import INBOX, WIKI  # noqa: E402
import oscompat  # noqa: E402
from importlib import util as _u
_spec = _u.spec_from_file_location("bt", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build-triggers.py"))
_bt = _u.module_from_spec(_spec); _spec.loader.exec_module(_bt)
is_volatile = _bt.is_volatile
import canonicalize, note_schema, note_similar


def canon(e):
    """저장 때와 같은 이름표로 고친 뒤 빌더의 색인 규칙을 따른다."""
    return _bt.canon(note_schema.canon_entity(e))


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
    m = re.search(r"^#\s+(.+)$", body, re.M)
    fm["_title"] = m.group(1).strip() if m else ""
    fm["_path"] = oscompat.rel(path, WIKI)
    fm["_stem"] = os.path.basename(path)[:-3]
    raw = re.sub(r"[\[\]]", "", fm.get("entities", "")).split(",")
    fm["_ents"] = [c for c in (canon(e.strip()) for e in raw if e.strip()) if c]
    return fm


def existing_pages():
    """엔티티 → (전유 가능 페이지, 공유 페이지).

    entity 페이지는 파일명이 곧 그 엔티티라 소유가 성립한다. concept·topic 은
    여러 엔티티를 가로지르는 집계라 누구의 것도 아니다 — `claude-code` 를 소유한다고
    그걸 14개 엔티티 중 하나로 선언한 silent-failure 개념 페이지까지 소유하면,
    엔티티 하나당 개념 페이지 여럿이 딸려와 배치 간 충돌이 많이 생긴다.
    공유 페이지는 직렬 실행이 전제이거나, 병렬이면 fragment 델타로만 건드린다.
    """
    own, shared = collections.defaultdict(list), collections.defaultdict(list)
    for p in sorted(glob.glob(os.path.join(WIKI, "wiki", "entities", "*.md"))):
        own[os.path.basename(p)[:-3]].append(oscompat.rel(p, WIKI))
    for e, paths in note_similar.subpages(WIKI).items():      # 나뉜 제품은 하위 페이지도 그 제품의 소유다
        own[e] += [p for p in paths if p not in own[e]]
        for p in paths:
            own.pop(os.path.basename(p)[:-3], None)
    for sub in ("concepts", "topics"):
        for p in sorted(glob.glob(os.path.join(WIKI, "wiki", sub, "*.md"))):
            fm = parse(p)
            if not fm:
                continue
            for e in fm["_ents"]:
                shared[e].append(oscompat.rel(p, WIKI))
    return own, shared


def assign_owners(notes):
    """노트 → 소유 축. 엔티티가 있으면 최저빈도 엔티티, 없으면 kind.

    최저빈도를 쓰는 이유: `bigquery` 처럼 40건에 걸친 허브로 묶으면 배치 하나가
    비대해지고 주제 응집도 안 산다. 가장 드문 엔티티가 그 노트의 실제 주제에 가깝다.
    """
    freq = collections.Counter(e for n in notes for e in n["_ents"])
    owners = collections.defaultdict(list)
    for i, n in enumerate(notes):
        if n["_ents"]:
            owner = min(n["_ents"], key=lambda e: (freq[e], e))
        else:
            owner = f"kind:{n['kind']}"
        owners[owner].append(i)
    return owners


def near_dups(notes):
    """제목 유사도로 근사중복 후보. 같은 배치에 넣어 한 번에 판단하게 만드는 게 목적."""
    out = []
    for i in range(len(notes)):
        for j in range(i + 1, len(notes)):
            a, b = notes[i], notes[j]
            if not (set(a["_ents"]) & set(b["_ents"])) and a["kind"] != b["kind"]:
                continue
            r = difflib.SequenceMatcher(None, a["_title"], b["_title"]).ratio()
            if r >= DUP_RATIO:
                out.append({"ratio": round(r, 3), "a": a["_stem"], "b": b["_stem"]})
    return sorted(out, key=lambda d: -d["ratio"])


def add_similar_claims(items, limit=3):
    """계획의 노트마다 비슷한 기존 주장 상위 limit 개. 실패해도 계획은 나간다."""
    try:
        claims = note_similar.collect_claims(_bt, WIKI)
        if not items or not claims:
            return
        space, vecs = note_similar.claim_space(claims)
        for it in items:
            with open(os.path.join(WIKI, it["f"]), encoding="utf-8") as f:
                body = f.read().split("\n---\n", 1)[-1]
            slug = os.path.basename(it["f"])[11:-3]
            it["similar_claims"] = [{"p": c["p"], "t": c["t"][:60], "s": s}
                                    for s, c in note_similar.similar_claims(it["t"], slug, body, claims, space, vecs, limit=limit)]
    except Exception as e:
        print(f"비슷한 주장 찾기 실패: {e}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-per-batch", type=int, default=DEFAULT_MAX)
    ap.add_argument("--limit-batches", type=int, default=0, help="앞에서 N개 배치만 (0=전부)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    notes = []
    other = collections.Counter()
    for p in sorted(glob.glob(os.path.join(INBOX, "*.md"))):
        if os.path.basename(p) == "README.md":
            continue
        fm = parse(p)
        if not fm or not fm["_title"]:
            other["파싱실패"] += 1
            continue
        if fm.get("status") != "pending":
            other["pending 아님"] += 1
            continue
        go, pents, why = canonicalize.route(fm)
        if not go:
            other[why] += 1
            continue
        if pents:
            # 툴 함정이 harness 로 오분류된 노트는 비휘발 엔티티 안에서만 소유 축을 고른다 — claude-code 허브로 새면 예외의 의미가 없다
            fm["_ents"] = pents
        fm.setdefault("kind", note_schema.TYPE_TO_KIND.get(fm.get("type"), "platform"))
        notes.append(fm)

    own_idx, shared_idx = existing_pages()
    subs = note_similar.subpages(WIKI)
    owners = assign_owners(notes)

    # 작은 소유 축들을 배치 하나로 합친다 — 1건짜리 배치 40개는 착수 비용만 든다.
    # 합쳐도 소유 페이지는 여전히 서로소라 불변식이 깨지지 않는다.
    units = sorted(owners.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    batches, cur, cur_owners = [], [], []

    def flush():
        if not cur:
            return
        ents = sorted({e for i in cur for e in notes[i]["_ents"]})
        owned = sorted(cur_owners)
        # 소유 페이지 = 이 배치만 쓴다. 참조 페이지 = 인용만 하고 고치지 않는다.
        own_pages = sorted({p for e in owned for p in own_idx.get(e, [])})
        ref_pages = sorted({p for e in ents for p in shared_idx.get(e, [])}
                           | {p for e in ents for p in own_idx.get(e, [])} - set(own_pages))
        batches.append({
            "id": f"B{len(batches)+1}",
            "owners": owned,
            "notes": [{
                "f": notes[i]["_path"], "t": notes[i]["_title"], "kind": notes[i]["kind"],
                "type": note_schema.note_type(notes[i]), "similar": notes[i].get("similar", ""),
                "ents": notes[i]["_ents"], "vol": is_volatile(notes[i]["_ents"]),
                "observed_with": notes[i].get("observed_with", ""),
            } for i in cur],
            "entities": ents,
            "owned_pages": own_pages,
            "split": {e: subs[e] for e in owned if e in subs},      # 입구와 하위 페이지로 나뉜 제품
            "ref_pages": ref_pages,
        })

    for owner, idxs in units:
        for s in range(0, len(idxs), a.max_per_batch):
            chunk = idxs[s:s + a.max_per_batch]
            if cur and len(cur) + len(chunk) > a.max_per_batch:
                flush(); cur, cur_owners = [], []
            cur += chunk; cur_owners.append(owner)
    flush()
    if a.limit_batches:
        batches = batches[:a.limit_batches]

    add_similar_claims([n for b in batches for n in b["notes"]][:SIMILAR_NOTES])

    plan = {
        "pending_ingestable": len(notes),
        "batches": batches,
        "near_duplicates": near_dups(notes),
        "excluded": dict(other),
    }
    if a.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return

    print(f"ingest 대상 pending: {len(notes)}건 → 배치 {len(batches)}개")
    print(f"제외: {dict(other)}")
    if plan["near_duplicates"]:
        print(f"\n근사중복 후보 {len(plan['near_duplicates'])}쌍 (같은 배치에서 한 번에 판단할 것):")
        for d in plan["near_duplicates"][:10]:
            print(f"  {d['ratio']}  {d['a']}\n         {d['b']}")
    print()
    # 불변식 검사: 소유 페이지가 배치 간에 겹치면 직렬이 아닌 한 lost update 가 난다
    seen, clash = {}, []
    for b in batches:
        for p in b["owned_pages"]:
            if p in seen:
                clash.append((p, seen[p], b["id"]))
            seen[p] = b["id"]
    print("소유 페이지 충돌:", f"{len(clash)}건 — {clash[:3]}" if clash else "없음 (배치 간 서로소)")
    print()
    for b in batches:
        vol = sum(1 for n in b["notes"] if n["vol"])
        print(f"{b['id']}: 노트 {len(b['notes']):2}건 (volatile {vol}) | 소유 {len(b['owned_pages'])}p"
              f" / 참조 {len(b['ref_pages'])}p")
        print(f"    소유축: {', '.join(b['owners'][:8])}")


if __name__ == "__main__":
    sys.exit(main())
