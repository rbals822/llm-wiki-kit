#!/usr/bin/env python3
"""
Role: Stop 훅 — 응답의 ```wiki-candidate 블록을 raw/inbox 노트로 옮기고 정본화를 백그라운드로 띄운다
Key Features: 마지막 응답만 훑음(AI 호출 없음), 관측 모델·버전 기록, 슬러그 중복 방지, 비밀값이 든 노트 거부, 정본화 분리 실행
Dependencies: note_writer.py(같은 폴더), scripts/ 의 kit_paths.py·privacy.py·canonicalize.py
Notes:
  - 매 턴 돈다. 블록이 없으면 바로 끝난다.
  - 0 이 아닌 종료 코드와 stdout 출력을 내지 않는다. Stop 훅의 출력은 턴 흐름에 끼어든다.
  - 제외 폴더의 세션과 작업 폴더를 모르는 세션은 저장하지 않는다.
  - Stop 시점에는 이번 턴의 글이 대화 기록에 아직 없다. 훅 입력의 last_assistant_message 를 읽는다.
"""
import datetime
import json
import os
import re
import subprocess
import sys

HOOKS = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
sys.path[:0] = [HOOKS, os.path.join(os.path.dirname(HOOKS), "scripts")]
import kit_paths  # noqa: E402
import oscompat  # noqa: E402

TAIL_BYTES = 400_000        # 긴 턴(도구 호출 다수)도 마지막 사용자 발화까지 닿도록 넉넉히
BLOCK_RE = re.compile(r"```wiki-candidate[ \t]*\n(.*?)\n```", re.S)
MAX_BLOCKS_PER_TURN = 3     # 남발을 막는다


def last_turn_assistant_text(transcript):
    """transcript 꼬리에서 마지막 사용자 발화 이후의 assistant 텍스트를 모은다.
    tool_result 는 type=user 로 기록되므로 실제 사용자 발화(문자열 content 또는 text 블록)만 경계로 본다."""
    try:
        size = os.path.getsize(transcript)
        with open(transcript, "rb") as f:
            f.seek(max(0, size - TAIL_BYTES))
            raw = f.read().decode("utf-8", errors="ignore")
    except Exception:
        return "", None, None
    lines = raw.splitlines()
    if size > TAIL_BYTES and lines:
        lines = lines[1:]   # 잘린 첫 줄 버림
    texts, model, version, stopped = [], None, None, False
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        typ = rec.get("type")
        msg = rec.get("message") or {}
        content = msg.get("content")
        if typ == "assistant" and not model:
            model = msg.get("model")     # 이전 턴이라도 세션 모델은 같다 — observed_with 용
            # 하네스 버전은 assistant 레코드 최상위 `version` — harness_version 용
            version = rec.get("version") if isinstance(rec.get("version"), str) else None
        if stopped:
            if model:
                break
            continue
        if typ == "user":
            if isinstance(content, str) or (isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in content)):
                stopped = True   # 실제 사용자 발화 — 텍스트 수집은 끝, 모델명만 더 찾는다
                if model:
                    break
            continue    # tool_result 뭉치 — 같은 턴
        if typ != "assistant" or not isinstance(content, list):
            continue
        t = "\n".join(b.get("text", "") for b in content
                      if isinstance(b, dict) and b.get("type") == "text")
        if t.strip():
            texts.append(t)
    return "\n".join(reversed(texts)), model, version


def parse_block(block):
    """`key: value` 헤더 + `---` + 본문. 필수: title·slug 와 kind·type 중 하나. 나머지는 write_note 기본값."""
    if "\n---\n" in block:
        head, body = block.split("\n---\n", 1)
    elif block.rstrip().endswith("\n---"):
        head, body = block.rstrip()[:-4], ""
    else:
        return None
    note = {"body": body.strip()}
    key = None
    for ln in head.splitlines():
        m = re.match(r"^\s*([a-z_]+)\s*:\s*(.*?)\s*$", ln)
        if not m:
            # 증상을 한 줄 목록이 아니라 YAML 여러 줄 목록으로 적은 것도 받는다 — 버리면 조용히 사라진다
            item = re.match(r"^\s*-\s+(.+?)\s*$", ln)
            if item and key == "symptoms":
                old = note.get(key)
                note[key] = (old if isinstance(old, list) else []) + [item.group(1).strip("\"'")]
            continue
        key = m.group(1)
        k, v = m.group(1), m.group(2)
        if k == "entities":
            note[k] = [e.strip() for e in v.strip("[]").split(",") if e.strip()]
        else:
            note[k] = v
    if not (note.get("title") and note.get("slug") and (note.get("kind") or note.get("type")) and note["body"]):
        return None
    return note


def slug_exists(inbox, slug):
    """날짜 무관 슬러그 중복 — 같은 턴이 두 번 Stop 을 맞거나 이미 인라인 저장된 경우 재기록 방지."""
    try:
        return any(n.endswith(f"-{slug}.md") for n in os.listdir(inbox))
    except Exception:
        return False


def slug_prefix_dup(mod, slug):
    """앞 40자가 같은 기존 dedup_key(정확일치 제외 — 그건 slug_exists 가 `dup` 으로 따로 센다).
    """
    try:
        key = mod.slug_prefix_hit(slug)
        return key if key and key != slug else None
    except Exception:
        return None


def spawn_canonicalize(paths):
    """정본화는 1분쯤 걸린다. 턴을 막지 않게 세션에서 떼어 띄운다. 결과는 .canonicalize.log 에 남는다."""
    script = os.path.join(kit_paths.KIT, "scripts", "canonicalize.py")
    with open(os.path.join(kit_paths.INBOX, ".hook.log"), "a", encoding="utf-8", newline="\n") as out:
        subprocess.Popen([sys.executable or "python3", script, *paths], cwd=kit_paths.WIKI, stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, **oscompat.detached())


def main():
    if os.environ.get("WIKI_AUTOCAPTURE") or not kit_paths.ready():
        return      # 정본화·야간이 띄운 자식이거나 아직 설정하지 않았다
    payload = json.load(sys.stdin)
    text = payload.get("last_assistant_message") or ""
    transcript = payload.get("transcript_path") or ""
    model = version = None
    if not text or "```wiki-candidate" in text:
        fallback, model, version = last_turn_assistant_text(transcript)
        text = text or fallback
    if "```wiki-candidate" not in text:
        return
    import note_writer as mod
    from privacy import SECRET
    session_id = payload.get("session_id", "unknown")
    cwd = payload.get("cwd") or ""
    if kit_paths.excluded(cwd):
        # 블록 내용도 폴더 이름도 남기지 않는다. 폴더 이름에 사람·주제가 드러난다
        mod.log(f"stop | 저장 안 함: 제외 폴더 | session={session_id}")
        return
    project = kit_paths.project_name(cwd)
    today = datetime.date.today().isoformat()
    written, skipped = [], []
    for block in BLOCK_RE.findall(text)[:MAX_BLOCKS_PER_TURN]:
        note = parse_block(block)
        if not note:
            skipped.append("parse-fail")
            continue
        slug = mod.SLUG_SAFE_RE.sub("-", note["slug"].strip()).strip("-")[:60]
        if SECRET.search(block):
            skipped.append("secret")
            continue
        if slug_exists(mod.INBOX, slug):
            skipped.append(f"dup:{slug}")
            continue
        prefix_hit = slug_prefix_dup(mod, slug)
        if prefix_hit:
            skipped.append(f"dup-prefix:{slug}~{prefix_hit}")
            continue
        note["slug"] = slug
        fname = mod.write_note(note, session_id, today, project, model, harness_version=version)
        if fname:
            written.append(fname)
    mod.log(f"stop | 저장 {len(written)}건 | session={session_id} project={project} | " + ", ".join(written + skipped))
    if written:
        spawn_canonicalize([os.path.join(mod.INBOX, f) for f in written])


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            with open(os.path.join(kit_paths.INBOX, ".hook.log"), "a", encoding="utf-8", newline="\n") as f:
                f.write(f"[stop-capture] {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {type(e).__name__}\n")
        except Exception:
            pass
    sys.exit(0)
