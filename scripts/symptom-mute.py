#!/usr/bin/env python3
"""
Role: 되풀이되는 오류 문구 목록(wiki/_generated/symptom-mute.json)을 만든다. 훅 둘은 이 목록의 문구를 띄우지 않고 기록만 한다
Key Features: 최근 14일에 5세션 넘게 오류로 나온 문구를 고름, 바꿔치기 저장, 한 줄 요약
Dependencies: 표준 라이브러리, scripts/symptom-replay.py(대화 기록 재생), scripts/recall_text.py, wiki/_generated/symptoms.json,
  ~/.claude/projects/**/*.jsonl(읽기만)
Notes:
  - 알림 기록(.recall.log)이 아니라 **대화 기록에서 오류로 나온 것**을 센다. 알림으로 세면 빼는 순간 0 이 되어 다음 날 다시 들어온다.
  - 여러 번 알려도 되풀이된 문구는 알림이 아니라 설정이나 훅으로 막을 일이다. 이 목록이 "막을 것" 후보다.
  - 볼 기록이나 문구가 하나도 없으면 있던 목록을 지키고 종료 코드 1 로 끝난다. 빈 목록으로 덮으면 뺀 알림이 한꺼번에 되살아난다.
Usage: python3 scripts/symptom-mute.py [--out 파일]
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import WIKI as ROOT  # noqa: E402
import oscompat  # noqa: E402
GEN = os.path.join(ROOT, "wiki", "_generated")
DAYS = 14
MAX_SESSIONS = 5        # 이보다 많은 세션에서 나오면 뺀다


def load_replay():
    """이름에 하이픈이 있어 importlib 로 부른다. scripts/ 에 .pyc 를 남기지 않는다."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("symptom_replay", os.path.join(os.path.dirname(os.path.abspath(__file__)), "symptom-replay.py"))
    mod = sys.modules["symptom_replay"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 맥의 multiprocessing 은 자식에서 이 파일을 다시 불러온다. 여기서 이름을 등록해 두지 않으면 자식이 재생 함수를 못 찾는다
symptom_replay = load_replay()


def pick(items, count):
    """집계 → 뺄 문구들. 많은 세션에서 나온 것부터."""
    path = {it["s"]: it["p"] for it in items}
    rows = [{"s": s, "p": path[s], "sessions": len(c["오류세션"]), "times": c["오류"]}
            for s, c in count.items() if len(c["오류세션"]) > MAX_SESSIONS]
    return sorted(rows, key=lambda r: (-r["sessions"], r["s"]))


def main():
    ap = argparse.ArgumentParser(description="되풀이되는 오류 문구 목록을 만든다")
    ap.add_argument("--symptoms", default=os.path.join(GEN, "symptoms.json"))
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--out", default=os.path.join(GEN, "symptom-mute.json"))
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    with open(a.symptoms, encoding="utf-8") as f:
        items = json.load(f)["items"]
    calls, _, count = symptom_replay.replay(items, a.projects, DAYS, a.jobs)
    if not items or not calls:
        sys.exit(f"되풀이 문구 목록을 바꾸지 않았다: 문구 {len(items)}개, 대화 기록의 Bash 결과 {calls}건")
    rows = pick(items, count)
    tmp = f"{a.out}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"v": 1, "made": datetime.date.today().isoformat(), "items": rows}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    oscompat.replace(tmp, a.out)
    print(f"되풀이 문구 {len(rows)}개를 알림에서 뺀다(최근 {DAYS}일, {MAX_SESSIONS}세션 초과, 문구 {len(items)}개 중)")


if __name__ == "__main__":
    main()
