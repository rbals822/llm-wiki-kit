#!/usr/bin/env python3
"""
Role: `.recall.log` 에서 읽힘률과 훅 상태를 세어 야간 리포트 「읽힘률」 절에 그대로 들어갈 bullet 블록을 만든다.
Key Features: 노트별 주입·읽힘 수(읽힘/주입 상위 5, 주입 20회 이상·읽힘 0), 리포트 날짜와 그 전날의 훅오류·lex=fallback 건수
Dependencies: stdlib 만. 입력 raw/inbox/.recall.log
Notes:
  - 야간 헤드리스에 Bash 가 없어 nightly.sh 가 이 출력을 프롬프트에 넣는다. 세는 정의는 이 파일이 정본이다.
  - 수는 `주입`·`읽힘` 줄에 파일명이 나온 횟수다. 툴주입·실패주입은 종류가 달라 세지 않고, `경로#anchor` 는 파일로 접는다.
  - `sid=eval…`·`sid=test…` 는 측정·시험 실행분이라 뺀다.
  - 읽기 전용이다. 어떤 파일도 쓰지 않는다.
"""
import argparse
import collections
import datetime
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import WIKI  # noqa: E402
DEFAULT_LOG = os.path.join(WIKI, "raw", "inbox", ".recall.log")
TOP_MIN, TOP_N = 5, 5            # 주입이 이보다 적으면 비율이 우연에 흔들린다
UNREAD_MIN, UNREAD_SHOW = 20, 10  # 안 읽힌 항목은 수십 건이라 건수와 앞 10건만 싣는다

LINE_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}\] ([^\s|]+)(.*)$")
SYNTHETIC_SID = re.compile(r"\bsid=(eval|test)")


def files_in(field):
    """`a.md#anchor, wiki/entities/b.md` → [a.md, b.md]. 옛 줄의 풀린 자모는 합쳐 한 이름으로 센다."""
    names = (os.path.basename(x.split("#")[0].strip()) for x in field.split(", "))
    return [unicodedata.normalize("NFC", n) for n in names if n.endswith(".md")]


def count(path, day):
    """로그 전체 → (주입 수, 읽힘 수, 최근 2일 훅오류, 최근 2일 lex=fallback)."""
    recent = {day.isoformat(), (day - datetime.timedelta(days=1)).isoformat()}
    injected, read, errors, fallback = collections.Counter(), collections.Counter(), 0, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = LINE_RE.match(line)
            if not m or SYNTHETIC_SID.search(line):
                continue
            date, kind, rest = m.groups()
            if kind not in ("주입", "읽힘", "훅오류"):
                continue
            # 주입: ` 3/6후보 | ent=… | 파일들 | sid=…` · 읽힘: ` | sid=… | 경로 | via=…` — 둘 다 세 번째 칸이 파일이다
            cells = rest.split(" | ")
            if kind == "훅오류":
                errors += date in recent
            elif len(cells) > 2:
                (injected if kind == "주입" else read).update(files_in(cells[2]))
            if kind == "주입" and "lex=fallback" in line:
                fallback += date in recent
    return injected, read, errors, fallback


def report(injected, read, errors, fallback):
    """리포트 절에 붙는 세 줄."""
    top = sorted((n for n in injected if injected[n] >= TOP_MIN and read[n]), key=lambda n: (-read[n] / injected[n], -injected[n], n))
    unread = sorted((n for n in injected if injected[n] >= UNREAD_MIN and not read[n]), key=lambda n: (-injected[n], n))
    shown = ", ".join(f"{n} 주입 {injected[n]}" for n in unread[:UNREAD_SHOW])
    more = f" — 상위 {UNREAD_SHOW}: " if len(unread) > UNREAD_SHOW else " — "
    return [
        f"- 상위 {TOP_N}: " + ("; ".join(f"{n} 주입 {injected[n]} / 읽힘 {read[n]}" for n in top[:TOP_N]) or "없음"),
        f"- 주입 {UNREAD_MIN}회 이상·읽힘 0: " + (f"{len(unread)}건{more}{shown}" if unread else "없음"),
        f"- 훅 상태(최근 2일): 훅오류 {errors}건 / lex=fallback {fallback}건",
    ]


def main():
    ap = argparse.ArgumentParser(description="야간 리포트의 읽힘률·훅 상태 (읽기 전용)")
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--date", type=datetime.date.fromisoformat, default=datetime.date.today(), help="리포트 날짜 (기본 오늘)")
    a = ap.parse_args()
    if not os.path.exists(a.log):
        print(f"- 상위 {TOP_N}: 로그 없음\n- 주입 {UNREAD_MIN}회 이상·읽힘 0: 로그 없음\n- 훅 상태(최근 2일): 로그 없음")
        return 0
    print("\n".join(report(*count(a.log, a.date))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
