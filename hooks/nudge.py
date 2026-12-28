#!/usr/bin/env python3
"""
Role: PreToolUse(*)·Stop·SubagentStart(Explore|Plan) 훅 — 아직 LLM Wiki 를 안 찾은 세션에 한 번 알린다
Key Features: 한 사용자 말의 다섯 번째 도구 또는 판단이 든 답에서 세션당 한 번 알림, 찾은 기록 없는 계획 한 번 되돌리기, 서브에이전트에 찾는 명령 한 줄, 오래된 상태 파일 청소
Dependencies: python3(stdlib), scripts/kit_paths.py, raw/inbox/.search.log(scripts/wiki-search.py 가 쓰는 찾은 기록),
  raw/inbox/.recall-state/<세션>.find.json(이 훅만 쓴다)
Notes:
  - **확실하지 않으면 통과시킨다.** 모든 세션의 모든 도구에 걸리므로 잘못 막으면 다른 일이 멈춘다. 예외는 모두 삼키고 종료 코드는 늘 0 이다.
    막거나 되돌리는 것은 "이미 했다"를 상태 파일에 적은 뒤에만 한다. 적지 못하면 끝없이 막게 되므로 통과시킨다.
  - 무인 실행에서는 아무것도 하지 않는다. claude -p 가 JSON 을 내는 작업에서 한 번 되돌리면 결과물이 바뀐다. 사람이 있다고
    아는 진입점(kit_paths.ATTENDED)일 때만 움직인다.
  - 도구 여러 개가 함께 불리면 이 훅도 함께 돈다. 상태 파일을 잠근 채 읽고 고치므로 알림은 하나만 나간다. 잠금을 0.5초 안에 못 얻으면 통과한다.
  - 세는 단위는 훅 입력의 `prompt_id`(사용자 말 하나)다. 서브에이전트의 도구(`agent_id` 가 있다)는 세지 않는다.
  - hooks.json 의 매처는 `*` 하나로 둔다. 매처에 ExitPlanMode 라는 이름을 적으면 /plan 의 동작이 바뀐다(공식 훅 문서).
  - 공식 문서: https://code.claude.com/docs/en/hooks
"""
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True      # 플러그인 폴더에 .pyc 를 남기지 않는다
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import kit_paths  # noqa: E402
import oscompat  # noqa: E402
from kit_paths import INBOX  # noqa: E402

STATE_DIR = os.path.join(INBOX, ".recall-state")
SEARCH_LOG = os.path.join(INBOX, ".search.log")
RECALL_LOG = os.path.join(INBOX, ".recall.log")

TOOLS = 5
MIN_NOTES = 10                          # 노트가 이보다 적으면 찾아도 나올 것이 없어 알리지 않는다
LOG_TAIL = 512 * 1024
LOCK_TRIES = 25                         # 0.02초씩
STATE_DAYS, FIND_DAYS, GC_MAX = 7, 30, 20

FIND_CMD = re.compile(r"\bwiki['\"]? find\b|wiki-search\.py")
HOW = '`' + kit_paths.wiki_cmd() + ' find "이제 하려는 일" "쓰려는 방법이나 명령" "여기서 틀리기 쉬운 점" "제품 이름과 영어 표현"`'


# ───────────── 상태와 기록 ─────────────

def state_file(payload):
    """세션의 상태 파일 경로. 세션 id 가 없으면 None. 훅 입력은 믿을 수 있는 값이 아니라 경로에 못 쓰는 글자를 바꾼다."""
    sid = re.sub(r"[^0-9A-Za-z._-]", "-", str(payload.get("session_id") or "")).strip("-.")
    return os.path.join(STATE_DIR, sid + ".find.json") if sid else None


def peek(path):
    """잠그지 않고 읽은 상태. 없거나 쓰는 중이면 빈 것."""
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def update(path, change):
    """상태를 잠근 채 change(상태) 를 부르고, 참을 돌려주면 저장까지 끝난 뒤 그 값을 준다. 잠그거나 저장하지 못하면 None."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | oscompat.BINARY, 0o644)
    try:
        for _ in range(LOCK_TRIES):
            if oscompat.try_lock(fd):
                break
            time.sleep(0.02)
        else:
            return None
        raw = os.read(fd, 1 << 20)
        st = json.loads(raw) if raw else {}     # 깨졌으면 예외로 끝나 통과한다. 새로 시작하면 이미 알린 세션에 또 알린다
        got = change(st)
        if got:
            data = json.dumps(st, ensure_ascii=False).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, data)                  # 먼저 쓰고 자른다. 도중에 죽어도 빈 파일(=새 세션)로 보이지 않는다
            os.ftruncate(fd, len(data))
            if not raw:
                clean()
        return got
    finally:
        oscompat.unlock_close(fd)


def clean():
    """오래된 상태 파일을 지나가며 지운다. 다른 위키 훅이 만든 것까지 맡는다(따로 도는 청소가 없다)."""
    now, n = time.time(), 0
    for e in os.scandir(STATE_DIR):
        if n >= GC_MAX:
            break
        days = FIND_DAYS if e.name.endswith(".find.json") else STATE_DAYS if e.name.endswith(".json") else None
        try:
            if days and now - e.stat().st_mtime > days * 86400:
                os.remove(e.path)
                n += 1
        except OSError:
            pass


def log(payload, msg):
    """소환 기록에 한 줄. 형식은 다른 스크립트가 읽는다: `[시각] <종류> | <내용> | sid=<앞 8자>`"""
    try:
        with open(RECALL_LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg} | sid={str(payload.get('session_id'))[:8]}\n")
    except OSError:
        pass


def searched(payload):
    """찾은 기록에 이 세션이 있는가."""
    try:
        with open(SEARCH_LOG, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - LOG_TAIL))
            return f"검색 | sid={str(payload.get('session_id'))[:8]} |".encode("utf-8") in f.read()
    except FileNotFoundError:
        return False


# ───────────── 누구에게 ─────────────

def enough_notes():
    """찾아볼 만큼 쌓였나."""
    n = 0
    for e in os.scandir(INBOX):
        n += e.name.endswith(".md")
        if n >= MIN_NOTES:
            return True
    return False


def nudge_ok(payload, st):
    """이 세션에 찾으라고 알려도 되는가. 찾은 기록이 있으면 상태에 적어 다음부터 빨리 끝낸다."""
    if st.get("found") or kit_paths.excluded(payload.get("cwd")) or not enough_notes():
        return False
    if searched(payload):
        st["found"] = True
        return False
    return True


# ───────────── 판단이 든 답 ─────────────

CODE = re.compile(r"```.*?(?:```|\Z)", re.S)
ADVICE = re.compile(r"권장|추천(?!인)|권합니다|권해|(?:편이|쪽이|것이|게) (?:더 )?(?:낫|좋|맞|안전)")
CAUSE = re.compile(r"원인|이유는|때문(?:입니다|이다)|[어아여져려쳐켜워와돼해라]서입니다")
# 받침이 ㅆ 인 글자(했·냈·뺐…)로 끝난 말은 이미 한 일이다. 있·겠·였은 지금 상태나 앞으로 할 일이라 뺀다
PAST = "".join(chr(c) for c in range(0xAC00 + 20, 0xD7A4, 28) if chr(c) not in "있겠였")
DONE = re.compile(f"[{PAST}](?:습니다|고[ ,]|다[.])|고 있습니다|(?:진행|대기|기다리는|작업) 중")
JUDGE_CHARS = 500


def is_judgment(text):
    """방법을 권하거나 원인을 짚은 답인가. 한 일을 알리는 보고와 글 요약은 아니다.

    낱말 하나가 아니라 셋을 함께 본다: 코드 블록을 뺀 길이, 권하거나 원인을 말하는 표현, 첫 문장이 보고가 아닐 것.
    """
    body = CODE.sub("", text).strip()
    if len(body) < JUDGE_CHARS or not (ADVICE.search(body) or CAUSE.search(body)):
        return False
    first = body.split("\n", 1)[0]
    return not (first.startswith("#") and "요약" in first) and not DONE.search(re.split(r"(?<=[.?!]) ", first)[0])


# ───────────── 훅 종류별 ─────────────

def on_tool(payload):
    """PreToolUse: 찾았는지 적기 → 계획 되돌리기 → 다섯 번째 도구."""
    path, tool = state_file(payload), payload.get("tool_name")
    if not path:
        return None
    st = peek(path)
    cmd = str((payload.get("tool_input") or {}).get("command") or "") if tool in ("Bash", "PowerShell") else ""
    if FIND_CMD.search(cmd):
        if not st.get("found"):
            update(path, lambda s: s.update(found=True) or True)
        return None
    if st.get("found") or payload.get("agent_id"):
        return None
    if tool == "ExitPlanMode":
        def plan(s):
            if s.get("plan") or not nudge_ok(payload, s):
                return bool(s.get("found"))
            s["plan"], s["nudged"] = True, s.get("nudged") or "계획"
            return "계획"
        if st.get("plan") or update(path, plan) != "계획":
            return None
        log(payload, "찾기알림 | 이유=계획")
        return deny(f"이 세션은 아직 LLM Wiki 를 찾지 않았다. 계획을 내기 전에 {HOW} 로 찾고, 맞는 노트 1~3건을 열어 읽는다. "
                    "고칠 것이 있으면 계획에 반영하고, 계획 첫 줄에 「찾아봄: 쓴 말 → 근거 노트」(없으면 「→ 없음」)를 적어 다시 낸다. 되돌리는 것은 이번 한 번뿐이다.")
    turn = payload.get("prompt_id")
    if st.get("nudged") or not turn:
        return None

    def count(s):
        if s.get("nudged") or s.get("found"):
            return False
        s["n"] = s.get("n", 0) + 1 if s.get("turn") == turn else 1
        s["turn"] = turn
        if s["n"] < TOOLS or not nudge_ok(payload, s):
            return True
        s["nudged"] = f"도구{TOOLS}"
        return "알림"
    if update(path, count) != "알림":
        return None
    log(payload, f"찾기알림 | 이유=도구{TOOLS}")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": (
        f"[LLM Wiki] 이 세션은 아직 위키를 찾지 않았다. 다음 행동으로 {HOW} 를 돌리고, 맞는 노트 1~3건을 열어 읽은 뒤 이어 간다. "
        "방금 끝난 일이 아니라 이제 할 일로 쓴다. 커밋이나 단순 확인처럼 판단할 것이 없는 일이면 그냥 이어 간다. 이 알림은 세션에 한 번뿐이다.")}}


def deny(why):
    """PreToolUse 의 막기. 이유는 모델에게 간다."""
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}


def on_stop(payload):
    """Stop: 판단이 든 답을 찾지 않고 끝내려 하면 한 번 되돌린다."""
    path = state_file(payload)
    # 뒤에서 도는 일이 있으면 끝내는 것이 아니라 기다리는 중이다. 다른 Stop 훅이 이미 되돌린 답도 건드리지 않는다
    if not path or payload.get("stop_hook_active") or payload.get("agent_id") or payload.get("background_tasks"):
        return None
    if not is_judgment(str(payload.get("last_assistant_message") or "")):
        return None

    def end(s):
        if s.get("nudged") or not nudge_ok(payload, s):
            return bool(s.get("found"))
        s["nudged"] = "답끝"
        return "알림"
    st = peek(path)
    if st.get("found") or st.get("nudged") or update(path, end) != "알림":
        return None
    log(payload, "찾기알림 | 이유=답끝")
    after = ("답이 바뀌면 바뀐 부분만 고쳐 말하고, 바뀔 것이 없으면 앞 답을 되풀이하지 말고 「찾아봄: 쓴 말 → 근거 노트」(없으면 「→ 없음」) 한 줄만 적는다.")
    return {"decision": "block", "reason": (
        f"이 세션은 아직 LLM Wiki 를 찾지 않았는데 판단이 든 답을 끝내려 한다. {HOW} 로 한 번 찾고, 맞는 노트가 있으면 열어 읽는다. {after} "
        "앞 답의 wiki-candidate 블록은 이미 저장됐으니 다시 쓰지 않는다. 되돌리는 것은 세션에 이번 한 번뿐이다.")}


def on_subagent(payload):
    """SubagentStart: Explore·Plan 은 CLAUDE.md 없이 시작하므로 찾는 명령을 알려 준다."""
    if payload.get("agent_type") not in ("Explore", "Plan") or kit_paths.excluded(payload.get("cwd")):
        return None
    return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": (
        f"지난 작업에서 확인한 도구 함정과 판단 기준은 LLM Wiki 에 있다. 맡은 일이 그것과 관련 있으면 {HOW} 로 찾는다.")}}


def main():
    if not kit_paths.attended() or not kit_paths.ready():
        return
    payload = json.load(sys.stdin)
    run = {"PreToolUse": on_tool, "Stop": on_stop, "SubagentStart": on_subagent}.get(payload.get("hook_event_name"))
    out = run(payload) if run else None
    if out:
        print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass        # 고장난 알림이 도구와 답을 막으면 안 된다
    sys.exit(0)
