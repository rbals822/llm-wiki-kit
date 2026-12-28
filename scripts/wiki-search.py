#!/usr/bin/env python3
"""
Role: LLM 이 Bash 로 부르는 위키 찾기(`wiki find`)의 본체. 말을 하나 이상 받아 맞는 주장을 15건까지 한 줄씩(표시·제목·날짜·경로) 돌려준다
Key Features: 노트와 페이지 주장을 직접 읽음(자동 색인에서 빠진 harness·decision·domain-fact·미인용 노트 포함), 여러 말의 결과 합치기,
              원본 노트로 맞으면 그 노트를 인용한 페이지 주장으로 올림, superseded 제외, 모순·후보·약함 표시, 2,600자 안팎 출력
Dependencies: 표준 라이브러리, scripts/recall_text.py(낱말 규칙), scripts/build-triggers.py(주장 쪼개기·anchor), scripts/note_schema.py(분류)
Notes:
  - triggers.json 을 읽지 않는다. 자동으로 띄우지 않는 노트는 거기 없거나 표식만 있고, 색인을 다시 만들기 전의 노트도 빠진다.
  - 낱말 나누기가 전체로 약 2~3초라 파일마다 나눈 결과를 사용자 임시 폴더에 둔다(파일의 시각·크기가 같으면 다시 쓴다). 규칙 파일이
    바뀌면 통째로 버린다. 못 읽거나 못 써도 느려질 뿐 결과는 같다. 저장소 안에 두면 야간이 커밋해 올린다.
  - 문턱: 10 이상은 "드문 낱말 둘", 6~10 은 약함으로 표시한다.
  - 1위의 절반이 안 되는 것과 약한 것도 자리가 남으면 보여 준다. 5건일 때는 잘랐지만, 15건에서는 자르면 정답이 준다. 약한 것만 나온 때에도 정답이 있을 수 있어 "없음" 이라고 하지 않고 표시만 단다.
  - drafts/ 는 밤에 뽑은 후보다. 순위에서만 점수를 낮추고(DRAFT) 약함 여부는 원래 점수로 본다. 확인되지 않은 글이라 기존 노트를
    뒤집지 못하고, 기록의 `강함=` 에도 세지 않는다 — `강함=0` 이 "확인된 노트로는 못 찾음" 이라는 뜻을 지키게 한다.
  - 훅과 달리 제품 이름도 근거로 센다. LLM 이 골라서 넣은 말이기 때문이다. 대신 이름 하나만 맞은 것은 약함이다.
  - 기록은 raw/inbox/.search.log 다. 소환 훅의 .recall.log 와 섞으면 읽힘률이 오염된다. 기록에 실패해도 검색은 끝까지 한다.
"""
import argparse
import datetime
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import unicodedata

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import note_schema  # noqa: E402
import recall_text  # noqa: E402
from kit_paths import WIKI as ROOT  # noqa: E402
import oscompat  # noqa: E402

LOG = os.path.join(ROOT, "raw", "inbox", ".search.log")
PAGE_DIRS = ("entities", "concepts", "topics", "sources", "conflicts")
READ_PAGES = True       # False 면 정리 페이지를 빼고 노트(와 후보)만 찾는다. 한 층으로 옮기기 전에 이 값만 바꿔 써 본다
TOP = 15
STRONG, FLOOR = 10, 6
SYMPTOM_BONUS = 10      # 관측된 문구가 글자 그대로 맞으면 낱말 점수와 무관하게 강한 근거다
DRAFT = 0.4             # 후보의 순위 점수에 곱한다. 그대로 두면 후보 3,600건에서 맞는 글이 66 → 48곳, 낮추면 63곳이었다
EXTRA_QUERY = 0.25      # 여러 말에 걸린 항목을 조금 올린다. 크게 주면 어디에나 걸리는 넓은 주장이 이긴다
BASE_ITEMS = 2500       # 문턱을 맞춘 때의 항목 수. 노트가 이보다 적어도 이만큼 있는 것으로 보고 희소도를 셈한다. 실제 수로 세면 새 위키에서는 어떤 낱말도 드물지 않아 모두 "없음" 이 된다
PER_FILE = 3
BUDGET = 2600
WIDTHS = range(120, 39, -10)    # 제목 길이. 넘치면 줄인다. 경로는 자르지 않는다 — 잘린 경로로는 읽을 수 없다
QUERY_LOG_MAX = 200

FIELD = re.compile(r"^\s*(?:[-*]\s+)?\**(언제|증상)\**\s*[:：]\**\s*(.+)$", re.M)
QUOTED = re.compile(r"(`+)\s?(.+?)\s?\1(?!`)")
SECRET = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|(?=[\w-]*\d)[A-Za-z0-9_\-]{20,}")


def load_builder():
    """주장을 쪼개는 규칙과 anchor 는 빌더의 것을 쓴다. 따로 만들면 같은 주장의 경로가 갈린다."""
    spec = importlib.util.spec_from_file_location("build_triggers", os.path.join(HERE, "build-triggers.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def plain(s):
    """표시용 한 줄 — 글머리·번호, 위키링크와 굵게 표식, 근거 괄호, 제목에 딸려 온 표 조각을 뗀다."""
    s = re.sub(r"^\s*(?:(?:[-*>]|\d+\.)\s+)+", "", s)
    s = re.sub(r"\s+—\s+\|.*$", "", s)
    s = re.sub(r"\(\s*(?:근거:?\s*)?\[\[[^)]*\)", "", s)
    s = re.sub(r"\[\[(?:[^\]|]+\|)?([^\]]+)\]\]", r"\1", s).replace("**", "")
    return re.sub(r"\s+", " ", s).strip(" -—:")


def make_item(bt, title, body, date="", tag="", when="", symptoms=(), names=(), cites=()):
    """검색 단위 하나. 낱말은 여기서 한 번만 나눠 둔다."""
    for key, text in FIELD.findall(body):
        if key == "언제":
            when = (when + " " + text).strip()
        else:
            symptoms = list(symptoms) + [q for _, q in QUOTED.findall(text)]
    strong = recall_text.stems(" ".join([title, when, *symptoms]))
    return {"t": plain(title), "d": date, "tag": tag,
            "sym": [s for s in symptoms if len(s) >= 8], "names": sorted(names), "cites": sorted(cites),
            "s": " ".join(sorted(strong)), "w": " ".join(sorted(recall_text.stems(bt._weak_text(body)) - strong))}


def name_words(bt, entities):
    """제품 이름과 한국어 표기. 주장 글에 이름이 없어도 "제품 + 증상" 으로 찾을 수 있게 한다."""
    out = set()
    for e in entities:
        e = bt.ENTITY_ALIAS.get(e, e)
        for text in (e, *bt.KO_SYNONYM.get(e, ())):
            out |= recall_text.stems(text)
    return out


def read_file(bt, path, sub):
    """파일 하나 → 저장해 둘 기록. 검색할 것이 없는 파일이면 None."""
    fm = bt.parse(path)
    if not fm or not fm.get("_title"):
        return None
    entities = bt._multi(fm.get("entities"))
    rec = {"key": fm.get("dedup_key", ""), "status": fm.get("status", ""), "over": bt._multi(fm.get("supersedes")), "sub": sub, "items": []}
    if sub in ("inbox", "drafts"):
        tag = {"decision": "결정", "fact": "사실"}.get(note_schema.note_type(fm), "")
        rec["items"].append([None, make_item(bt, fm["_title"], fm["_body"], fm.get("captured", ""), tag, fm.get("when", ""),
                                             note_schema.parse_list(fm.get("symptoms")), name_words(bt, entities))])
        return rec
    date = fm.get("updated", "")
    if sub == "conflicts":
        rec["sources"] = bt._multi(fm.get("sources"))
        rec["items"].append([None, make_item(bt, fm["_title"], fm["_body"], date, "", names=name_words(bt, entities))])
        return rec
    # 개념·주제 페이지의 entities 는 여러 제품의 모음이라, 주장에는 인용한 노트의 제품만 붙인다(assemble)
    names = name_words(bt, [fm.get("entity") or os.path.basename(path)[:-3]]) if sub == "entities" else set()
    lines = bt._body_lines(path)
    rest = "\n".join(lines)
    for u in bt.extract_units(lines):
        first, _, tail = u["range"].partition("\n")
        m = bt.BULLET_RE.match(first)
        body = ((m.group(2).strip(" —:") if m else "") + "\n" + tail).strip()
        cites = {c[:-3] if c.endswith(".md") else c for c in bt.CITE_RE.findall(u["range"])}
        rec["items"].append([u["anchor"], make_item(bt, u["t"], body, date, names=names, cites=cites)])
        rest = rest.replace(u["range"], "")
    # 주장이 되지 않은 글(정의 문단, 평문)도 찾히게 페이지 통째 항목을 둔다. 출처·History 절은 뺀다
    rest = re.sub(r"^## (?:연결|출처|History|관련|참고|근거)\b.*?(?=^## |\Z)", "", rest, flags=re.M | re.S)
    title = fm["_title"] + (" — " + fm["_blurb"][:110] if fm.get("_blurb") else "")
    rec["items"].append([None, make_item(bt, title, rest, date, names=names)])
    return rec


def cache_path():
    return os.path.join(tempfile.gettempdir(), f"llm-wiki-search-{oscompat.user_id()}-{hashlib.sha1(ROOT.encode()).hexdigest()[:10]}.json")


def load_records():
    """모든 노트와 페이지의 기록 {상대 경로: 기록}. 바뀐 파일만 다시 읽는다."""
    rules = hashlib.sha1()
    for name in ("recall_text.py", "build-triggers.py", "note_schema.py", os.path.basename(__file__)):
        with open(os.path.join(HERE, name), "rb") as f:
            rules.update(f.read())
    rules, old = rules.hexdigest(), {}
    try:
        with open(cache_path(), encoding="utf-8") as f:
            data = json.load(f)
        old = data["files"] if data["rules"] == rules else {}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    bt, files, changed = None, {}, False
    folders = {"inbox": os.path.join(ROOT, "raw", "inbox"), "drafts": os.path.join(ROOT, "drafts")}
    folders.update((sub, os.path.join(ROOT, "wiki", sub)) for sub in PAGE_DIRS)
    for sub, folder in folders.items():
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), "*.md"))):
            rel = oscompat.rel(path, ROOT)
            try:
                st = os.stat(path)
                stamp = [st.st_mtime_ns, st.st_size]
                if rel in old and old[rel][0] == stamp:
                    files[rel] = old[rel]
                    continue
                bt = bt or load_builder()
                files[rel], changed = [stamp, read_file(bt, path, sub)], True
            except (OSError, UnicodeDecodeError):      # 읽는 사이 옮겨졌거나 깨진 파일 하나가 검색을 막지 않게
                continue
    if changed or len(files) != len(old):
        try:
            tmp = f"{cache_path()}.{os.getpid()}"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as f:
                json.dump({"rules": rules, "files": files}, f, ensure_ascii=False, separators=(",", ":"))
            oscompat.replace(tmp, cache_path())
        except OSError:
            pass
    return {rel: rec for rel, (_, rec) in files.items() if rec}


def assemble(records):
    """기록 → 검색할 항목 목록. 파일 사이의 관계(인용·대체·모순)는 저장하지 않고 매번 여기서 푼다."""
    notes = {os.path.basename(p)[:-3]: r for p, r in records.items() if r["sub"] == "inbox"}
    gone = {k for r in records.values() if r["sub"] != "drafts" for k in r["over"] if k != r["key"]}
    disputed = {k for r in records.values() if r["sub"] == "conflicts" and r["status"] == "open" for k in r["sources"]}

    def contested(rec):
        return rec["status"] == "contested" or rec["key"] in disputed

    items = []
    for path, rec in records.items():
        if rec["status"] == "superseded" or rec["key"] and rec["key"] in gone:
            continue
        if rec["sub"] == "conflicts" and rec["status"] != "open":       # 풀린 모순은 이긴 쪽 페이지에 들어 있다
            continue
        if rec["sub"] in PAGE_DIRS and not READ_PAGES:
            continue
        for anchor, it in rec["items"]:
            it = dict(it, path=path + (f"#{anchor}" if anchor else ""), file=path, owner=[], draft=rec["sub"] == "drafts")
            cited = [notes[c] for c in it["cites"] if c in notes]
            words, names = set(it["s"].split()), set(it["names"])
            for n in cited:
                words |= set(n["items"][0][1]["s"].split())
                if not path.startswith("wiki/entities/"):
                    names |= set(n["items"][0][1]["names"])
            if cited:
                it["d"] = max(n["items"][0][1]["d"] for n in cited) or it["d"]
                it["sym"] = it["sym"] + [s for n in cited for s in n["items"][0][1]["sym"]]
            it["open"] = rec["sub"] == "conflicts" or contested(rec) or any(contested(n) for n in cited)
            it["strong"], it["weak"], it["names"] = words | names, set(it["w"].split()) - words - names, names
            items.append(it)
    # 노트는 그 노트를 인용한 주장으로 대신 보여 준다. 같은 말을 두 번 보여 주지 않고, 정리된 쪽을 읽게 한다
    by_note = {}
    for i, it in enumerate(items):
        if "#" in it["path"]:
            for c in it["cites"]:
                by_note.setdefault(f"raw/inbox/{c}.md", []).append(i)
    for it in items:
        it["owner"] = by_note.get(it["path"], [])
    return items


def search(items, query):
    """말 하나 → {항목 번호: 점수}. FLOOR 아래는 뺀다."""
    known = {n for it in items for n in it["names"] if "-" in n}
    low = unicodedata.normalize("NFC", query).lower()
    text = " ".join([query] + [n for n in known if n.replace("-", " ") in low])    # "claude code" 도 claude-code 로
    # 접두로 맞을 수 있는 낱말만 남긴다. 전체로 역색인을 만들면 부를 때마다 수백 ms 다
    asked = recall_text.stems(text)
    heads = {w[:2] for w in asked}
    post = {}
    for i, it in enumerate(items):
        for side, words in enumerate((it["strong"], it["weak"])):
            for w in words:
                if w[:2] in heads:
                    post.setdefault(w, [[], []])[side].append(i)
    hits, n_words = recall_text.match({"n": max(len(items), BASE_ITEMS), "post": dict(sorted(post.items()))}, text)
    scores = {i: sum(a * b for a, b in got.values()) for i, got in hits.items()}
    lone = {i for i, got in hits.items() if len(got) < 2 and n_words > 1}
    flat = re.sub(r"\s+", " ", low)
    for i, it in enumerate(items):
        if any(s in flat or (len(flat) >= 8 and flat in s) for s in (re.sub(r"\s+", " ", s.lower()) for s in it["sym"])):
            scores[i] = scores.get(i, 0) + SYMPTOM_BONUS
            lone.discard(i)
    # 긴 문장은 우연히 겹치는 양도 늘어 문턱을 올린다. 훅과 같은 식이다
    factor = max(1.0, n_words / 16) ** 0.6
    out = {}
    for i, s in scores.items():
        s /= factor
        if i in lone:
            s = min(s, STRONG - 0.1)        # 여러 말 가운데 하나만 맞았다. 드문 낱말이라도 약함이다
        if s < FLOOR:
            continue
        owners = items[i]["owner"]
        for k in [max(owners, key=lambda o: scores.get(o, 0))] if owners else [i]:
            out[k] = max(out.get(k, 0), s)
    return out


def pick(items, queries):
    """말마다 찾아 합친다 → [(항목, 점수)]. 말마다 강한 1위는 하나씩 자리를 준다. 점수는 후보도 낮추지 않은 값이다."""
    found = [search(items, q) for q in queries]
    total, best = {}, {}
    for i in {i for f in found for i in f}:
        got = sorted((f.get(i, 0) for f in found), reverse=True)
        best[i] = got[0]
        total[i] = (got[0] + EXTRA_QUERY * sum(got[1:])) * (DRAFT if items[i]["draft"] else 1)
    order = sorted(total, key=lambda i: (-total[i], items[i]["path"]))
    firsts = []
    for f in found:
        i = min((i for i in f if not items[i]["draft"]), key=lambda i: (-f[i], -total[i], items[i]["path"]), default=None)
        if i is not None and f[i] >= STRONG and i not in firsts:
            firsts.append(i)
    out, per_file = [], {}
    for i in firsts + [i for i in order if i not in firsts]:
        f = items[i]["file"]
        if len(out) >= TOP or per_file.get(f, 0) >= PER_FILE:
            continue
        per_file[f] = per_file.get(f, 0) + 1
        out.append(i)
    return [(items[i], best[i]) for i in sorted(out, key=order.index)]


def is_strong(result):
    """확인된 글이 강하게 맞았나. 후보는 세지 않는다."""
    return result[1] >= STRONG and not result[0]["draft"]


def cut(s, n):
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def render(queries, results):
    """출력 글. 결과 하나가 한 줄이다."""
    said = " / ".join(cut(re.sub(r"\s+", " ", q).strip(), 80) for q in queries)
    if not results:
        return (f"위키에 없음. 찾은 말: {said}\n말을 바꿔 한 번 더 찾는다(증상, 원인, 제품 이름, 영어 표현). "
                "그래도 없으면 없다고 밝히고 공식 문서를 보거나 작게 시험해 본다.")
    head = f"위키 {len(results)}건. 경로는 {oscompat.slash(ROOT)} 기준이고 `#` 앞이 파일이다. 과거 기록이니 1~3건을 열어 맞는지 보고 쓴다."
    if not any(map(is_strong, results)):
        head = f"확실히 맞는 것은 없다. 찾은 말: {said}\n낱말만 일부 겹쳤거나 확인 안 된 후보다. 맞는 것이 없으면 말을 바꿔 한 번 더 찾는다.\n" + head
    text = ""
    for width in WIDTHS:
        lines = [head]
        for n, (it, score) in enumerate(results, 1):
            marks = "".join(f"[{m}] " for m in (it["draft"] and "후보", it["open"] and "모순 미해결", score < STRONG and "약함", it["tag"]) if m)
            date = f" ({it['d'][:7]})" if it["d"] else ""
            lines.append(f"{n}. {marks}{cut(it['t'], width)}{date} {it['path']}")
        text = "\n".join(lines)
        if len(text) <= BUDGET:
            break
    return text


def write_log(queries, results):
    """한 줄 기록. 말에 섞인 메일 주소와 긴 식별자는 가린다."""
    try:
        said = SECRET.sub("<가림>", re.sub(r"\s+", " ", " / ".join(queries)).replace("|", "¦"))[:QUERY_LOG_MAX]
        sid = re.sub(r"[^0-9A-Za-z._-]", "-", os.environ.get("CLAUDE_CODE_SESSION_ID", ""))[:8] or "-"
        with open(LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] 검색 | sid={sid} | 말={len(queries)} 결과={len(results)} "
                    f"강함={sum(map(is_strong, results))} 후보={sum(it['draft'] for it, _ in results)} | {', '.join(it['path'] for it, _ in results) or '-'} | {said}\n")
    except (OSError, UnicodeError):
        pass


def main():
    ap = argparse.ArgumentParser(description="LLM Wiki 에서 주장을 찾는다. 이제 하려는 일, 쓰려는 방법, 틀리기 쉬운 점, 제품 이름을 말 4~5개로 나눠 주면 잘 찾는다.")
    ap.add_argument("query", nargs="+", metavar="말", help='예: "Stop 훅 등록" "훅이 도는 시점"')
    ap.add_argument("--no-log", action="store_true", help="기록하지 않는다(측정용)")
    ap.add_argument("--json", action="store_true", help="경로와 점수만 JSON 으로 낸다(측정용)")
    args = ap.parse_args()
    queries = [q for q in args.query if q.strip()]
    if not queries:
        ap.error("찾을 말이 비었다")
    results = pick(assemble(load_records()), queries)
    if args.json:
        print(json.dumps([{"path": it["path"], "score": round(s, 1), "cites": it["cites"]} for it, s in results], ensure_ascii=False))
    else:
        print(render(queries, results))
    if not args.no_log:
        write_log(queries, results)


if __name__ == "__main__":
    main()
