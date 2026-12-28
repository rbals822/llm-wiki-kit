#!/usr/bin/env python3
"""
Role: SessionStart 훅 — 무인 경로(정본화·야간·밤 읽기·소환 훅)의 장애를 사용자에게 한 줄로 알린다
Key Features: 오래 남은 pending, 야간 실패·공백, 돌지 않은 밤 읽기, 소환 훅 오류, 끊긴 GitHub 백업, 민감정보 신호, 종류마다 하루 한 번, `--print` 수동 점검
Dependencies: python3(stdlib), raw/inbox/*.md, raw/inbox/.nightly.log·.night.log·.canonicalize.log·.recall.log,
  scripts/night-read.py(밤 읽기가 멈춘 것으로 보일 때만 부른다), scripts/kit_paths.py
Notes:
  - LLM 을 부르지 않는다. 상태 파일(raw/inbox/.health.json) 말고는 아무것도 쓰지 않는다.
  - 정상이면 출력이 없다. 문제가 있을 때만 {"systemMessage": …} 한 줄 — 사용자에게 보이는 경고 칸이다. 모델
    컨텍스트로 가는 additionalContext 나 맨 글은 쓰지 않는다. **hooks.json 에 async 로 등록하면 안 된다.** 비동기 훅의 systemMessage 는 반대로 모델에게만 간다.
  - 정본화 장애를 로그가 아니라 남은 노트로 본다. 스크립트가 시작도 못 하면 로그가 비어 있어, 로그만 보면 정상으로 읽는다.
  - 밤 읽기는 저장한 수가 아니라 **돌았는가**를 본다. 0건은 정상이다.
    일한 세션이 있었는지는 대화 기록을 읽어야 알 수 있어, 성공한 기록이 끊겼을 때만 본다. 평소에는 기록 파일만 읽는다.
  - 항상 종료 코드 0. 점검기 안의 예외도 알림으로 바꾼다. 이 파일이 문법 오류로 시작조차 못 하는 경우는 여기서 잡을 수
    없다.
  - `claude -p`(CLAUDE_CODE_ENTRYPOINT=sdk-cli)에서는 아무것도 안 하고, 하루 한 번은 화면 종류(cli·claude-desktop …)마다 따로 센다.
    사람이 안 보는 세션이 그날의 알림을 써 버리면 정작 사람은 못 본다.
  - 환경변수: WIKI_HEALTH_ROOT(읽을 위키 폴더), WIKI_HEALTH_STATE(상태 파일). 운영 자료를 읽기만 하며 돌려 볼 때 쓴다.
"""
import datetime
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import kit_paths  # noqa: E402
import oscompat  # noqa: E402
ROOT = os.environ.get("WIKI_HEALTH_ROOT") or kit_paths.WIKI
INBOX = os.path.join(ROOT, "raw", "inbox")
STATE = os.environ.get("WIKI_HEALTH_STATE") or os.path.join(INBOX, ".health.json")
SURFACE = os.environ.get("CLAUDE_CODE_ENTRYPOINT") or "-"

HOUR = 3600
PENDING_HOURS = 2        # 정본화는 보통 1분 안에 끝난다
NIGHTLY_HOURS = 36       # 하루 한 번 도는 작업이 한 번 빠지고 반나절이 더 지난 시점
RECENT_HOURS = 24
BACKUP_HOURS = 60        # 야간 push 가 두 번 연달아 빠진 시점. 한 번은 그 시각의 네트워크 탓일 수 있다
HOOK_ERRORS = 3          # 한두 건은 색인을 바꿔치는 순간과 겹친 것일 수 있다
NIGHTLY_OK = ("ok", "ok-nocommit", "ok-nochange")
HEAD_BYTES = 4096        # frontmatter 는 이 안에 끝난다. 본문까지 읽으면 노트 수만큼 느려진다
JSON_TAIL = 256 * 1024   # 정본화 로그가 가장 많이 는 날이 15KB
RECALL_TAIL = 2 * 1024 * 1024   # 소환 로그가 가장 많이 는 날이 640KB. 하루에 이보다 더 쌓이면 앞부분을 놓친다

HOOK_FAIL = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] 훅오류 \| (.*?)(?: \| sid=(\S*))?\s*$")


# ───────────── 읽기 ─────────────

def tail_lines(path, limit):
    """파일 끝 limit 바이트의 줄들. 앞에서 잘린 줄은 버린다. 파일이 없으면 빈 목록."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - limit))
            lines = f.read().split(b"\n")
    except FileNotFoundError:
        return []
    return [b.decode("utf-8", "replace") for b in (lines[1:] if size > limit else lines)]


def json_rows(path):
    """JSONL 의 객체들. 깨진 줄은 건너뛴다 — 다른 프로세스가 지금 쓰는 중인 마지막 줄일 수 있다."""
    rows = []
    for line in tail_lines(path, JSON_TAIL):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


def epoch(text):
    """ISO 시각 → epoch 초. 시간대가 없으면 로컬(정본화·소환 로그), 못 읽으면 0(아주 오래된 것으로 친다)."""
    try:
        return datetime.datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return 0


def row_time(r):
    """로그 줄의 시각. 야간은 finished(없으면 started), 정본화는 ts."""
    return epoch(r.get("finished") or r.get("started") or r.get("ts"))


def filled(v):
    """sensitive 값이 비어 있지 않나. 야간은 문자열, 정본화는 문자열 목록이다."""
    return any(str(x).strip() for x in v) if isinstance(v, list) else bool(v and str(v).strip())


# ───────────── 점검 — 각각 (정상인가, 사람이 읽을 한 문장) ─────────────

def check_pending(now):
    """정본화되지 않고 남은 노트. 원인과 무관하게 정본화 장애를 잡는다.

    노트 전체를 본다(2천 건에 0.1초 이하). 파일명 날짜로 좁히면 오래전 노트를 pending 으로 되돌린 것을 놓친다.
    """
    old, waiting = [], 0
    for e in os.scandir(INBOX):
        if not e.name.endswith(".md") or e.name.startswith("."):
            continue
        try:
            fd = os.open(e.path, os.O_RDONLY | oscompat.BINARY)
            try:
                head, mtime = os.read(fd, HEAD_BYTES), os.fstat(fd).st_mtime
            finally:
                os.close(fd)
        except FileNotFoundError:
            continue      # 훑는 사이 이름이 바뀌었다
        fm = head.split(b"\n---", 1)[0]     # 본문에 예시로 적힌 status 줄을 세지 않는다
        if not re.search(rb"^status:[ \t]*[\"']?pending\b", fm, re.M):
            continue
        if now - mtime > PENDING_HOURS * HOUR:
            old.append((mtime, e.name[:-3]))
        else:
            waiting += 1
    if not old:
        return True, f"정본화: {PENDING_HOURS}시간 넘게 남은 노트 없음(대기 {waiting}건)"
    # 락 충돌로 밀린 것은 야간이 회수할 정상 대기다. 알리되 구분해 적는다 — 섞어 놓으면 진짜 장애도 넘기게 된다
    last = {}
    for r in json_rows(os.path.join(INBOX, ".canonicalize.log")):
        for stem in (r.get("notes") if isinstance(r.get("notes"), list) else [r.get("note")]):
            last[str(stem)] = r.get("result")
    deferred = sum(1 for _, stem in old if last.get(stem) == "deferred")
    mtime, stem = min(old)
    return False, (f"정본화 안 된 노트 {len(old)}건(가장 오래된 것 {(now - mtime) / HOUR:.0f}시간 전 {stem}"
                   + (f", {deferred}건은 락 충돌로 밀려 야간이 회수할 것" if deferred else "")
                   + "). .canonicalize.log 에 이 노트가 없으면 정본화가 시작도 못 한 것이다")


def switched_on():
    """야간 정리를 켠 때. 예약 파일을 쓴 시각이다. 없으면 0."""
    try:
        return os.path.getmtime(kit_paths.PLIST)
    except OSError:
        return 0


def check_nightly(now):
    """야간 작업의 마지막 결과와 마지막 성공 시각. skip(락 충돌)은 돌지 않은 것이라 세지 않는다."""
    if not kit_paths.load_config()["nightly"]:
        return True, "야간 정리: 꺼져 있음(wiki nightly on --at 22:00 으로 켠다)"
    runs = [r for r in json_rows(os.path.join(INBOX, ".nightly.log")) if r.get("result") not in (None, "skip")]
    good = [r for r in runs if r["result"] in NIGHTLY_OK]
    since_on = (now - switched_on()) / HOUR
    if since_on <= NIGHTLY_HOURS and (not good or row_time(good[-1]) < switched_on()):
        return True, f"야간 정리: 켠 지 {since_on:.0f}시간, 아직 돌 때가 안 됐다"
    if not good:
        # 로그가 없는 것도 여기다. 정상으로 치면 기록이 끊긴 장애가 묻힌다
        return False, "야간 작업이 성공한 기록이 없다. .nightly.log 와 `wiki nightly status` 를 본다"
    ago = (now - row_time(good[-1])) / HOUR
    since = f"마지막 성공 {ago:.0f}시간 전"
    if runs[-1]["result"] not in NIGHTLY_OK:
        return False, f"야간 작업이 실패했다(단계 {runs[-1].get('stage') or '?'}, {since}). .nightly.log 끝줄과 .nightly.out 을 본다"
    if ago > NIGHTLY_HOURS:
        return False, f"야간 작업이 돌지 않는다({since}). `wiki nightly status` 와 .nightly.out 을 본다"
    return True, f"야간: {since}, 결과 {runs[-1]['result']}"


def check_night(now):
    """밤 읽기가 돌았나. 야간 자체가 안 돈 것은 check_nightly 가 알리므로 여기서는 말하지 않는다."""
    # night 칸은 밤 읽기가 붙은 판부터 있다. 빈 값은 스크립트가 없던 밤, skip 은 예행이다
    nights = [r for r in json_rows(os.path.join(INBOX, ".nightly.log")) if r.get("night") in ("ok", "fail", "off")]
    if not nights:
        return True, "밤 읽기: 아직 돈 적 없음"
    if nights[-1]["night"] == "off":
        return True, "밤 읽기: 꺼 두었음(wiki night-read on 으로 켠다)"
    rows = [r for r in json_rows(os.path.join(INBOX, ".night.log")) if r.get("step") == "read"]
    good = [r for r in rows if r.get("result") == "ok"]
    last = row_time(good[-1]) if good else 0
    if now - last <= NIGHTLY_HOURS * HOUR and rows[-1] is good[-1]:
        bad = [r for r in json_rows(os.path.join(INBOX, ".night.log")) if r.get("step") == "promote"][-1:]
        if bad and bad[0].get("result") != "ok":
            return False, (f"밤에 뽑은 후보를 올리지 못했다(실패 {bad[0].get('failed', '?')}건 {bad[0].get('err') or ''}). "
                           ".night.log 끝줄과 .canonicalize.log 를 본다")
        return True, f"밤 읽기: {(now - last) / HOUR:.0f}시간 전, 세션 {good[-1].get('read')}개 읽고 후보 {good[-1].get('drafts')}건"
    if now - row_time(nights[-1]) > NIGHTLY_HOURS * HOUR:
        return True, "밤 읽기: 야간 작업이 돌지 않아 함께 멈췄다"
    if not worked(max(last, now - 3 * 24 * HOUR)):
        return True, "밤 읽기: 그동안 읽을 만한 세션이 없었다"
    since = f"마지막 성공 {(now - last) / HOUR:.0f}시간 전" if last else "성공한 적 없음"
    why = (rows[-1].get("err") if rows else "") or nights[-1].get("night_err") or "까닭 기록 없음"
    return False, (f"일한 세션은 있는데 밤에 대화를 읽지 못했다({since}, {str(why).strip()[:120]}). "
                   ".night.log 끝줄과 .nightly.out 을 보고, claude 로그인과 구독 한도를 확인한다")


def worked(since):
    """그 뒤에 읽을 만한 일을 한 세션이 있나. 고르는 규칙은 밤 읽기의 것을 그대로 쓴다."""
    import importlib.util
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("night_read", os.path.join(os.path.dirname(os.path.realpath(__file__)), "night-read.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.worked_since(since)


def check_hook_errors(now):
    """소환 훅이 삼킨 예외. 훅은 고장나도 조용히 끝나므로 이 기록이 유일한 흔적이다."""
    found = []
    for line in tail_lines(os.path.join(INBOX, ".recall.log"), RECALL_TAIL):
        if "훅오류" not in line:
            continue
        m = HOOK_FAIL.match(line)
        # 평가기·테스트가 일부러 낸 고장은 뺀다
        if m and not (m.group(3) or "").startswith(("eval", "test")) and now - epoch(m.group(1)) <= RECENT_HOURS * HOUR:
            found.append(m.group(2))
    text = f"소환 훅 오류 {len(found)}건(최근 {RECENT_HOURS}시간)"
    if len(found) < HOOK_ERRORS:
        return True, text
    return False, f"{text}, 마지막은 {found[-1]}. .recall.log 에서 '훅오류' 줄을 본다"


def check_backup(now):
    """GitHub 비공개 저장소 백업이 끊겼나. push 실패는 야간 결과를 바꾸지 않아 여기서 안 보면 아무도 모른다.

    성공한 적이 없으면 그 칸이 처음 나온 때부터 센다. 꺼진 채 도는 것(off)도 끊긴 것이다.
    """
    if not kit_paths.load_config()["backup"]:
        return True, "GitHub 백업: 꺼져 있음"
    rows = [r for r in json_rows(os.path.join(INBOX, ".nightly.log")) if r.get("sync")]
    if not rows:
        return True, "GitHub 백업: 야간 기록이 아직 없음"
    good = [r for r in rows if r["sync"] == "ok"]
    ago = (now - row_time((good or rows)[-1 if good else 0])) / HOUR
    if ago <= BACKUP_HOURS:
        return True, f"GitHub 백업: 마지막 성공 {ago:.0f}시간 전" if good else f"GitHub 백업: 아직 성공 없음({rows[-1]['sync']})"
    return False, (f"GitHub 백업이 {ago / 24:.0f}일째 안 됐다(마지막 상태 {rows[-1]['sync']}). "
                   "저장소에서 git push 를 해 보고 .nightly.out 의 실패 글을 본다")


def check_sensitive(now):
    """정본화·야간이 민감정보를 만났다고 남긴 줄. 주제에 값이 섞였을 수 있어 화면에 옮기지 않고 볼 곳만 알린다."""
    where = []
    for name in (".nightly.log", ".canonicalize.log"):
        n = sum(1 for r in json_rows(os.path.join(INBOX, name))
                if filled(r.get("sensitive")) and now - row_time(r) <= RECENT_HOURS * HOUR)
        if n:
            where.append(f"{name} {n}건")
    if not where:
        return True, f"민감정보 신호 없음(최근 {RECENT_HOURS}시간)"
    return False, f"노트에 민감정보가 있다는 기록: {', '.join(where)}. 그 줄의 sensitive 와 원본 노트를 본다"


CHECKS = (("pending", check_pending), ("nightly", check_nightly), ("night-read", check_night), ("hook-error", check_hook_errors),
          ("backup", check_backup), ("sensitive", check_sensitive))


def run_checks():
    """[(종류, 정상인가, 문장)]. 점검 하나가 죽어도 나머지는 돈다 — 죽은 것은 그 자체가 문제로 올라간다."""
    now, out = time.time(), []
    for kind, fn in CHECKS:
        try:
            ok, text = fn(now)
        except Exception as e:
            kind, ok, text = "checker:" + kind, False, crash_text(kind, e)
        out.append((kind, ok, text))
    return out


def crash_text(where, err):
    """점검기 자신의 고장. 예외 문구에는 파일 내용이 섞일 수 있어 종류와 위치만 적는다."""
    tb = err.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    return f"점검기가 고장났다({where}: {type(err).__name__}, {tb.tb_lineno if tb else '?'}번째 줄)"


# ───────────── 하루 한 번 ─────────────

def claim(kinds):
    """이 화면 종류에서 오늘 아직 안 띄운 것만 돌려주고, 띄운 것으로 적는다.

    세션 여러 개가 함께 시작하면 읽고 쓰는 사이가 겹쳐 같은 알림이 여러 번 뜨거나 서로의 기록을 지운다. 그래서 상태 파일이
    있는 폴더를 잠근다(잠금용 파일을 따로 만들지 않으려고). 1초 안에 못 잡으면 그냥 진행한다 — 중복이 침묵보다 낫다.
    """
    today = datetime.date.today().isoformat()
    fd = oscompat.open_folder_lock(os.path.dirname(os.path.abspath(STATE)))
    try:
        for _ in range(20):
            try:
                if oscompat.try_lock(fd):
                    break
            except OSError:
                pass
            time.sleep(0.05)
        try:
            with open(STATE, encoding="utf-8") as f:
                st = json.load(f)
            shown = st["shown"] if st["date"] == today else {}
            seen = list(shown.get(SURFACE, []))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            shown, seen = {}, []      # 없거나 깨졌다. 한 번 더 띄우고 새로 쓴다
        new = [k for k in kinds if k not in seen]
        if new:
            shown[SURFACE] = seen + new
            tmp = f"{STATE}.tmp{os.getpid()}"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"date": today, "shown": shown}, f, ensure_ascii=False)
            oscompat.replace(tmp, STATE)
        return new
    finally:
        oscompat.unlock_close(fd)


def notify(problems):
    """[(종류, 문장)] 가운데 오늘 처음인 것을 한 줄 JSON 으로 낸다."""
    try:
        new = claim([k for k, _ in problems])
    except Exception as e:
        # 적을 수 없으면 매번 뜬다. 알림이 사라지는 쪽보다 낫고, 이유를 같이 보인다
        problems = problems + [("checker:state", crash_text("상태 파일", e))]
        new = [k for k, _ in problems]
    lines = [text for k, text in problems if k in new]
    if lines:
        print(json.dumps({"systemMessage": "LLM Wiki 점검\n" + "\n".join("- " + t for t in lines)
                          + f"\n로그는 {INBOX} 에 있다. 전체 결과: wiki health"}))


def main():
    # 무인 자식(정본화·야간·캡처 판정)에는 볼 사람이 없다 — 다른 위키 훅과 같은 가드
    if os.environ.get("WIKI_AUTOCAPTURE"):
        return
    if "--print" in sys.argv[1:]:
        for _, ok, text in run_checks():
            sys.stdout.buffer.write(f"[{'정상' if ok else '문제'}] {text}\n".encode("utf-8"))
        return
    if not kit_paths.ready() or not kit_paths.attended():
        return
    problems = [(k, text) for k, ok, text in run_checks() if not ok]
    if problems:
        notify(problems)


if __name__ == "__main__":
    try:
        main()
        sys.stdout.flush()
    except Exception as e:
        try:
            notify([("checker", crash_text("main", e))])
            sys.stdout.flush()
        except Exception:
            pass
    sys.exit(0)      # 세션 시작을 막지 않는다
