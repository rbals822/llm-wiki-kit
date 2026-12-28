#!/bin/sh
# Role: 이 PC 에서 진짜로 도는 파이썬으로 스크립트를 부른다. 훅·`wiki` 명령·스킬이 모두 이 길로 간다
# Notes:
#   - Windows 의 python3 는 Microsoft Store 를 여는 가짜일 때가 많다. 종료 코드 49 로 끝나고 입력을 읽지 않으므로 다음 이름을 부른다.
#     미리 시험하지 않는 까닭: 도구를 쓸 때마다 도는 훅이라 파이썬을 두 번 띄우면 그만큼 느려진다.
#   - 종료 코드 2 는 훅에서 "막기" 라는 뜻이다. 파이썬이 없다고 도구를 막지 않게 1 로 끝낸다.
# 사용: sh py.sh <스크립트.py> [인자…]
[ "${OS:-}" = "Windows_NT" ] || exec python3 "$@"
export PYTHONUTF8=1
for p in python python3 py; do
  command -v "$p" >/dev/null 2>&1 || continue
  "$p" "$@"
  rc=$?
  [ "$rc" -eq 49 ] || exit "$rc"
done
echo "LLM Wiki: 파이썬을 찾지 못했습니다. python.org 에서 Python 3.9 이상을 설치하고 PATH 에 넣으세요." >&2
exit 1
