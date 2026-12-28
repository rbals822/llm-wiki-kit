#!/usr/bin/env python3
"""
Role: 문구 일치 소환의 재생 시험 — 지난 대화 기록의 Bash 출력에 훅과 같은 규칙을 돌려 무엇이 떴을지 센다
Key Features: 뜬 건수·세션 수·문구별 건수(오류로 본 것 / 인용이라 거른 것), 세션당 항목 1회 적용, 씨앗 고정 표본 추출
Dependencies: 표준 라이브러리, scripts/recall_text.py(훅과 같은 판정 함수), ~/.claude/projects/**/*.jsonl(읽기만)
Notes:
  - 판정은 하지 않는다. 표본(`--sample-out`)을 사람이나 LLM 이 읽고 "오류로 나온 것 / 인용된 것" 을 가려야 정밀도가 나온다.
    표본에는 명령과 출력 일부가 그대로 들어가므로 저장소 밖에 쓴다.
  - 훅이 받지 못하는 결과는 뺀다. 권한 거절과 PreToolUse 훅의 차단은 명령이 실행되지 않아 Post 계열 훅이 불리지 않는다.
    오류 결과 가운데 `Exit code N` 으로 시작하는 것만 실행된 것이다.
  - 세션 예산은 흉내 내지 않는다(다른 통로가 쓴 양을 알 수 없다). 그래서 뜬 건수는 상한이다.
  - 이어서 연 대화는 앞 기록을 그대로 다시 담는다. 도구 호출 번호로 한 번만 센다.
  - 기록은 하루 수백 MB 라 줄을 글자로 먼저 거르고 여섯 갈래로 나눠 읽는다. 30일치가 10초 안팎이다.
Usage: python3 scripts/symptom-replay.py [--symptoms 파일] [--mute 파일] [--days 30] [--sample 60 --seed 7 --sample-out 파일]
"""
import argparse
import collections
import datetime
import glob
import json
import multiprocessing
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import WIKI as ROOT, excluded_talk  # noqa: E402
import recall_text

LINE_SHOWN = 260        # 표본에 싣는 출력 줄의 길이
CMD_SHOWN = 400


def result_text(rec, block):
    """대화 기록의 도구 결과 → (훅이 볼 글, 실패 통로인가). 훅이 받지 못하는 결과면 (None, …)."""
    res = rec.get("toolUseResult")
    if block.get("is_error"):
        body = block.get("content")
        if isinstance(body, list):
            body = "\n".join(b.get("text", "") for b in body if isinstance(b, dict))
        body = (body or "").lstrip()
        return (body if body.startswith("Exit code") else None), True
    if not isinstance(res, dict) or res.get("isImage"):
        return None, False
    return "\n".join(x for x in (res.get("stdout"), res.get("stderr")) if x and isinstance(x, str)), False


def scan(job):
    """기록 파일 묶음 → (본 결과 번호들, 문구가 든 결과 목록). 결과마다 문구별 오류/인용 판정을 단다."""
    paths, items, since = job
    calls, hits = set(), []
    for path in paths:
        cmds = {}
        try:
            f = open(path, "rb")
        except OSError:
            continue
        with f:
            for raw in f:
                use = b'"tool_use"' in raw and b'"Bash"' in raw
                if not use and b'"tool_result"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                content = (rec.get("message") or {}).get("content")
                for b in content if isinstance(content, list) else ():
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use" and b.get("name") == "Bash":
                        cmds[b["id"]] = str((b.get("input") or {}).get("command") or "")
                    elif b.get("type") == "tool_result" and b.get("tool_use_id") in cmds:
                        when = rec.get("timestamp") or ""
                        if when < since:
                            continue
                        text, failed = result_text(rec, b)
                        if text is None:
                            continue
                        cid = b["tool_use_id"]
                        calls.add(cid)
                        found = [it for it in items if it["s"] in text]
                        if not found:
                            continue
                        win, cmd = recall_text.symptom_window(text), cmds[cid]
                        shown = [it["s"] for it in recall_text.symptom_match(found, cmd, win)]
                        lines = {}
                        for s in shown:
                            i = win.find(s)
                            a = max(win.rfind("\n", 0, i) + 1, i - 120)
                            lines[s] = win[a:a + LINE_SHOWN].split("\n")[0]
                        hits.append({"id": cid, "sid": rec.get("sessionId") or "", "ts": when, "failed": failed,
                                     "cmd": cmd[:CMD_SHOWN], "shown": shown, "lines": lines,
                                     "quoted": [it["s"] for it in found if it["s"] in win and it["s"] not in shown],
                                     "outside": [it["s"] for it in found if it["s"] not in win]})
    return calls, hits


def transcripts(folder, days):
    """기간 안에 고쳐진 기록 파일. 큰 것부터."""
    limit = time.time() - days * 86400
    found = [(os.path.getsize(p), p) for p in glob.glob(os.path.join(folder, "**", "*.jsonl"), recursive=True)
             if os.path.getmtime(p) > limit and not excluded_talk(p)]
    return [p for _, p in sorted(found, reverse=True)]


def replay(items, folder, days, jobs=6, mute=()):
    """→ (본 Bash 결과 수, 뜬 것 목록, 문구별 집계). 세션마다 같은 항목은 한 번만 뜬다. mute 의 문구는 세기만 하고 띄우지 않는다."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    paths = transcripts(folder, days)
    jobs = max(1, jobs)
    groups = [g for g in (paths[k::jobs * 8] for k in range(jobs * 8)) if g]
    work = [(g, items, since) for g in groups]
    if jobs == 1:
        parts = list(map(scan, work))
    else:
        with multiprocessing.Pool(jobs) as pool:
            parts = pool.map(scan, work, chunksize=1)
    calls, hits = set(), {}
    for c, h in parts:
        calls |= c
        for x in h:
            hits.setdefault(x["id"], x)
    target = {it["s"]: it["p"] for it in items}
    count = collections.defaultdict(lambda: {"오류": 0, "인용": 0, "창밖": 0, "뜸": 0, "세션": set(), "오류세션": set()})
    seen, fired = set(), []
    for x in sorted(hits.values(), key=lambda x: (x["ts"], x["id"])):
        for key, name in (("shown", "오류"), ("quoted", "인용"), ("outside", "창밖")):
            for s in x[key]:
                count[s][name] += 1
                if key == "shown":
                    count[s]["오류세션"].add(x["sid"])
        # 훅과 같이 긴 문구부터, 이 세션에 아직 안 띄운 것 하나
        pick = next((s for s in x["shown"] if s not in mute and (x["sid"], target[s]) not in seen), None)
        if pick is not None:
            seen.add((x["sid"], target[pick]))
            count[pick]["뜸"] += 1
            count[pick]["세션"].add(x["sid"])
            fired.append({"id": x["id"], "sid": x["sid"], "ts": x["ts"], "via": "fail" if x["failed"] else "ok",
                          "s": pick, "p": target[pick], "cmd": x["cmd"], "line": x["lines"][pick]})
    return len(calls), fired, count


def main():
    ap = argparse.ArgumentParser(description="문구 일치 소환을 지난 대화 기록에 재생한다")
    ap.add_argument("--symptoms", default=os.path.join(ROOT, "wiki", "_generated", "symptoms.json"))
    ap.add_argument("--mute", help="빼 둔 문구 목록(symptom-mute.json). 주면 뺀 뒤에 남는 알림을 센다")
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--days", type=float, default=30)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--sample", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--sample-out", help="표본을 쓸 파일(JSON 줄). 명령과 출력이 들어가므로 저장소 밖에 둔다")
    a = ap.parse_args()
    with open(a.symptoms, encoding="utf-8") as f:
        items = json.load(f)["items"]
    if not items:
        sys.exit(f"증상 문구가 없다: {a.symptoms}")
    t0 = time.time()
    n, fired, count = replay(items, a.projects, a.days, a.jobs, recall_text.muted(a.mute) if a.mute else ())
    via = collections.Counter(x["via"] for x in fired)
    print(f"문구 {len(items)}개 | 최근 {a.days:g}일 Bash 결과 {n}건 | {time.time() - t0:.0f}초")
    print(f"뜸 {len(fired)}건 (성공으로 표시된 출력 {via['ok']} · 실패 {via['fail']}) | 세션 {len({x['sid'] for x in fired})}개")
    print("  뜸 세션 오류 인용 창밖 | 문구    (오류·인용은 세션당 1회를 적용하기 전의 결과 수)")
    for s, c in sorted(count.items(), key=lambda kv: (-kv[1]["뜸"], -kv[1]["인용"], kv[0])):
        print(f"{c['뜸']:4} {len(c['세션']):4} {c['오류']:4} {c['인용']:4} {c['창밖']:4} | {s}")
    if a.sample_out:
        pick = random.Random(a.seed).sample(fired, min(a.sample, len(fired)))
        with open(a.sample_out, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in pick)
        print(f"표본 {len(pick)}건 → {a.sample_out} (씨앗 {a.seed})")


if __name__ == "__main__":
    main()
