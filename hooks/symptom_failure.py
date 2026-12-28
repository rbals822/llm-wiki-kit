#!/usr/bin/env python3
"""
Role: PostToolUseFailure(Bash) 훅 — 명령이 실패한 직후, 출력에 증상 문구가 오류로 나왔으면 그 문구를 적어 둔 LLM Wiki 기록 1건을 띄운다
Key Features: 증상 문구 일치(제품 이름 불필요), 되풀이되는 문구는 기록만 남김, 세션 상태파일 공유(중복억제·예산 + 실패 전용 여유분)
Dependencies: python3(stdlib), wiki/_generated/symptoms.json (scripts/build-triggers.py 산출)·symptom-mute.json (scripts/symptom-mute.py 산출),
              scripts/recall_text.py(문구가 오류로 나온 자리인지 판정 — 문구가 있을 때만 불러온다),
              raw/inbox/.recall-state/<sid>.json (symptom_output.py 와 공유)
Notes:
  - 이벤트 사실(Claude Code 2.1.299 에서 확인): Bash 가 비0 exit 로 '에러'가 되면 tool.call 이
    throw 하고 PostToolUse 대신 PostToolUseFailure 가 뜬다. 입력은 tool_name·tool_input·tool_use_id·
    error·is_interrupt·duration_ms. error 첫 줄이 `Exit code N`, 이어서 stdout/stderr 가 섞인 출력
    (길면 가운데 잘림). grep exit 1 처럼 명령 의미상 에러가 아닌 비0 은 실패로 안 친다(CC 내부 해석기).
    출력 hookSpecificOutput.additionalContext 가 에러 옆에 모델 컨텍스트로 들어간다.
    출처: https://code.claude.com/docs/en/hooks §PostToolUseFailure + 설치 바이너리 스키마.
  - 성공한 명령에는 이 이벤트가 아예 안 뜬다 → 상시 비용 0. 훅 매처를 "Bash" 로 걸어
    다른 툴 실패에도 프로세스가 안 뜨게 한다. 성공으로 표시된 출력의 문구는 symptom_output.py 가 본다.
  - 실제로 겪은 오류 글자와 똑같은 것이라 제품 이름 조건이 필요 없다 — zsh 글롭 오류가 난 명령에 "zsh" 는 없다.
  - 차단하지 않는다(decision 안 냄). 실패는 전부 조용히 삼키고 exit 0. 매칭 0건이면 stdout 비움.
  - 훅끼리 import 하지 않는다 — 상태 파일 함수는 의도적 복제다.
"""
import json, os, re, sys, datetime, hashlib

KIT_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.dont_write_bytecode = True      # 플러그인 폴더에 .pyc 를 남기지 않는다
sys.path.append(KIT_SCRIPTS)
from kit_paths import WIKI  # noqa: E402
import oscompat  # noqa: E402
SYMPTOMS = os.path.join(WIKI, "wiki/_generated/symptoms.json")
MUTE = os.path.join(WIKI, "wiki/_generated/symptom-mute.json")
RECALL_LOG = os.path.join(WIKI, "raw/inbox/.recall.log")
STATE_DIR = os.path.join(WIKI, "raw/inbox/.recall-state")

SESSION_BUDGET = 2000   # 세션 누적 주입 토큰 상한. 프롬프트·툴 훅과 공유
# 실패 채널만 공유 예산을 이만큼 넘겨 쓸 수 있다. 실패 직후가 가장 강한 소환 신호인데, 긴 세션은 프롬프트·툴
# 주입으로 2K 를 먼저 다 써서 실패 소환이 늘 `실패침묵(예산)` 으로 끝났다.
# 실패는 드물고 1회 주입이 ~200토큰이라 여유분 500 이면 2~3회까지 들어간다. 다른 훅은 2K 에서 계속 멈춘다.
FAILURE_RESERVE = 500


def log(msg):
    """발화·침묵 기록. 문구가 없는 실패는 남기지 않는다."""
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(RECALL_LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


def sid_of(payload):
    """상태 파일 키 → (sid, fallback여부). symptom_output.py 와 같은 규칙이다."""
    sid = str(payload.get("session_id") or "").strip()
    if sid:
        return re.sub(r"[^0-9A-Za-z._-]", "-", sid), False
    h = hashlib.sha1((payload.get("cwd") or "").encode("utf-8")).hexdigest()[:12]
    return h, True


def state_path(sid):
    return os.path.join(STATE_DIR, sid + ".json")


def load_state(sid):
    """상태 로드. 없거나 깨졌으면 계약 기본값 — 모르는 키는 dict 통째로 들고 와 보존한다."""
    try:
        with open(state_path(sid), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            if not isinstance(st.get("injected"), list):
                st["injected"] = []
            if not isinstance(st.get("tokens"), int):
                st["tokens"] = 0
            return st
    except Exception:
        pass
    return {"injected": [], "tokens": 0, "guided": False}


def commit_state(sid, picked, cost):
    """저장 직전 재로드 → injected·tokens 만 얹기 → 원자적 교체. 새 tokens 누계(실패면 None)."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        st = load_state(sid)
        st["injected"].extend(picked)
        st["tokens"] = int(st.get("tokens") or 0) + cost
        st["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
        tmp = state_path(sid) + f".tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(st, f, ensure_ascii=False)
        oscompat.replace(tmp, state_path(sid))
        return st["tokens"]
    except Exception:
        return None


def symptom_recall(payload, cmd, err):
    """실패 출력에 증상 문구가 오류로 나왔으면 아직 안 띄운 것 1건을 띄운다."""
    with open(SYMPTOMS, encoding="utf-8") as f:
        items = [it for it in json.load(f)["items"] if it["s"] in err]
    if not items:
        return
    import recall_text
    hits = recall_text.symptom_match(items, cmd, recall_text.symptom_window(err))
    if not hits:
        return
    sid, fb = sid_of(payload)
    tag = f"sid={'fallback:' if fb else ''}{sid[:8]}"
    mute = recall_text.muted(MUTE)
    if all(it["s"] in mute for it in hits):
        log(f"문구침묵(되풀이) | {os.path.basename(hits[0]['p'])} | {tag}")
        return
    hits = [it for it in hits if it["s"] not in mute]
    st = load_state(sid)
    seen, used = set(st.get("injected") or []), int(st.get("tokens") or 0)
    pick = next((it for it in hits if it["p"] not in seen), None)
    if pick is None:
        log(f"문구침묵(중복) 0/{len(hits)}후보 | via=fail | {tag} budget={used}")
        return
    ctx = recall_text.symptom_note(pick)
    cost = len(ctx) // 2
    if used + cost > SESSION_BUDGET + FAILURE_RESERVE:
        log(f"문구침묵(예산) 0/{len(hits)}후보 | via=fail | {tag} budget={used}+{cost}")
        return
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUseFailure", "additionalContext": ctx}}, ensure_ascii=False))
    total = commit_state(sid, [pick["p"]], cost)
    log(f"문구주입 1/{len(hits)}후보 | via=fail | {os.path.basename(pick['p'])} | {tag} budget={total}")


def main():
    # 무인 헤드리스 자식(정본화·야간·캡처 판정)에서는 소환하지 않는다 — 다른 recall 훅과 같은 재귀 가드
    if os.environ.get("WIKI_AUTOCAPTURE"):
        return
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    # 이 훅은 실패 이벤트 전용. 성공 페이로드·다른 툴·사용자 중단은 여기서 끝 — stat 이전 종료
    if payload.get("hook_event_name") != "PostToolUseFailure" or payload.get("tool_name") not in ("Bash", "PowerShell"):
        return
    if payload.get("is_interrupt"):
        return
    err = str(payload.get("error") or "")
    cmd = str((payload.get("tool_input") or {}).get("command") or "").strip()
    if not err.strip() or len(cmd) < 3:
        return
    symptom_recall(payload, cmd, err)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass    # 실패 처리 흐름을 절대 막지 않는다
    sys.exit(0)
