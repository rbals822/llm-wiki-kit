#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Role: drafts/ 의 후보 가운데 다른 세션에서 또 나왔거나 AI 가 찾아서 열어 본 것을 raw/inbox 로 올려 정본화하고, 30일 넘게 그대로인 것은 치운다
Key Features: 올릴 까닭 판정(두 번째 경험·열어 봄), 하룻밤 상한, 정본화까지 마치고 실패하면 후보로 되돌림, archive/drafts/ 로 옮기기, --dry-run
Dependencies: scripts/night-read.py(기록·잠금·비슷한 노트), scripts/canonicalize.py(명령으로 부른다), scripts/note_schema.py·note_similar.py
Notes:
  - 야간 락을 잡기 **전에** 돈다. 정본화는 야간 락이 있으면 물러나고, 스스로 락을 잡고 커밋한다.
  - 올린 노트를 `pending` 으로 남기지 않는다. 남기면 야간이 그 노트 때문에 매일 큰 AI 실행을 부른다(headless_reason=pending).
    정본화가 안 되면 다시 후보로 돌려놓고 다음 밤에 또 해 본다. 도중에 죽어 inbox 에 남은 것은 다음 실행이 먼저 처리한다.
  - 후보를 지우지 않는다. 옮기기만 한다. 옛 자리의 삭제를 커밋에 넣는 일은 nightly.sh 가 맡는다.
  - 비슷한 기존 노트가 같은 세션의 것이면 두 번째 경험이 아니다(night-read.other_session).
사용: draft-promote.py [--max 10] [--dry-run]
"""
import argparse
import collections
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
import importlib.util  # noqa: E402
import note_similar  # noqa: E402
from kit_paths import WIKI as ROOT  # noqa: E402
import oscompat  # noqa: E402

_spec = importlib.util.spec_from_file_location("night_read", os.path.join(SCRIPTS, "night-read.py"))
night = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(night)

INBOX, DRAFTS, ARCHIVE = night.INBOX, os.path.join(ROOT, "drafts"), os.path.join(ROOT, "archive", "drafts")
CANON_LOG = os.path.join(INBOX, ".canonicalize.log")
MAX_PROMOTE = 10
KEEP_DAYS = 30           # 이만큼 지나도 다시 안 나오고 안 읽힌 후보는 치운다
RECENT_DAYS = 2          # 낮에 블록으로 저장된 노트가 옛 후보와 같은 교훈인지 볼 범위
BATCH = 2                # 정본화 한 번에 넘길 노트 수. 하나씩 넘기는 것보다 노트당 비용이 40% 적다
CANON_SEC = 480          # 정본화 하나의 상한. 그 안의 헤드리스 제한(300초)과 후처리보다 길다
TOTAL_SEC = 900          # 이 뒤로는 새 정본화를 시작하지 않는다. 야간은 여기에 CANON_SEC 를 더한 것보다 오래 기다린다 —
                         # 정본화를 도중에 끊으면 반쯤 고친 페이지가 남아 야간이 그대로 커밋한다
LOCK_WAIT = float(os.environ.get("WIKI_NIGHT_LOCK_WAIT", "30"))       # 낮의 정본화가 도는 중일 때 기다리는 간격


def set_field(path, key, value):
    """frontmatter 한 줄을 바꾼다. value 가 None 이면 뺀다."""
    with open(path, encoding="utf-8") as f:
        head, body = f.read().split("\n---\n", 1)
    line = re.compile(rf"^{key}:.*(?:\n|\Z)", re.M)
    head = line.sub("" if value is None else lambda m: f"{key}: {value}\n", head + "\n", count=1).rstrip("\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(head + "\n---\n" + body)
    oscompat.replace(tmp, path)


def field(path, key):
    try:
        with open(path, encoding="utf-8") as f:
            m = re.search(rf"^{key}:[ \t]*(.*?)[ \t]*$", f.read(6000).split("\n---\n", 1)[0], re.M)
        return m[1] if m else ""
    except OSError:
        return ""


def reasons(pool, drafts, opened, today):
    """{후보 stem: (까닭, 함께 올릴 상대)}. 까닭은 opened 또는 again."""
    out = {}
    for n in drafts:
        if any(sid != n["session"] for sid in opened.get(n["stem"], {}).get("by", ())):
            out[n["stem"]] = ("opened", "")
    recent = (today - datetime.timedelta(days=RECENT_DAYS)).isoformat()
    by_key = {n["key"]: n for n in pool.notes}
    mine = {n["stem"]: n for n in drafts}

    def pair(a, b):
        for x, y in ((a, b), (b, a)):
            if x["stem"] in mine:
                out.setdefault(x["stem"], ("again", y["key"]))

    # 후보는 저장할 때 적어 둔 similar 로 본다. 밤마다 모든 쌍을 다시 재면 후보가 쌓일수록 느려진다
    for n in drafts:
        for key, score in note_similar.marked_similar(field(n["path"], "similar")):
            other = by_key.get(key)
            if score >= night.SIMILAR and other and night.other_session(n, other):
                pair(n, other)
    for n in pool.notes:
        if n["stem"] not in mine and n["day"] >= recent and n["status"] != "superseded":
            for score, other in pool.like(n, night.SIMILAR):
                if other["stem"] in mine and night.other_session(n, other):
                    pair(n, other)
    return out


def batches(chosen, why):
    """서로 비슷한 것끼리 붙여 BATCH 개씩 묶는다. 함께 넘겨야 한 주장으로 합쳐진다."""
    order, left = [], list(chosen)
    while left:
        n = left.pop(0)
        order.append(n)
        mate = next((m for m in left if m["key"] == why[n["stem"]][1]), None)
        if mate:
            left.remove(mate)
            order.append(mate)
    return [order[i:i + BATCH] for i in range(0, len(order), BATCH)]


def canon_cost(since, stems):
    """이 실행이 부른 정본화의 비용 합. 같은 때 낮의 정본화가 돌았을 수 있어 노트 이름으로 가린다."""
    usd = 0
    try:
        with open(CANON_LOG, "rb") as f:
            f.seek(max(0, os.path.getsize(CANON_LOG) - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return 0
    for line in lines:
        try:
            r = json.loads(line)
            if r["ts"] >= since and stems & set(r.get("notes") or ()):
                usd += r.get("cost_usd") or 0
        except (ValueError, KeyError, TypeError):
            continue
    return round(usd, 3)


def canonicalize(paths, end):
    """정본화 한 번. 다른 정본화가 도는 중이면 조금 기다렸다 다시 한다."""
    for _ in range(4):
        try:
            subprocess.run([sys.executable or "python3", os.path.join(SCRIPTS, "canonicalize.py"), *paths], cwd=ROOT, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=CANON_SEC)
        except (OSError, subprocess.SubprocessError):
            return
        held = os.path.exists(os.path.join(INBOX, ".canonicalize.lock"))
        if not held or time.time() + LOCK_WAIT > end or all(field(p, "status") != "pending" for p in paths):
            return
        time.sleep(LOCK_WAIT)


def raise_up(n):
    """후보를 inbox 로 옮긴다 → 새 경로. 같은 이름이 있으면 None."""
    dst = os.path.join(INBOX, n["stem"] + ".md")
    if os.path.exists(dst):
        return None
    set_field(n["path"], "status", "pending")
    # 후보에만 있던 이름이 남으면 점검기가 없는 노트를 가리킨다고 알린다
    near = [f"{k} {s}" for k, s in note_similar.marked_similar(field(n["path"], "similar")) if k in n["known"]]
    if field(n["path"], "similar"):
        set_field(n["path"], "similar", f"[{', '.join(near)}]" if near else None)
    os.rename(n["path"], dst)
    return dst


def put_back(path):
    """정본화가 안 된 노트를 후보로 되돌린다."""
    os.makedirs(DRAFTS, exist_ok=True)
    set_field(path, "status", "draft")
    os.rename(path, os.path.join(DRAFTS, os.path.basename(path)))


def recover():
    """앞 실행이 도중에 죽어 inbox 에 pending 으로 남은 밤 노트를 후보로 되돌린다."""
    n = 0
    for name in os.listdir(INBOX):
        p = os.path.join(INBOX, name)
        if name.endswith(".md") and field(p, "origin") == "night" and field(p, "status") == "pending":
            put_back(p)
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description="다시 나오거나 쓰인 후보를 올리고 오래된 후보를 치운다")
    ap.add_argument("--max", type=int, default=MAX_PROMOTE)
    ap.add_argument("--dry-run", action="store_true", help="무엇을 올리고 치울지만 보인다")
    a = ap.parse_args()
    lock = night.take_lock(night.LOCK)
    if not lock:
        print("다른 밤 읽기가 돌고 있다", file=sys.stderr)
        return 3
    t0, now = time.time(), datetime.datetime.now().astimezone()
    end, today, rec, err = t0 + TOTAL_SEC, now.date(), {}, ""

    def stop(signum, frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, stop)
    moved, tried = [], set()
    try:
        if not a.dry_run:
            rec["recovered"] = recover()
        pool = night.Pool([INBOX, DRAFTS])
        drafts = [n for n in pool.notes if n["path"].startswith(DRAFTS + os.sep) and n["status"] == "draft"]
        why = reasons(pool, drafts, night.load_state(night.STATE)["opened"], today)
        ready = sorted((n for n in drafts if n["stem"] in why), key=lambda n: (why[n["stem"]][0] != "opened", n["day"], n["stem"]))
        old = [n for n in drafts if n["stem"] not in why and n["day"] < (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()]
        known = {n["key"] for n in pool.notes if n["path"].startswith(INBOX + os.sep)} | {n["key"] for n in ready[:a.max]}
        rec.update(drafts=len(drafts), ready=len(ready), why=dict(collections.Counter(why[n["stem"]][0] for n in ready)),
                   promoted=0, failed=0, archived=0, cost_usd=0)
        if a.dry_run:
            for n in ready[:a.max]:
                print("올림", why[n["stem"]][0], n["stem"], why[n["stem"]][1])
            for n in old:
                print("치움", n["stem"])
            return 0
        for group in batches(ready[:a.max], why):
            if time.time() > end:
                break
            moved = [p for p in (raise_up({**n, "known": known}) for n in group) if p]
            if moved:
                tried |= {os.path.basename(p)[:-3] for p in moved}
                canonicalize(moved, end)
            for p in moved:
                if field(p, "status") == "pending":
                    put_back(p)
                    rec["failed"] += 1
                else:
                    rec["promoted"] += 1
            moved = []
        for n in old:
            os.makedirs(ARCHIVE, exist_ok=True)
            dst = os.path.join(ARCHIVE, n["stem"] + ".md")
            if not os.path.exists(dst):
                shutil.move(n["path"], dst)
                rec["archived"] += 1
        rec["cost_usd"] = canon_cost(now.replace(tzinfo=None).isoformat(timespec="seconds"), tried)
    except SystemExit:
        err = "끊김"
    except Exception as e:
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        err = f"{type(e).__name__} {tb.tb_lineno}번째 줄"
    for p in moved:                             # 끊긴 자리에서 inbox 에 남은 것
        if field(p, "status") == "pending":
            put_back(p)
    result = "fail" if err or (rec["failed"] and not rec["promoted"]) else "ok"
    night.jlog(night.LOG, step="promote", started=now.isoformat(timespec="seconds"),
               finished=datetime.datetime.now().astimezone().isoformat(timespec="seconds"), result=result, err=err, **rec, elapsed_s=round(time.time() - t0))
    print(f"후보 올리기 {result}: 후보 {rec.get('drafts', 0)} · 올림 {rec.get('promoted', 0)} · 실패 {rec.get('failed', 0)} · 치움 {rec.get('archived', 0)} {err}")
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
