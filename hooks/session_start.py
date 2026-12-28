#!/usr/bin/env python3
"""
Role: SessionStart 훅 — 위키 사용 규칙(rules.md)을 세션에 넣고, 야간 실행이 쓸 도구 위치를 새로 고친다
Key Features: 설정 전이면 설정하라는 안내 한 줄(하루 한 번), 설정 뒤에는 규칙 주입, 플러그인 업데이트 뒤 링크 갱신
Dependencies: scripts/kit_paths.py, rules.md
Notes:
  - 시작·이어 열기·/clear·압축 뒤에 모두 돈다. 압축으로 규칙이 빠져도 다시 들어간다.
  - 주입할 수 있는 글은 10,000자까지다. rules.md 를 늘릴 때 이 한도를 본다(tests 가 확인한다).
  - `claude -p` 같은 자동 실행에는 넣지 않는다. 답 끝에 노트 블록이 붙으면 그 출력을 읽는 스크립트가 깨진다.
"""
import datetime
import json
import os
import sys

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.append(os.path.join(KIT, "scripts"))
import kit_paths  # noqa: E402
import oscompat  # noqa: E402


def refresh_link():
    """설정 폴더의 kit 링크를 지금 플러그인 폴더로 맞춘다. 업데이트하면 플러그인 폴더의 경로가 바뀐다."""
    link = kit_paths.KIT_LINK
    if oscompat.WINDOWS:
        return                  # 야간 예약이 없어 쓰는 곳이 없고, 링크를 만들 권한도 보통 없다
    if os.path.islink(link) and os.readlink(link) == KIT:
        return
    if os.path.exists(link) and not os.path.islink(link):
        return                  # 사람이 만든 것은 건드리지 않는다
    os.makedirs(os.path.dirname(link), exist_ok=True)
    tmp = f"{link}.tmp{os.getpid()}"
    os.symlink(KIT, tmp)
    oscompat.replace(tmp, link)


def first_today():
    """설정 안내를 오늘 처음 하나."""
    mark, today = os.path.join(kit_paths.CONFIG_DIR, ".setup-notice"), datetime.date.today().isoformat()
    try:
        with open(mark, encoding="utf-8") as f:
            if f.read().strip() == today:
                return False
    except OSError:
        pass
    os.makedirs(kit_paths.CONFIG_DIR, exist_ok=True)
    with open(mark, "w", encoding="utf-8", newline="\n") as f:
        f.write(today)
    return True


def main():
    if not kit_paths.attended():
        return
    payload = json.load(sys.stdin)
    if not kit_paths.ready():
        if first_today():
            print(json.dumps({"systemMessage": (
                f"LLM Wiki: 위키 폴더({kit_paths.WIKI})가 없어 아무것도 저장하지 않습니다. 폴더를 옮겼다면 /llm-wiki:setup 으로 새 자리를 알려 주세요."
                if os.path.isfile(kit_paths.CONFIG) else
                "LLM Wiki: 아직 설정 전이라 아무것도 저장하지 않습니다. /llm-wiki:setup 을 한 번 실행하세요.")}))
        return
    try:
        refresh_link()
    except OSError:
        pass                    # 링크는 야간 실행만 쓴다. 규칙은 그대로 넣는다
    if kit_paths.excluded(payload.get("cwd")):
        return
    with open(os.path.join(KIT, "rules.md"), encoding="utf-8") as f:
        text = f.read().replace("{WIKI}", oscompat.slash(kit_paths.WIKI)).replace("`wiki find", f"`{kit_paths.wiki_cmd()} find")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass                    # 세션 시작을 막지 않는다
    sys.exit(0)
