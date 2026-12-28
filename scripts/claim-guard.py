#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Role: 무인 실행 앞뒤의 위키를 견줘 노트 인용이나 주장이 사라졌는지 본다. 야간(nightly.sh)이 정본화와 같은 기준을 쓰게 하는 명령줄 입구
Key Features: save <파일> 로 지금 상태를 남기고, check <파일> 로 견준다
Dependencies: scripts/canonicalize.py(snapshot·compare)
Notes:
  - check 는 사라진 것이 있으면 exit 1 과 함께 JSON 한 줄(stage·lost)을 낸다. 비교 자체를 못 하면 exit 2 다 — 되돌릴 근거로 쓰지 않는다.
사용: python3 scripts/claim-guard.py save|check <파일>
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import canonicalize as canon  # noqa: E402


def main(argv):
    if len(argv) != 2 or argv[0] not in ("save", "check"):
        print("사용: claim-guard.py save|check <파일>", file=sys.stderr)
        return 2
    try:
        now = canon.snapshot()
        if argv[0] == "save":
            with open(argv[1], "w", encoding="utf-8", newline="\n") as f:
                json.dump(now, f, ensure_ascii=False, default=sorted)       # 집합은 목록으로
            return 0
        with open(argv[1], encoding="utf-8") as f:
            stage, rec = canon.compare(json.load(f), now)
    except Exception as e:
        print(f"비교 실패: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"stage": stage, **rec}, ensure_ascii=False))
    return 1 if stage else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
