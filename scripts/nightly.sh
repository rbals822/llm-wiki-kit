#!/bin/bash
#
# Role: 정해 둔 시각에 혼자 도는 야간 정리. 남은 pending 승격 → 모순 해소 → 색인 재빌드 → 점검 → 커밋 → 리포트까지 사람 없이 끝낸다.
#       밤 읽기를 켰으면 그 앞에서 그날의 대화를 읽어 후보를 남기고(night-read.py) 다시 나온 후보를 올린다(draft-promote.py).
#       색인·점검·커밋은 매일, AI(승격·모순·리포트)는 일요일, 주간 점검이 7일 넘게 밀린 날, pending 이 남은 날만 부른다.
# Key Features: 락(30분 지나면 묵은 것으로 봄), 헤드리스 claude(30분 상한, 실패하면 5분 뒤 한 번 더), 결과 사전 계산, 되풀이된 오류 집계,
#               점검이 막히거나 인용·주장이 사라지면 이번 실행의 변경만 되돌리기, JSONL 실행 기록, --dry-run / --skip-headless
# Dependencies: claude CLI, python3, git, 같은 폴더의 nightly-prompt.md 와 스크립트들, kit_paths.py(위키 폴더와 설정)
# Notes:
#   - 켜고 끄는 것은 `wiki nightly on --at 22:00 | off | status` 다. 예약은 launchd 가 맡는다(맥 전용).
#   - 무인 경로다. 어디에도 묻는 자리가 없다. 답할 사람이 없어 끝없이 기다리게 된다.
#   - 프롬프트는 stdin 으로 넣는다. `--allowedTools` 가 가변 인자라 뒤의 프롬프트를 삼킨다.
#   - 헤드리스는 믿을 수 없는 노트를 사람 없이 읽는다. `--tools` 로 5개만 열고 쓰기는 wiki/ 와 inbox 노트로 좁힌다.
#     Bash 가 없으므로 모델에게 필요한 명령 결과는 build_prompt 가 미리 계산해 프롬프트에 넣는다.
#   - `--restricted` 는 프로젝트 CLAUDE.md 를 싣지 않으므로 규약은 `--append-system-prompt-file` 로 싣는다.
#   - `WIKI_AUTOCAPTURE=1` 은 이 도구의 훅이 헤드리스 자식에서 다시 도는 것을 막는다.
#   - 롤백은 헤드리스가 실제로 돈 실행에서만, 그것도 헤드리스 뒤에 바뀐 파일만 되돌린다. 사람이 고치던 파일을 지우지 않는다.
#   - 밤 읽기와 후보 올리기는 야간 락을 잡기 전에 한다. 락을 쥐고 읽으면 그 사이의 정본화가 모두 밀린다.
#   - 기록: raw/inbox/.nightly.log(JSONL), .night.log, .nightly.out

set -uo pipefail

# launchd 는 로그인 셸 PATH 를 물려주지 않는다 — claude·python3·git 을 명시 경로로 잡는다
export PATH="${PATH:+$PATH:}$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1        # 플러그인 폴더에 아무것도 남기지 않는다
WIKI="$(python3 "$SCRIPT_DIR/kit_paths.py" wiki)"
[ -d "$WIKI/raw/inbox" ] || { echo "위키 폴더가 없다: $WIKI" >&2; exit 1; }
cd "$WIKI" || exit 1

LOCK="$WIKI/raw/inbox/.nightly.lock"
LOG="$WIKI/raw/inbox/.nightly.log"
PROMPT="$SCRIPT_DIR/nightly-prompt.md"
MODEL="sonnet"
EFFORT="high"            # 비워 두면 사용자 기본값을 따라가 실행마다 달라진다
TOOLS="Read,Edit,Write,Glob,Grep"
ALLOWED_TOOLS="Read,Glob,Grep,Edit(/wiki/**),Edit(/raw/inbox/*.md)"
# 리포트를 _generated/ 에 쓰므로 폴더째 막지 못하고, 스크립트만 써야 하는 두 파일을 막는다.
DISALLOWED_TOOLS="Edit(/wiki/_generated/triggers.json),Edit(/wiki/_generated/symptoms.json)"
HEADLESS_TIMEOUT=1800
GIT_TIMEOUT=300          # pull·push 하나의 상한(초). 네트워크가 멈춰도 락을 쥔 채 서 있지 않게
PRE_TIMEOUT=120          # 사전 계산 하나의 상한(초). ingest-plan 이 pending 427건에서 7초였다
PRE_MAX_BYTES=60000      # 사전 계산 하나가 프롬프트에 차지할 상한. ingest-plan 두 배치가 약 23KB 다
REPEAT_TIMEOUT="${WIKI_NIGHTLY_REPEAT_TIMEOUT:-180}"     # 7일치 기록이 3초였다. 기록이 몇 배로 늘어도 남는 값
LOCK_STALE_SEC=1800
NIGHT_READ="${WIKI_NIGHT_READ:-$(python3 "$SCRIPT_DIR/kit_paths.py" get night_read)}"     # 밤 읽기와 후보 올리기. 설정(wiki night-read on|off)을 따른다
NIGHT_SESSIONS="${WIKI_NIGHT_SESSIONS:-15}"    # 하룻밤에 읽을 세션 수
NIGHT_TIMEOUT="${WIKI_NIGHT_TIMEOUT:-1800}"    # 읽기는 스스로 1500초에 새 호출을 멈춘다
PROMOTE_TIMEOUT=1500                           # 900초에 새 정본화를 멈추고 마지막 하나가 480초까지 간다
# 헤드리스 실패 시 1회 재시도 전 대기(초). 기기 wake 직후 DNS·네트워크가 돌아오는 시간
HEADLESS_RETRY_WAIT="${WIKI_NIGHTLY_RETRY_WAIT:-300}"
# 테스트 seam — 가짜 바이너리로 재시도 경로를 검증할 때만 바꾼다. 기본은 실제 claude
CLAUDE_BIN="${WIKI_NIGHTLY_CLAUDE_BIN:-claude}"

# caffeinate 는 맥에만 있다. 없으면 그냥 실행한다
awake() { if command -v caffeinate >/dev/null 2>&1; then caffeinate -i "$@"; else "$@"; fi; }
AWAKE=(); command -v caffeinate >/dev/null 2>&1 && AWAKE=(caffeinate -i)

DRY_RUN=0        # 커밋 생략. 헤드리스·후처리는 실행
SKIP_HEADLESS=0  # 테스트 전용 — 헤드리스 단계만 건너뛴다 (30분·비용 회피). 롤백도 함께 꺼진다
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --skip-headless) SKIP_HEADLESS=1 ;;
    -h|--help) sed -n '1,25p' "$0"; exit 0 ;;
    *) echo "알 수 없는 옵션: $arg" >&2; exit 2 ;;
  esac
done

RUN_ID="$(python3 -c 'import uuid;print(uuid.uuid4().hex[:8])' 2>/dev/null || echo "$$")"
STARTED="$(date -Iseconds)"
TODAY="$(date +%F)"
WEEKDAY="${WIKI_NIGHTLY_WEEKDAY:-$(date +%u)}"   # 1=월 … 7=일. 테스트가 요일을 정할 수 있게 덮어쓴다
TMPDIR_RUN="$(mktemp -d "${TMPDIR:-/tmp}/wiki-nightly.XXXXXX")"

# ---------- 로그 ----------

# JSONL 한 줄. 인자는 key=value 나열. 값 이스케이프는 python3 이 한다 (bash 문자열 조립은 따옴표에서 깨진다)
jlog() {
  python3 - "$@" <<'PY' >> "$LOG" 2>/dev/null
import json, sys
# 16진수 칸은 글자로 고정한다. 해시 165e542 는 지수 표기로 읽혀 Infinity 가 되고, 숫자뿐인 해시는 정수가 된다
TEXT = ("run_id", "commit")
rec = {}
for kv in sys.argv[1:]:
    k, _, v = kv.partition("=")
    if k in TEXT:
        rec[k] = v
    elif v in ("true", "false"):
        rec[k] = (v == "true")
    else:
        try:
            rec[k] = int(v)
        except ValueError:
            try:
                rec[k] = float(v)
            except ValueError:
                rec[k] = v
print(json.dumps(rec, ensure_ascii=False))
PY
}

# 명령을 벽시계 상한 안에서 돌리고 그동안 락을 갱신한다. 상한을 넘으면 124.
# 새 세션으로 띄워 자식까지 함께 끝낸다 — 부모만 죽이면 그 아래 헤드리스 claude 가 남아 비용을 계속 쓴다
run_limited() {  # 상한초 명령...
  python3 -c '
import os, signal, subprocess, sys, time
lock, limit, cmd = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=True)
end, rc = time.time() + limit, None
while rc is None and time.time() < end:
    try:
        rc = p.wait(min(60, max(0.1, end - time.time())))
    except subprocess.TimeoutExpired:
        try:
            os.utime(lock)
        except OSError:
            pass
if rc is None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
            p.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass
    rc = 124
sys.exit(rc if rc >= 0 else 128 - rc)
' "$LOCK" "$@"
}

cleanup() {
  rm -f "$LOCK"
  rm -rf "$TMPDIR_RUN"
}

# ---------- 1. 락 · 밤 읽기 ----------
# 30분 미만이면 앞선 야간이 아직 살아 있다는 뜻 — 겹쳐 돌면 같은 pending 을 두 번 승격한다
yield_to_other_nightly() {
  [ -f "$LOCK" ] || return 0
  LOCK_AGE="$(python3 -c "import os,time;print(int(time.time()-os.path.getmtime('$LOCK')))" 2>/dev/null || echo 0)"
  if [ "$LOCK_AGE" -lt "$LOCK_STALE_SEC" ]; then
    jlog run_id="$RUN_ID" started="$STARTED" result=skip why="lock held ${LOCK_AGE}s"
    trap - EXIT; rm -rf "$TMPDIR_RUN"   # 남의 락은 지우지 않는다
    exit 3
  fi
}
trap 'rm -rf "$TMPDIR_RUN"' EXIT          # 아직 락을 잡지 않았다. 도중에 끝나도 그 사이 시작한 다른 야간의 락을 지우지 않게
yield_to_other_nightly

# 그날의 대화를 읽어 drafts/ 에 후보를 남기고, 다시 나오거나 쓰인 후보를 올려 정본화한다. 락을 잡지 않는 까닭은 파일 머리 Notes 에 있다.
# 두 스크립트는 자기 잠금(.night.lock)을 쓴다. run_limited 가 야간 락의 시각을 고치지 않게 다른 이름을 준다
NIGHT=""; NIGHT_ERR=""
night_step() {  # 상한초 스크립트 인자...
  local limit="$1" script="$2"; shift 2
  [ -f "$SCRIPT_DIR/$script" ] || return 0
  if LOCK="$TMPDIR_RUN/none" run_limited "$limit" ${AWAKE[@]+"${AWAKE[@]}"} python3 "$SCRIPT_DIR/$script" "$@" 2> "$TMPDIR_RUN/night.err"; then
    [ -n "$NIGHT" ] || NIGHT=ok
  else
    NIGHT=fail
    NIGHT_ERR="$NIGHT_ERR$script: $(tail -n 1 "$TMPDIR_RUN/night.err" 2>/dev/null | cut -c1-200) "
  fi
}
if [ "$NIGHT_READ" != 1 ]; then
  NIGHT=off
elif [ "$DRY_RUN" -eq 1 ] || [ "$SKIP_HEADLESS" -eq 1 ]; then
  NIGHT=skip        # 예행은 night-read.py --out 으로 한다. 올리기는 정본화를 거쳐 커밋하므로 --dry-run 에서 돌면 안 된다
else
  night_step "$NIGHT_TIMEOUT" night-read.py --max "$NIGHT_SESSIONS"
  night_step "$PROMOTE_TIMEOUT" draft-promote.py
fi
NIGHT_FIELDS=(night="$NIGHT" night_err="$NIGHT_ERR")

yield_to_other_nightly                    # 읽는 동안 다른 야간이 시작했을 수 있다
trap cleanup EXIT
echo "$$ $STARTED" > "$LOCK"

# 되풀이되는 오류 문구 목록. 훅이 읽는다. 롤백에 휩쓸리지 않게 기준선(BEFORE) 앞에서 만든다
if [ -f "$SCRIPT_DIR/symptom-mute.py" ]; then
  if run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/symptom-mute.py" 2> "$TMPDIR_RUN/mute.err"; then
    NIGHT_FIELDS+=(mute=ok)
  else
    NIGHT_FIELDS+=(mute=fail mute_err="$(tail -n 1 "$TMPDIR_RUN/mute.err" 2>/dev/null | cut -c1-200)")
  fi
fi

# ---------- 2. git pull ----------
# GitHub 백업은 사용자가 켰을 때만 한다(wiki backup on). 기본은 끔이다.
# pull 이 실패하면 로컬 작업은 진행하고 push 는 생략한다. divergent 상태를 원격에 밀지 않기 위해서다
# 결과는 JSONL 키 sync(off|ok|pull-failed|push-failed), 오류 글은 .nightly.out 에 남는다
PULL_OK=0
SYNC=off
if [ "${WIKI_NIGHTLY_SYNC:-$(python3 "$SCRIPT_DIR/kit_paths.py" get backup)}" = 1 ] && [ "$DRY_RUN" -eq 0 ]; then
  export GIT_TERMINAL_PROMPT=0      # 인증이 풀렸을 때 입력을 기다리며 멈추지 않게
  if run_limited "$GIT_TIMEOUT" git pull --ff-only --quiet 2>"$TMPDIR_RUN/pull.err"; then
    PULL_OK=1
  else
    SYNC=pull-failed
    echo "[$RUN_ID] pull 실패 — $(tail -c 300 "$TMPDIR_RUN/pull.err" | tr '\n' ' ')"
  fi
fi

# 원격에 올린다. 야간이 커밋하지 않은 날에도 부른다 — 낮에 정본화가 만든 커밋은 여기서만 올라간다. 올릴 것이 없어도 성공이다
push_remote() {
  [ "$PULL_OK" -eq 1 ] || return 0
  if run_limited "$GIT_TIMEOUT" git push --quiet 2>"$TMPDIR_RUN/push.err"; then
    PUSHED=true
    SYNC=ok
  else
    SYNC=push-failed
    echo "[$RUN_ID] push 실패 — $(tail -c 300 "$TMPDIR_RUN/push.err" | tr '\n' ' ')"
  fi
}

# 헤드리스 직전 dirty 목록 — 롤백 대상을 "이번 실행이 만든 변경"으로 좁히는 기준선
dirty_set() {
  # -z 없이는 한글 경로가 따옴표와 8진수로 나와 롤백에서 조용히 빠진다. 정렬은 comm 과 같은 C 로케일로 맞춘다
  # --no-renames 가 없으면 이름 변경이 두 칸으로 나와 옛 이름의 앞 세 글자가 잘린다
  git status --porcelain -z --no-renames --untracked-files=all 2>/dev/null | tr '\0' '\n' | LC_ALL=C cut -c4- | sed '/^$/d' | LC_ALL=C sort
}
BEFORE="$TMPDIR_RUN/before.txt"
dirty_set > "$BEFORE"

# ---------- 3. 헤드리스 reconcile ----------
HEADLESS_RAN=0
HEADLESS_EXIT=0
TIMED_OUT=false
# 재시도 기록 키 — bash 3.2 + set -u 에서 빈 배열 "${a[@]}" 는 unbound 오류라 항상 1개 이상 둔다
RETRY_FIELDS=(retried=false attempts=0)
COST=""; TURNS=""; DURATION_MS=""
SENSITIVE=""        # 모델이 알린 민감정보 주제. 값은 쓰지 않는다
OUT_JSON="$TMPDIR_RUN/headless.json"

# frontmatter 의 status 만 센다. 본문에 같은 글이 든 노트까지 세면 매일 부르게 된다.
# 밤 읽기에서 올라온 노트(origin: night)는 세지 않는다. 정본화가 안 된 것은 다음 밤의 올리기가 다시 한다
count_pending() {
  LC_ALL=C awk 'function done(){if(p&&!night)n++;p=0;night=0} FNR==1{done();fm=($0=="---");next} fm&&$0=="---"{fm=0}
    fm&&/^status:[ \t]*pending[ \t]*$/{p=1} fm&&/^origin:[ \t]*night[ \t]*$/{night=1} END{done();print n+0}' raw/inbox/*.md 2>/dev/null
}

# 최근 7일 안에 주간급 성공이 있으면 0. 요일만 보면 맥이 자다가 월요일에 돈 주는 점검이 통째로 빠진다.
# 로그가 없거나 못 읽으면 1 이라 점검하는 쪽으로 간다.
# headless_reason 이 없는 줄은 매일 LLM 을 부르던 때의 것이라 센다. pending 으로 부른 날은 주간 점검이 아니다
weekly_done() {
  python3 -c '
import datetime, json, sys
now = datetime.datetime.now().astimezone()
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        j = json.loads(line)
        age = now - datetime.datetime.fromisoformat(j["started"]).astimezone()
        weekly = j["result"] in ("ok", "ok-nochange") and j["headless_ran"] is True and j.get("headless_reason", "weekly") in ("weekly", "forced")
    except (ValueError, KeyError, TypeError):
        continue
    if weekly and age <= datetime.timedelta(days=7):
        sys.exit(0)
sys.exit(1)
' "$LOG" 2>/dev/null
}

# LLM 은 주간 점검 날이거나 남은 pending 이 있을 때만 부른다. 매일 부르던 때는 대부분 승격 0건으로 하루 약 0.87달러를 썼다
HEADLESS_REASON=none
if [ "$SKIP_HEADLESS" -eq 1 ]; then
  : # 테스트 경로
elif [ "${WIKI_NIGHTLY_FORCE:-0}" = 1 ]; then
  HEADLESS_REASON=forced
elif [ "$WEEKDAY" = 7 ] || ! weekly_done; then
  HEADLESS_REASON=weekly
elif [ "$(count_pending)" != 0 ]; then
  HEADLESS_REASON=pending   # 세지 못해 빈 값이어도 부른다. 한 번 더 부르는 것보다 남은 노트를 놓치는 쪽이 나쁘다
fi

if [ "$HEADLESS_REASON" = none ]; then
  : # 헤드리스가 안 돌았으므로 롤백도 하지 않는다
elif [ ! -f "$PROMPT" ]; then
  jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" result=fail stage=prompt-missing headless_reason="$HEADLESS_REASON" "${NIGHT_FIELDS[@]}"
  exit 1
else
  # 프롬프트 파일의 HTML 주석 헤더를 벗기고 명령형 서두를 앞세운다.
  # 주석으로 시작하는 본문을 그대로 넣으면 모델이 "시스템 컨텍스트만 왔고 사용자
  # 요청이 없다"고 1턴 만에 답하고 끝난다
  PROMPT_BODY="$TMPDIR_RUN/prompt.txt"

  # 미리 계산한 자료 한 덩이를 찍는다. 실패하면 그 자리에 이유 한 줄만 남기고 야간은 계속 간다.
  # 자료에는 노트 제목이 들어 있다. 표지에 실행마다 다른 RUN_ID 를 넣어, 제목에 든 글이 자료가 끝난 척하지 못하게 한다
  data_block() {  # 이름 명령...
    local name="$1" out="$TMPDIR_RUN/pre.out" err="$TMPDIR_RUN/pre.err" rc=0 why
    shift
    "$@" > "$out" 2> "$err" || rc=$?
    echo
    echo "<자료-$RUN_ID $name>"
    if [ "$rc" -ne 0 ] || [ ! -s "$out" ]; then
      # 파이썬 오류는 첫 줄이 늘 Traceback 이라 이유가 안 보인다. 그 머리와 들여쓴 줄은 건너뛴다
      why="$(LC_ALL=C grep -v -e '^Traceback' -e '^ ' -e '^$' "$err" | head -1)"
      echo "산출 실패: ${why:-종료 코드 $rc, 메시지 없음}"
    elif [ "$(wc -c < "$out")" -gt "$PRE_MAX_BYTES" ]; then
      head -c "$PRE_MAX_BYTES" "$out" | LC_ALL=C sed '$d'     # 끝줄은 글자 중간에서 잘렸을 수 있어 뺀다
      echo "(길어서 앞부분만 실었다)"
    else
      cat "$out"
    fi
    echo "</자료-$RUN_ID $name>"
  }

  # lint 는 막을 것이 있으면 1 로 끝나지만 출력은 온전하다
  lint_now() {
    run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/wiki-lint.py" --strict
    [ $? -le 1 ]
  }

  # 지시문 + 미리 계산한 자료. 재시도 때도 다시 만든다 — 1회째가 남긴 변경과 그 사이 들어온 노트가 계획에 들어가야 한다
  build_prompt() {
    {
      echo "아래는 사용자의 작업 지시다. 지금 즉시 도구를 써서 끝까지 실행하라. 설명이나 되물음으로 끝내지 말 것."
      echo
      # 첫 줄이 <!-- 로 시작하면 --> 까지의 헤더 주석만 벗긴다
      awk 'BEGIN{skip=0} NR==1 && /^<!--/{skip=1} {if(!skip)print} skip && /^-->$/{skip=0}' "$PROMPT"
      echo
      echo "---"
      echo
      echo "## 미리 계산한 자료"
      echo
      echo "오늘 날짜: $TODAY"
      # 두 배치면 하루 상한 25건을 늘 채운다. 전부 실으면 pending 427건에서 197KB 였다
      data_block ingest-plan run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/ingest-plan.py" --json --limit-batches 2
      data_block wiki-lint lint_now
      data_block nightly-stats run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/nightly-stats.py" --date "$TODAY"
      echo
      echo "자료는 여기까지다. 위 작업 지시의 Phase 1 부터 시작한다."
    } > "$PROMPT_BODY"
  }

  # 헤드리스 1회 실행. 결과는 전역 HEADLESS_EXIT·TIMED_OUT·HEADLESS_WALL_S·COST·TURNS·DURATION_MS·HEADLESS_RESULT 에 남긴다
  run_headless() {
    TIMED_OUT=false
    # caffeinate -i: 헤드리스가 10~15분 도는 동안 유휴 잠들기(idle sleep)를 막는다. 덮개 닫힘·수동 잠들기는 못 막는다
    HL_T0=$(date +%s)
    WIKI_AUTOCAPTURE=1 awake "$CLAUDE_BIN" -p --model "$MODEL" --effort "$EFFORT" \
      --tools "$TOOLS" --allowedTools "$ALLOWED_TOOLS" --disallowedTools "$DISALLOWED_TOOLS" \
      --strict-mcp-config --disable-slash-commands --restricted --append-system-prompt-file CLAUDE.md \
      --permission-mode dontAsk --output-format json \
      < "$PROMPT_BODY" > "$OUT_JSON" 2>"$TMPDIR_RUN/headless.err" &
    HL_PID=$!
    WAITED=0
    # macOS 기본 셸에 timeout(1) 이 없다 — 폴링으로 대체한다
    while kill -0 "$HL_PID" 2>/dev/null; do
      if [ "$WAITED" -ge "$HEADLESS_TIMEOUT" ]; then
        TIMED_OUT=true
        kill -TERM "$HL_PID" 2>/dev/null
        sleep 5
        kill -KILL "$HL_PID" 2>/dev/null
        break
      fi
      sleep 5
      WAITED=$((WAITED + 5))
      # 락을 살아 있게 유지한다 — 재시도까지 합치면 LOCK_STALE_SEC(30분)를 넘겨 다른 실행이 락을 빼앗는다
      [ $((WAITED % 60)) -eq 0 ] && touch "$LOCK" 2>/dev/null
    done
    wait "$HL_PID"; HEADLESS_EXIT=$?
    # 타임아웃 kill 이 0 으로 끝나는 경우까지 실패로 친다 — 중단된 실행의 산출물은 믿을 수 없다
    [ "$TIMED_OUT" = true ] && [ "$HEADLESS_EXIT" -eq 0 ] && HEADLESS_EXIT=124
    # 벽시계와 API duration_ms 가 어긋나면어디서 샜는지 이 값으로 가른다
    HEADLESS_WALL_S=$(( $(date +%s) - HL_T0 ))

    # 비용·턴·소요는 첫 주 튜닝의 유일한 근거다
    read -r COST TURNS DURATION_MS <<<"$(python3 - "$OUT_JSON" <<'PY'
import json, sys
try:
    j = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    j = {}
print(j.get("total_cost_usd", ""), j.get("num_turns", ""), j.get("duration_ms", ""))
PY
)"
    # 결과 텍스트 첫 200자 — turns=1 로 끝난 무위 실행을 아침 로그에서 바로 알아채기 위해
    HEADLESS_RESULT="$(python3 -c 'import json,sys
try: print((json.load(open(sys.argv[1])).get("result") or "")[:200].replace("\n"," "))
except Exception: print("")' "$OUT_JSON" 2>/dev/null)"
    # 민감정보 줄은 마지막 출력의 끝에 온다. 위의 앞 200자로는 못 잡아 전문에서 찾는다
    SENSITIVE="$(python3 -c 'import json, re, sys
text = json.load(open(sys.argv[1], encoding="utf-8")).get("result") or ""
found = re.findall(r"^[ \t>*\x60-]*민감정보[ \t*]*[::][ \t*]*(.*\S)", text, re.M)
print("; ".join(f for f in found if not f.startswith("없음"))[:300])' "$OUT_JSON" 2>/dev/null)"
  }

  # 헤드리스가 주장을 합치고 고치다 지식을 잃지 않았는지 뒤에서 견줄 기준. 남기지 못하면 비교만 건너뛴다
  run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/claim-guard.py" save "$TMPDIR_RUN/claims.json" > /dev/null 2> "$TMPDIR_RUN/guard.err" \
    || rm -f "$TMPDIR_RUN/claims.json"
  build_prompt
  run_headless
  HEADLESS_RAN=1
  # 1회 재시도 — 야간 실패는 대부분 헤드리스 단계의 일시 장애(잠자기 뒤 DNS 실패 등)다.
  # 대기는 네트워크 복구 시간. 2회째도 실패면 아래 기존 실패 처리로 간다(무한 재시도 금지 — 다음날 22:00 이 재시도)
  if [ "$HEADLESS_EXIT" -ne 0 ]; then
    RETRY_FIELDS=(retried=true attempts=2 first_exit="$HEADLESS_EXIT" first_timed_out="$TIMED_OUT"
                  first_cost_usd="${COST:-0}" first_turns="${TURNS:-0}" first_wall_s="${HEADLESS_WALL_S:-0}"
                  first_result="${HEADLESS_RESULT:-}"
                  first_stderr_tail="$(tail -c 300 "$TMPDIR_RUN/headless.err" 2>/dev/null | tr '\n' ' ')")
    touch "$LOCK" 2>/dev/null
    awake sleep "$HEADLESS_RETRY_WAIT"
    touch "$LOCK" 2>/dev/null
    build_prompt
    run_headless
  else
    RETRY_FIELDS=(retried=false attempts=1)
  fi
  RETRY_FIELDS+=(timed_out="$TIMED_OUT")

  if [ "$HEADLESS_EXIT" -ne 0 ]; then
    jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
         result=fail stage=headless headless_reason="$HEADLESS_REASON" "${NIGHT_FIELDS[@]}" sensitive="$SENSITIVE" headless_exit="$HEADLESS_EXIT" "${RETRY_FIELDS[@]}" \
         cost_usd="${COST:-0}" turns="${TURNS:-0}" duration_ms="${DURATION_MS:-0}" headless_result="${HEADLESS_RESULT:-}" headless_wall_s="${HEADLESS_WALL_S:-0}" \
         pull_ok="$([ "$PULL_OK" -eq 1 ] && echo true || echo false)" \
         stderr_tail="$(tail -c 300 "$TMPDIR_RUN/headless.err" 2>/dev/null | tr '\n' ' ')"
    exit 1
  fi
fi

RUN_FIELDS=(headless_reason="$HEADLESS_REASON" "${NIGHT_FIELDS[@]}" sensitive="$SENSITIVE")   # 아래 모든 로그 줄에 싣는다

# 노트 인용이나 주장이 흔적 없이 사라졌는지 본다(즉시 정본화와 같은 기준). 1 만 되돌릴 이유다. 다른 코드는 비교를 못 한 것이라 기록만 한다.
# 사람이 고칠 틈이 적은 헤드리스 직후에 본다
GUARD=""; GUARD_RC=0; GUARD_STAGE=""
if [ "$HEADLESS_RAN" -eq 1 ]; then
  GUARD=fail
  if [ -s "$TMPDIR_RUN/claims.json" ]; then
    run_limited "$PRE_TIMEOUT" python3 "$SCRIPT_DIR/claim-guard.py" check "$TMPDIR_RUN/claims.json" > "$TMPDIR_RUN/guard.out" 2> "$TMPDIR_RUN/guard.err" || GUARD_RC=$?
    if [ "$GUARD_RC" -le 1 ]; then
      GUARD="$(head -c 2000 "$TMPDIR_RUN/guard.out")"
      GUARD_STAGE="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["stage"])' "$TMPDIR_RUN/guard.out" 2>/dev/null)"
      # 이유를 읽을 수 없는 1 은 파이썬이 다른 까닭으로 죽은 것이다. 멀쩡한 야간을 되돌리지 않는다
      [ "$GUARD_RC" -eq 1 ] && [ -z "$GUARD_STAGE" ] && { GUARD=fail; GUARD_RC=2; }
    fi
  fi
  [ "$GUARD" = fail ] && RUN_FIELDS+=(guard_err="$(tail -c 300 "$TMPDIR_RUN/guard.err" 2>/dev/null | tr '\n' ' ')")
fi
RUN_FIELDS+=(guard="$GUARD")

# ---------- 4. 색인 재빌드 → lint ----------
BUILD_RC=0
python3 "$SCRIPT_DIR/build-triggers.py" > "$TMPDIR_RUN/build.out" 2>&1 || BUILD_RC=$?
# 빌더 경고(문턱 재측정 등)는 로그에 옮긴다 — 출력 파일은 끝나면 지워진다
BUILD_WARN="$(grep '^⚠️' "$TMPDIR_RUN/build.out" 2>/dev/null | tr '\n' ' ')"
INDEX_FIELDS=(build_warn="$BUILD_WARN")     # bash 3.2 는 set -u 에서 빈 배열을 펼치지 못해 비어 있어도 칸을 둔다
LINT_RC=0
python3 "$SCRIPT_DIR/wiki-lint.py" --strict > "$TMPDIR_RUN/lint.out" 2>&1 || LINT_RC=$?

# 헤드리스 이후 새로 dirty 가 된 wiki/·raw/inbox/ 파일만 되돌린다.
# 사람 세션이 같은 워킹트리에서 편집 중일 수 있어 통짜 checkout 은 남의 변경을 지운다
#
# 그 사이 새로 생긴 wiki/ 파일은 git 이 되돌릴 수 없어 REJECTED 폴더로 **옮긴다**(야간은 삭제하지 않는다).
# 남겨 두면 막은 원인이 그 안에 있을 때 다음 야간과 모든 정본화가 사람이 치울 때까지 계속 막힌다.
# 헤드리스 전부터 있던 파일은 BEFORE 에 있어 대상이 아니다. raw/inbox 노트는 원본이라 옮기지 않는다
#
# 고쳐진 파일도 되돌리기 전에 같은 폴더에 **사본을 남긴다**. 야간은 30분까지 돌아 그 사이 사람이 고친 줄이 섞일 수 있는데
# git 으로는 누구 것인지 가릴 수 없다. 사본을 못 남기면 되돌리지 않고 이름만 남긴다(restore_failed)
REJECTED="raw/inbox/.nightly-rejected/$RUN_ID"
rollback() {
  local after="$TMPDIR_RUN/after.txt"
  dirty_set > "$after"
  local n=0
  : > "$TMPDIR_RUN/moved.txt"; : > "$TMPDIR_RUN/unmoved.txt"; : > "$TMPDIR_RUN/unrestored.txt"
  while IFS= read -r f; do
    case "$f" in
      wiki/*|raw/inbox/*) ;;
      *) continue ;;
    esac
    # --literal-pathspecs: 이름에 든 `[1]`·`*` 가 다른 파일까지 되돌리지 않게
    local tracked=0
    git --literal-pathspecs ls-files --error-unmatch -- "$f" >/dev/null 2>&1 || tracked=$?
    if [ "$tracked" -gt 1 ]; then
      # 추적 여부를 알 수 없다(1 은 추적 안 됨). 추적 파일을 옮기면 삭제한 것과 같아지므로 두고 이름만 남긴다
      echo "$f" >> "$TMPDIR_RUN/unrestored.txt"
      continue
    fi
    if [ "$tracked" -eq 0 ]; then
      # 스테이징만 된 것(사람의 git add·git mv)은 되돌릴 것이 없다
      git --literal-pathspecs diff --quiet -- "$f" 2>/dev/null && continue
      # 색인은 언제든 다시 만들 수 있어 사본을 두지 않는다
      if [ "$f" != "wiki/_generated/triggers.json" ] && [ "$f" != "wiki/_generated/symptoms.json" ] && [ -e "$f" ]; then
        if ! { mkdir -p "$REJECTED/$(dirname "$f")" && cp -p "$f" "$REJECTED/$f"; } 2>/dev/null; then
          echo "$f" >> "$TMPDIR_RUN/unrestored.txt"
          continue
        fi
      fi
      if git --literal-pathspecs checkout -q -- "$f" 2>/dev/null; then
        n=$((n + 1))
      else
        echo "$f" >> "$TMPDIR_RUN/unrestored.txt"
      fi
      continue
    fi
    case "$f" in wiki/*) ;; *) continue ;; esac
    [ -f "$f" ] || continue
    # 옮기지 못해도 나머지 롤백은 계속한다. 이름만 남긴다
    if mkdir -p "$REJECTED/$(dirname "$f")" 2>/dev/null && mv "$f" "$REJECTED/$f" 2>/dev/null; then
      echo "$f" >> "$TMPDIR_RUN/moved.txt"
    else
      echo "$f" >> "$TMPDIR_RUN/unmoved.txt"
    fi
  done < <(LC_ALL=C comm -13 "$BEFORE" "$after")
  echo "$n"
}

# 파일 이름 목록을 JSONL 한 칸에 넣을 한 줄로
one_line() { paste -s -d '|' "$1" 2>/dev/null | sed 's/|/, /g'; }

ROLLED_BACK=false
if [ "$BUILD_RC" -ne 0 ] || [ "$LINT_RC" -ne 0 ] || [ "$GUARD_RC" -eq 1 ]; then
  STAGE="lint"; [ "$LINT_RC" -eq 0 ] && STAGE="$GUARD_STAGE"; [ "$BUILD_RC" -ne 0 ] && STAGE="build-triggers"
  N_ROLLED=0
  REBUILT=false
  MOVE_FIELDS=(quarantined=0)
  if [ "$HEADLESS_RAN" -eq 1 ]; then
    N_ROLLED="$(rollback)"
    ROLLED_BACK=true
    MOVE_FIELDS=(quarantined="$(wc -l < "$TMPDIR_RUN/moved.txt" | tr -d ' ')")
    [ -s "$TMPDIR_RUN/moved.txt" ] && MOVE_FIELDS+=(quarantined_files="$(one_line "$TMPDIR_RUN/moved.txt")")
    [ -d "$REJECTED" ] && MOVE_FIELDS+=(quarantine_dir="$REJECTED")
    [ -s "$TMPDIR_RUN/unrestored.txt" ] && MOVE_FIELDS+=(restore_failed="$(one_line "$TMPDIR_RUN/unrestored.txt")")
    [ -s "$TMPDIR_RUN/unmoved.txt" ] && MOVE_FIELDS+=(quarantine_failed="$(one_line "$TMPDIR_RUN/unmoved.txt")")
    # 되돌린 색인과 git 밖의 역색인은 서로 다른 판이다. 다시 빌드하지 않으면 다음 빌드까지 훅이 제목만으로 돈다
    if [ "$BUILD_RC" -eq 0 ] && python3 "$SCRIPT_DIR/build-triggers.py" >> "$TMPDIR_RUN/build.out" 2>&1; then
      REBUILT=true
    fi
  fi
  jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
       result=fail stage="$STAGE" rolled_back="$ROLLED_BACK" rolled_files="$N_ROLLED" rebuilt="$REBUILT" "${MOVE_FIELDS[@]}" "${INDEX_FIELDS[@]}" "${RETRY_FIELDS[@]}" "${RUN_FIELDS[@]}" \
       cost_usd="${COST:-0}" turns="${TURNS:-0}" duration_ms="${DURATION_MS:-0}" headless_result="${HEADLESS_RESULT:-}" headless_wall_s="${HEADLESS_WALL_S:-0}" \
       pull_ok="$([ "$PULL_OK" -eq 1 ] && echo true || echo false)" \
       headless_ran="$([ "$HEADLESS_RAN" -eq 1 ] && echo true || echo false)" \
       lint_tail="$(tail -c 400 "$TMPDIR_RUN/lint.out" 2>/dev/null | tr '\n' ' ')"
  exit 1
fi

# log.md 한 줄. 모델이 쓰면 날짜와 형식이 흔들려 여기서 붙인다. lint 를 통과한 뒤라 되돌린 실행은 줄을 남기지 않는다
if [ "$HEADLESS_RAN" -eq 1 ]; then
  REPORT="wiki/_generated/nightly-$TODAY.md"
  [ -f "$REPORT" ] && LOG_NOTE="리포트 참조 ($REPORT)" || LOG_NOTE="리포트 없음 (LLM 이 쓰지 않았다)"
  printf '\n## [%s] nightly | %s\n' "$TODAY" "$LOG_NOTE" >> wiki/log.md
fi

# 주간 점검 날에만 되풀이된 도구 오류를 리포트 끝에 붙인다. LLM 이 리포트를 다 쓴 뒤라야 덮이지 않고, 모델에게 대화 기록의 글을 보이지 않는다.
# 무엇이 잘못돼도 야간은 계속 간다. 반쪽 표가 올라가지 않게 끝까지 성공한 출력만 붙인다
REPEAT=""
if [ "$HEADLESS_RAN" -eq 1 ] && [ "$HEADLESS_REASON" = weekly ] && [ -f "$SCRIPT_DIR/repeat-errors.py" ]; then
  REPEAT=fail
  if [ ! -f "$REPORT" ]; then
    REPEAT=no-report
  elif run_limited "$REPEAT_TIMEOUT" python3 "$SCRIPT_DIR/repeat-errors.py" > "$TMPDIR_RUN/repeat.out" 2> "$TMPDIR_RUN/repeat.err" \
       && [ -s "$TMPDIR_RUN/repeat.out" ] \
       && { printf '\n## 되풀이된 도구 오류\n\n'; cat "$TMPDIR_RUN/repeat.out"; } >> "$REPORT"; then
    REPEAT=ok
  else
    # 마지막 줄만 옮긴다. 파이썬 오류의 앞줄에는 경로가 들어 있다
    RUN_FIELDS+=(repeat_errors_err="$(tail -n 1 "$TMPDIR_RUN/repeat.err" 2>/dev/null | cut -c1-300)")
  fi
fi
RUN_FIELDS+=(repeat_errors="$REPEAT")

# ---------- 5. 커밋 · push ----------
COMMIT=""
PUSHED=false
if [ "$DRY_RUN" -eq 1 ]; then
  jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
       result=ok-nocommit dry_run=true "${INDEX_FIELDS[@]}" "${RETRY_FIELDS[@]}" "${RUN_FIELDS[@]}" \
       headless_ran="$([ "$HEADLESS_RAN" -eq 1 ] && echo true || echo false)" \
       cost_usd="${COST:-0}" turns="${TURNS:-0}" duration_ms="${DURATION_MS:-0}" headless_result="${HEADLESS_RESULT:-}" headless_wall_s="${HEADLESS_WALL_S:-0}" \
       pull_ok="$([ "$PULL_OK" -eq 1 ] && echo true || echo false)" \
       rolled_back=false
  echo "[$RUN_ID] nightly dry-run 완료 (커밋 생략)"
  exit 0
fi

# 사람이 병합·되돌리기·체리픽·리베이스를 끝내지 않았거나 충돌이 남아 있으면 커밋하지 않는다. 여기의 add 는 충돌 표시가 든
# 페이지까지 "해결됨" 으로 바꾸고 commit 은 그 작업을 야간 이름으로 끝낸다. 변경은 작업 트리에 남고, 끝난 뒤의 야간이 커밋한다
open_git_work() {
  local h
  for h in MERGE_HEAD REVERT_HEAD CHERRY_PICK_HEAD; do
    git rev-parse -q --verify "$h" >/dev/null 2>&1 && return 0
  done
  [ -d "$(git rev-parse --git-path rebase-merge)" ] || [ -d "$(git rev-parse --git-path rebase-apply)" ] || [ -n "$(git ls-files -u 2>/dev/null)" ]
}
if open_git_work; then
  jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
       result=ok-nocommit reason=git-work-in-progress "${RUN_FIELDS[@]}" headless_ran="$([ "$HEADLESS_RAN" -eq 1 ] && echo true || echo false)" \
       cost_usd="${COST:-0}" rolled_back=false
  echo "[$RUN_ID] nightly 완료 — 끝나지 않은 git 작업이 있어 커밋하지 않음"
  exit 0
fi

# 삭제는 스테이징하지 않는다 (`--ignore-removal`) — "야간은 삭제하지 않는다" 는 보장이
# 에이전트 프롬프트에만 걸려 있으면 래퍼에서 샌다. 헤드리스가
# 워킹트리 삭제를 그대로 두었다고 리포트해도 여기의 `git add` 가 그 삭제를 커밋할 수 있다. 워킹트리 삭제는 사람이 판단한다.
git add --ignore-removal -- wiki raw/inbox 2>/dev/null
for d in drafts archive; do
  [ -d "$d" ] && git add --ignore-removal -- "$d" 2>/dev/null      # 없는 폴더를 함께 적으면 git add 전체가 실패한다
done
# 올리거나 치운 후보는 옮긴 것이지 지운 것이 아니다. 새 자리에 파일이 있을 때만 옛 자리의 삭제를 스테이징한다
git ls-files -z --deleted -- drafts 2>/dev/null | while IFS= read -r -d '' f; do
  b="$(basename "$f")"
  if [ -f "raw/inbox/$b" ] || [ -f "archive/drafts/$b" ]; then
    git --literal-pathspecs rm -q --cached -- "$f" 2>/dev/null
  fi
done
# 스테이징에서 뺀 삭제 건수 — 리포트에 안 남으면 조용히 방치된다
N_UNSTAGED_DEL="$(git ls-files --deleted -- wiki raw/inbox drafts archive 2>/dev/null | wc -l | tr -d ' ')"
if git diff --cached --quiet 2>/dev/null; then
  # 바뀐 게 없으면 빈 커밋을 남기지 않는다 — 로그만
  push_remote
  jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
       result=ok-nochange pushed="$PUSHED" sync="$SYNC" "${INDEX_FIELDS[@]}" "${RETRY_FIELDS[@]}" "${RUN_FIELDS[@]}" headless_ran="$([ "$HEADLESS_RAN" -eq 1 ] && echo true || echo false)" \
       cost_usd="${COST:-0}" turns="${TURNS:-0}" duration_ms="${DURATION_MS:-0}" headless_result="${HEADLESS_RESULT:-}" headless_wall_s="${HEADLESS_WALL_S:-0}" \
       pull_ok="$([ "$PULL_OK" -eq 1 ] && echo true || echo false)" rolled_back=false
  echo "[$RUN_ID] nightly 완료 — 변경 없음, push=$PUSHED"
  exit 0
fi

# 요약은 스테이징된 파일 수로 만든다. 리포트 본문은 wiki/_generated/nightly-<날짜>.md 가 갖는다(LLM 을 부른 날만 있다)
N_STAGED="$(git diff --cached --name-only | wc -l | tr -d ' ')"
SUMMARY="파일 ${N_STAGED}건"
BODY="리포트: wiki/_generated/nightly-$TODAY.md"
[ "$HEADLESS_RAN" -eq 1 ] || BODY="리포트 없음 — LLM 을 부르지 않은 날"
if git commit -q -m "nightly: $TODAY $SUMMARY" \
     -m "$BODY
model=$MODEL cost=${COST:-?} turns=${TURNS:-?} run_id=$RUN_ID" 2>"$TMPDIR_RUN/commit.err"; then
  COMMIT="$(git rev-parse --short HEAD 2>/dev/null)"
fi

push_remote

jlog run_id="$RUN_ID" started="$STARTED" finished="$(date -Iseconds)" \
     result=ok commit="${COMMIT:-none}" pushed="$PUSHED" sync="$SYNC" "${INDEX_FIELDS[@]}" "${RETRY_FIELDS[@]}" "${RUN_FIELDS[@]}" staged="$N_STAGED" unstaged_deleted="${N_UNSTAGED_DEL:-0}" \
     headless_ran="$([ "$HEADLESS_RAN" -eq 1 ] && echo true || echo false)" \
     cost_usd="${COST:-0}" turns="${TURNS:-0}" duration_ms="${DURATION_MS:-0}" headless_result="${HEADLESS_RESULT:-}" headless_wall_s="${HEADLESS_WALL_S:-0}" \
     pull_ok="$([ "$PULL_OK" -eq 1 ] && echo true || echo false)" rolled_back=false
echo "[$RUN_ID] nightly 완료 — 커밋 ${COMMIT:-없음}, push=$PUSHED"
exit 0
