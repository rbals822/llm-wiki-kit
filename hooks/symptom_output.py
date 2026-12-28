#!/usr/bin/env python3
"""
Role: PostToolUse(Read|Bash) 훅 — recall 이 주입한 노트를 모델이 실제로 열어봤는지 기록하고, Bash 출력에 증상 문구가
  오류로 나왔으면 그 문구를 적어 둔 기록 1건을 띄운다
Key Features: 증상 문구 일치(세션당 항목 1회, 세션 예산 공유, 되풀이되는 문구는 기록만), Read 경로 + Bash 읽기명령(cat 등) 인자 경로,
  `경로#anchor` 주입 id 의 파일 단위 대조, 세션·경로당 1회 기록(via=read|bash)
Dependencies: python3(stdlib), raw/inbox/.recall-state/<session_id>.json (symptom_failure.py 와 공유),
  wiki/_generated/symptoms.json (scripts/build-triggers.py 산출)·symptom-mute.json (scripts/symptom-mute.py 산출),
  scripts/recall_text.py(문구가 있을 때만 불러온다)
Notes:
  - **읽힘 기록은 stdout 에 아무것도 내지 않는다.** 피드백 수집이 소환 비용을 늘리면 자기모순이다. 출력은 문구가 맞은 때뿐이다.
  - 문구 일치를 실패 훅이 아니라 여기에도 두는 이유: 파이프나 `;` 뒤 명령이 성공하면 오류가 나도 PostToolUse 로 온다.
    30일 동안 zsh 글롭 오류의 88%가 그랬다. 이미 모든 Bash 뒤에 도는 훅이라 프로세스가 늘지 않는다.
  - 입력은 `tool_response` 의 stdout·stderr(대화 기록의 toolUseResult 와 같은 모양)이고, 모델에게 가는 글은
    hookSpecificOutput.additionalContext 다(다른 PostToolUse:Bash 훅이 이 꼴로 넣은 기록 120건으로 확인). 모양이 다르면 침묵한다.
  - 출력에 문구가 없는 것이 거의 전부다. 그 경로에서는 색인을 읽고 글자를 찾는 것만 한다 — 판정 규칙은 있을 때만 불러온다.
  - 실패는 전부 조용히 삼키고 항상 exit 0 — Read 결과 반환을 절대 막지 않는다.
  - 읽힘 기록은 상태 파일이 없으면(=recall 미발화) stat 한 번으로 끝난다.
  - 상태 파일은 symptom_failure.py 와 함께 쓴다. 여기서 `read: [...]` 키를 추가로 쓴다 —
    같은 세션에서 같은 경로가 여러 번 읽혀도 로그를 한 번만 남기기 위한 것.
"""
import json
import os
import re
import sys
import time

KIT_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.dont_write_bytecode = True      # 플러그인 폴더에 .pyc 를 남기지 않는다
sys.path.append(KIT_SCRIPTS)
from kit_paths import WIKI  # noqa: E402
import oscompat  # noqa: E402
STATE_DIR = os.path.join(WIKI, "raw", "inbox", ".recall-state")
RECALL_LOG = os.path.join(WIKI, "raw", "inbox", ".recall.log")
SYMPTOMS = os.path.join(WIKI, "wiki", "_generated", "symptoms.json")
MUTE = os.path.join(WIKI, "wiki", "_generated", "symptom-mute.json")
# 세션 예산은 다른 훅과 같이 쓰고, 여유분은 실패 훅과 같은 값이다 — 성공으로 표시됐을 뿐 같은 오류 직후다
SESSION_BUDGET = 2000
FAILURE_RESERVE = 500

# 세션 id 를 그대로 파일명에 쓰면 경로 탈출이 가능하다. 훅 payload 는 신뢰 입력이 아니다
SID_SAFE_RE = re.compile(r"[^0-9A-Za-z._-]+")


def sid_path(sid):
    """세션 id → 상태 파일 경로. 정규화 후 빈 문자열이면 None(=처리 안 함)."""
    safe = SID_SAFE_RE.sub("-", sid).strip("-.")
    return os.path.join(STATE_DIR, safe + ".json") if safe else None


def to_wiki_rel(path):
    """절대·상대·`~`·심링크 경로를 wiki 폴더 기준 상대경로로 접는다.

    주입 목록(`injected`)은 triggers.json 의 `f` 값이라 wiki 기준 상대경로다.
    Read 가 주는 것은 절대경로(문서상 확인)지만, 심링크로 들어온 경로가 문자열로만
    다르면 대조가 통째로 실패하므로 양쪽 다 realpath 로 접은 뒤 비교한다.
    """
    if not path:
        return None
    p = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    root = os.path.realpath(WIKI)
    if p == root or not p.startswith(root + os.sep):
        return None            # wiki 밖 파일 — 주입 대상일 수 없다
    return oscompat.rel(p, root)


# 파일 내용을 '읽는' 명령만. grep·ls·find 는 경로를 다루지만 본문을 읽은 게 아니라 제외한다
READER_CMDS = {"cat", "head", "tail", "sed", "less", "more", "bat", "nl", "awk"}


def bash_read_paths(cmd, cwd):
    """Bash 명령에서 '읽기 명령의 인자로 온 .md 경로' 만 뽑는다.

    bypass 모드에선 시스템 프롬프트가 Read 대신 cat 을 권해, Read 만 보던 시절 기록은
    실제 열람의 ~1/8 이었다. 파이프·`&&` 로 이어진
    여러 명령을 각각 본다. 상대경로는 payload cwd 기준으로 푼다.
    """
    import shlex
    out = []
    for seg in re.split(r"\|\||&&|[|;\n]", cmd):
        try:
            toks = shlex.split(seg)
        except Exception:
            toks = seg.split()
        if not toks or os.path.basename(toks[0]) not in READER_CMDS:
            continue
        for t in toks[1:]:
            if t.startswith("-") or not t.endswith(".md"):
                continue
            p = os.path.expanduser(t)
            out.append(p if os.path.isabs(p) else os.path.join(cwd or WIKI, p))
    return out


def log(msg):
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(RECALL_LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


def load_state(state_file):
    """상태 파일 → dict. 없거나 깨졌으면 계약 기본값."""
    try:
        with open(state_file, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except Exception:
        pass
    return {"injected": [], "tokens": 0, "guided": False}


def save_state(state_file, st):
    """원자적 교체. 부르는 쪽이 저장 직전에 다시 읽어 제 칸만 얹은 것을 넘긴다."""
    st["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = state_file + f".tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, ensure_ascii=False)
    oscompat.replace(tmp, state_file)


def output_text(resp):
    """Bash 의 tool_response → 볼 글. 모르는 모양이면 빈 글(침묵)."""
    if isinstance(resp, str):
        return resp
    if not isinstance(resp, dict) or resp.get("isImage"):
        return ""
    return "\n".join(x for x in (resp.get("stdout"), resp.get("stderr")) if x and isinstance(x, str))


def recall_symptom(payload, sid, state_file):
    """출력에 증상 문구가 오류로 나왔으면 아직 안 띄운 것 1건을 띄운다."""
    text = output_text(payload.get("tool_response"))
    if not text:
        return
    with open(SYMPTOMS, encoding="utf-8") as f:
        items = [it for it in json.load(f)["items"] if it["s"] in text]
    if not items:
        return              # 거의 모든 호출이 여기서 끝난다
    import recall_text
    cmd = str((payload.get("tool_input") or {}).get("command") or "")
    hits = recall_text.symptom_match(items, cmd, recall_text.symptom_window(text))
    if not hits:
        return              # 글을 읽은 출력에 문구가 있을 뿐이다
    mute = recall_text.muted(MUTE)
    if all(it["s"] in mute for it in hits):
        log(f"문구침묵(되풀이) | {os.path.basename(hits[0]['p'])} | sid={sid[:8]}")
        return
    hits = [it for it in hits if it["s"] not in mute]
    st = load_state(state_file)
    seen, used = st.get("injected") or [], int(st.get("tokens") or 0)
    pick = next((it for it in hits if it["p"] not in seen), None)
    if pick is None:
        log(f"문구침묵(중복) 0/{len(hits)}후보 | via=ok | sid={sid[:8]} budget={used}")
        return
    ctx = recall_text.symptom_note(pick)
    cost = len(ctx) // 2
    if used + cost > SESSION_BUDGET + FAILURE_RESERVE:
        log(f"문구침묵(예산) 0/{len(hits)}후보 | via=ok | sid={sid[:8]} budget={used}+{cost}")
        return
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse", "additionalContext": ctx}}, ensure_ascii=False))
    st = load_state(state_file)         # 그사이 다른 훅이 쓴 것을 덮지 않게 다시 읽는다
    st["injected"] = (st.get("injected") or []) + [pick["p"]]
    st["tokens"] = int(st.get("tokens") or 0) + cost
    save_state(state_file, st)
    log(f"문구주입 1/{len(hits)}후보 | via=ok | {os.path.basename(pick['p'])} | sid={sid[:8]} budget={st['tokens']}")


def main():
    # 무인 헤드리스 자식(정본화·야간·캡처 판정)에서는 소환하지 않는다 — 캡처 훅과 같은 재귀 가드.
    # 정본화 세션은 프롬프트에 엔티티명이 대량으로 들어가 색인 전체가 매칭돼 예산만 태운다.
    if os.environ.get("WIKI_AUTOCAPTURE"):
        return
    raw = sys.stdin.read()
    if not raw:
        return
    payload = json.loads(raw)
    sid = (payload.get("session_id") or "").strip()
    state_file = sid_path(sid) if sid else None
    if not state_file:
        return
    try:
        record_reads(payload, sid, state_file)
    except Exception:
        pass                # 기록이 실패해도 문구는 본다
    if payload.get("tool_name") in ("Bash", "PowerShell"):
        recall_symptom(payload, sid, state_file)


def record_reads(payload, sid, state_file):
    """주입한 항목의 파일을 이번 호출이 열었으면 세션·경로당 1회 기록한다. 출력은 없다."""
    # recall 이 이 세션에서 한 번도 발화하지 않았으면 여기서 끝난다.
    # Bash 는 Read 보다 훨씬 잦으므로 명령 파싱보다 이 stat 을 먼저 한다
    if not os.path.exists(state_file):
        return
    tin = payload.get("tool_input") or {}

    if tin.get("file_path"):
        paths, via = [tin["file_path"]], "read"
    else:
        paths, via = bash_read_paths(tin.get("command") or "", payload.get("cwd") or ""), "bash"
    if not paths:
        return

    with open(state_file, encoding="utf-8") as f:
        state = json.load(f)
    injected = state.get("injected") or []
    if not injected:
        return

    # 주입 id 는 `경로` 또는 `경로#anchor`(주장 단위). 읽힘은 파일 단위라 anchor 를 떼고 대조한다.
    # 주입 경로도 같은 규칙으로 접어서 비교 — 한쪽만 정규화하면 심링크 세션에서 전부 미스
    inj_map = {}
    for i in injected:
        f_part = i.split("#", 1)[0]
        k = to_wiki_rel(os.path.join(WIKI, f_part)) or f_part
        inj_map.setdefault(k, f_part)

    already = state.get("read") or []
    hits = []
    for fp in paths:
        rel = to_wiki_rel(fp)
        # 같은 세션·같은 경로는 1회만 — 읽힘률 분모/분자가 턴수에 오염되면 안 된다
        if rel and rel in inj_map and rel not in already and rel not in hits:
            hits.append(rel)
    if not hits:
        return

    # 저장 직전 재로드 → 내 필드만 얹기 (상태 파일 계약). 그 사이 프롬프트 훅이 쓴 injected 보존
    state = load_state(state_file)
    state["read"] = (state.get("read") or []) + [h for h in hits if h not in (state.get("read") or [])]
    save_state(state_file, state)

    for rel in hits:
        log(f"읽힘 | sid={sid[:8]} | {inj_map[rel]} | via={via}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass    # Read 결과 반환을 막지 않는다
    sys.exit(0)
