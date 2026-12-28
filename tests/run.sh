#!/bin/bash
# Role: 테스트 파일을 함께 돌리고 실패한 것만 보여 준다
# Notes: 임시 폴더와 가짜 claude 만 쓴다. 진짜 위키·설정·네트워크에 닿지 않는다. 앞에 파일 이름을 주면 그것만 돌린다
cd "$(dirname "$0")" || exit 1
export PYTHONDONTWRITEBYTECODE=1
unset LLM_WIKI_DIR LLM_WIKI_CONFIG_DIR LLM_WIKI_HEADLESS WIKI_AUTOCAPTURE
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT
[ $# -gt 0 ] || set -- test_*.py
for t in "$@"; do
  ( python3 "$t" > "$OUT/$t.out" 2>&1 && echo ok > "$OUT/$t.ok" ) &
done
wait
bad=0
for t in "$@"; do
  if [ -f "$OUT/$t.ok" ]; then echo "통과  $t  $(grep '^Ran' "$OUT/$t.out")"
  else echo "실패  $t"; bad=1; tail -c "${TAIL:-6000}" "$OUT/$t.out"; fi
done
exit $bad
