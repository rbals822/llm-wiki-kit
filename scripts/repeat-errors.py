#!/usr/bin/env python3
"""
Role: 최근 대화 기록의 도구 오류를 틀로 묶어 여러 세션에서 되풀이된 것을 마크다운 표로 낸다. 야간이 주간 점검 날 리포트에 붙인다
Key Features: 성공으로 표시된 출력의 오류 문구까지 셈, 값·경로·식별자를 자리표로 바꿈, 위키에 그 문구가 있는지로 예방·적재 후보 구분
Dependencies: 표준 라이브러리만. 입력 ~/.claude/projects/*/*.jsonl, wiki/, raw/inbox/
Notes:
  - LLM 을 부르지 않는다. 읽기 전용이고 표준 출력에만 쓴다.
  - 출력은 GitHub 에 올라간다. 그래서 원문은 어디에도 찍지 않고 틀만 낸다. 자리표를 넣은 뒤에도 경로나 긴 식별자가 남은 틀은 통째로 뺀다.
    따옴표 없이 문장에 섞인 사람 이름은 규칙으로 못 거른다. 5세션 이상 같은 틀이어야 실리므로 드물지만 0 은 아니다.
  - 성공으로 표시된 출력은 줄 첫머리의 정해진 꼴만 센다. 파일을 읽은 출력에는 "error" 가 흔해서, 읽는 명령이면 셸이 직접 낸 문구와
    잘림 안내만 본다. zsh 글롭 실패의 88% 가 성공으로 표시됐다.
  - 세션을 이어 받으면 앞 기록이 새 파일에 복사된다. 도구 호출 id 로 한 번만 센다.
  - 서브에이전트 기록(하위 폴더)은 보지 않는다.
"""
import argparse
import collections
import concurrent.futures
import datetime
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import WIKI as ROOT, excluded_talk  # noqa: E402
import oscompat  # noqa: E402
PROJECTS = os.path.expanduser("~/.claude/projects")
MIN_SESSIONS, MAX_ROWS, WIDTH = 5, 20, 110
WORKERS = 4

SHELL = re.compile(r"^(?:\(eval\):\d+: .+|Output too large \(.+)$", re.M)
STRICT = re.compile(
    r"^(?:\(eval\):\d+: .+|Output too large \(.+|(?:zsh|bash|sh|/bin/\w+): .+|fatal: .+|error(?:\[\w+\])?: .+|npm (?:ERR!|error) .+"
    r"|(?:[\w.]+\.)?[A-Z]\w*(?:Error|Exception): .+"
    r"|[\w./-]+: .*(?:No such file or directory|command not found|Permission denied|(?:illegal|invalid|unrecognized) (?:option|argument)).*)$", re.M)
LOOSE = re.compile(r"^.*(?:error|errno|not found|denied|failed|cannot|unable|invalid|timed out|exceed|refused|not allowed|없습니다|실패|차단).*$", re.I | re.M)
READS = re.compile(r"(?:^|[;&|(]\s*|\bxargs\s+)(?:cat|head|tail|sed|awk|grep|rg|less|jq|nl|bat|git\s+(?:-\S+\s+\S+\s+)*(?:show|log|diff|grep|blame))\b")
GATE = re.compile(r"hook error|permission for this action|denied by|deny rule|auto mode|user doesn't want|rejected", re.I)
LEFTOVER = re.compile(r"@[\w-]+\.\w|/(?:Users|home|private|var)\b|[A-Za-z0-9_\-]{24,}")
HOLE = re.compile(r"<(?:url|메일|q|p|v|id|n)>")

MASKS = [(re.compile(p), r) for p, r in (
    (r"\x1b\[[0-9;]*[A-Za-z]", ""),
    (r"</?[a-z_-]+>", " "),                                    # <tool_use_error> 같은 겉껍질
    (r"\b[a-z][a-z0-9+.-]*://\S+", "<url>"),
    (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<메일>"),
    (r"(no matches found|command not found|No module named|Unknown skill)(:?) .+$", r"\1\2 <v>"),
    (r"「[^」]*」?|“[^”]*”?|‘[^’]*’?", "<q>"),
    (r"(?<!\w)(['\"`])(?:(?!\1).)*(?:\1(?!\w)|$)", "<q>"),    # 닫히지 않은 따옴표는 줄 끝까지. don't 의 ' 는 낱말 안이라 건너뛴다
    (r"\$\{?\w+\}?", "<v>"),
    (r"(?<![\w<])--?[A-Za-z][\w-]*(?:=\S+)?", "<v>"),          # 명령 옵션
    (r"(?<![\w.])(?:[A-Z]:\\|~?/|\.{1,2}/)[^\s,;:)\]]*(?:[ ][^\s,;:)\]]*/[^\s,;:)\]]*)*", "<p>"),
    (r"[\w가-힣.@~+-]+/[^\s,;:)\]]+", "<p>"),
    (r"(?<!\w)[\w가-힣*-]+\.[a-z][a-z0-9]{0,5}\b(?!\()", "<p>"),
    (r"\b(\w+)=\S+", r"\1=<v>"),
    (r"(?<!\w)[@#][\w가-힣-]+", "<id>"),
    (r"(?<![\w-])\w+(?:-\w+)+(?![\w-]*:)", "<id>"),            # 뒤에 콜론이 오는 것은 훅·명령의 이름이라 남긴다
    (r"\b\w*_\w+\b", "<id>"),
    (r"\b[a-z]+[A-Z]\w*\b", "<id>"),
    (r"\b\w*\d\w*\b", "<n>"),
    (r"(<n>)(?:[.,:x-]?<n>)+", r"\1"),
    (r"\s+", " "),
)]


def template(line):
    """오류 한 줄 → 틀. 값이 남았을 수 있으면 빈 글."""
    line = line[:600]
    for pattern, to in MASKS:
        line = pattern.sub(to, line)
    line = line.strip()
    if LEFTOVER.search(line) or len(HOLE.sub("", line).strip(" .:()[]-")) < 8:
        return ""
    if len(line) > WIDTH:
        line = line[:WIDTH].rsplit(" ", 1)[0] + " …"
    return line


def error_lines(text, is_error, command):
    """결과 하나에서 오류 줄. command 는 Bash 가 아니면 None."""
    if is_error:
        body = re.sub(r"^Exit code \d+\n?", "", text)[:20000]
        found = STRICT.findall(body) if command is None or not READS.search(command) else SHELL.findall(body)
        if not found:
            m = LOOSE.search(body[:4000]) or re.search(r"^.{8,}$", body, re.M)
            found = [m.group(0)] if m else []
        return found
    if command is None:
        return []
    return (SHELL if READS.search(command) else STRICT).findall(text[:20000])


def scan(path, since):
    """대화 기록 하나 → [(도구 호출 id, 세션, 오류로 표시됐나, 틀들)] 과 오류로 표시된 결과 수."""
    out, commands = [], {}
    session = os.path.basename(path)[:-6]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                use = '"tool_use"' in line and '"Bash"' in line
                if not use and '"tool_result"' not in line:
                    continue
                try:
                    d = json.loads(line)
                    blocks = d["message"]["content"]
                    when = d.get("timestamp") or ""
                except (ValueError, KeyError, TypeError):
                    continue
                if d.get("type") not in ("user", "assistant") or not isinstance(blocks, list):
                    continue
                for b in blocks:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use" and b.get("name") == "Bash":
                        commands[b.get("id")] = str((b.get("input") or {}).get("command", ""))
                    if b.get("type") != "tool_result" or when < since:
                        continue
                    c = b.get("content")
                    text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    bad = bool(b.get("is_error"))
                    kinds = {t for t in map(template, error_lines(text, bad, commands.get(b.get("tool_use_id")))) if t}
                    if bad or kinds:
                        out.append((b.get("tool_use_id"), session, bad, sorted(kinds)))
    except OSError:
        pass
    return out


def load_wiki():
    """[(파일 이름, 소문자 글)]. 정리된 페이지를 노트보다 앞에 둔다."""
    out = []
    for folder in ("wiki/entities", "wiki/concepts", "wiki/topics", "raw/inbox"):
        for p in sorted(glob.glob(os.path.join(glob.escape(ROOT), folder, "*.md"))):
            try:
                with open(p, encoding="utf-8") as f:
                    out.append((oscompat.rel(p, ROOT), re.sub(r"\s+", " ", f.read()).lower()))
            except (OSError, UnicodeDecodeError):
                continue
    return out


def in_wiki(tpl, wiki):
    """틀의 고정된 부분이 위키 글에 있으면 그 파일. 문장이 길면 이어진 다섯 낱말만 같아도 있다고 본다."""
    parts = [p.strip(" .:()[],…-").lower() for p in HOLE.split(tpl)]
    part = max(parts, key=len)
    if len(part) < 12:
        return ""
    words = part.split()
    wanted = [part] + [w for w in (" ".join(words[i:i + 5]) for i in range(len(words) - 4)) if len(w) >= 20]
    return next((name for w in wanted for name, text in wiki if w in text), "")


def report(rows, days, sessions, n_bad, n_masked, wiki, min_sessions):
    """리포트에 붙는 마크다운."""
    hits = sorted((k for k in rows if len(rows[k]["s"]) >= min_sessions), key=lambda k: (-len(rows[k]["s"]), -rows[k]["n"], k))
    lines = [f"- 최근 {days}일, 기록 {sessions}개, 오류로 표시된 결과 {n_bad}건. {min_sessions}세션 이상 되풀이된 틀 {len(hits)}종.",
             "- 위키에 있는 문구는 예방 후보(설정·훅으로 막을 것), 없는 문구는 적재 후보다. 거절은 위키가 아니라 그 훅이나 권한 규칙에서 고칠 일이다."]
    if n_masked:
        lines.append(f"- 값이 남았을 수 있어 싣지 않은 오류 {n_masked}건.")
    if not hits:
        return "\n".join(lines)
    lines += ["", "| 세션 | 횟수 | 성공으로 표시 | 틀 | 구분 | 위키 |", "|---:|---:|---:|---|---|---|"]
    for k in hits[:MAX_ROWS]:
        page = in_wiki(k, wiki)
        kind = ("예방 후보" if page else "적재 후보") + (" · 거절" if GATE.search(k) else "")
        shown = k.replace("`", "'").replace("|", "¦")
        lines.append(f"| {len(rows[k]['s'])} | {rows[k]['n']} | {rows[k]['ok']} | `{shown}` | {kind} | {page or '-'} |")
    if len(hits) > MAX_ROWS:
        lines += ["", f"(뒤의 {len(hits) - MAX_ROWS}종은 줄였다)"]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="되풀이된 도구 오류를 틀로 묶어 표로 낸다")
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--min-sessions", type=int, default=MIN_SESSIONS)
    ap.add_argument("--projects", default=PROJECTS, help="대화 기록 폴더(시험용)")
    args = ap.parse_args()
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=args.days)
    since = start.strftime("%Y-%m-%dT%H:%M:%S")
    files = []
    for p in glob.glob(os.path.join(glob.escape(args.projects), "*", "*.jsonl")):
        try:
            if os.path.getmtime(p) >= start.timestamp() and not excluded_talk(p):
                files.append(p)
        except OSError:
            continue
    if not files:
        sys.exit("대화 기록이 없다")
    rows = collections.defaultdict(lambda: {"s": set(), "n": 0, "ok": 0})
    seen, n_bad, n_masked = set(), 0, 0
    with concurrent.futures.ProcessPoolExecutor(WORKERS) as pool:
        for found in pool.map(scan, files, [since] * len(files), chunksize=4):
            for call, session, bad, kinds in found:
                if call in seen:
                    continue
                seen.add(call)
                n_bad += bad
                n_masked += bad and not kinds
                for k in kinds:
                    r = rows[k]
                    r["s"].add(session)
                    r["n"] += 1
                    r["ok"] += not bad
    print(report(rows, f"{args.days:g}", len(files), n_bad, n_masked, load_wiki(), args.min_sessions))


if __name__ == "__main__":
    main()
