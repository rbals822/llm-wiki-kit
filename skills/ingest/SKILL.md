---
name: ingest
description: LLM Wiki 의 정리되지 않은(pending) 노트를 위키 페이지에 합친다. "/llm-wiki:ingest", "위키 정리해줘", "inbox 정리해줘", "pending 노트 처리해" 에 쓴다. 노트는 보통 저장 직후 자동으로 합쳐지므로 실패해서 남은 것이 있을 때 쓴다.
---

# 남은 노트 정리

노트는 저장 직후 자동으로 페이지에 합쳐진다. 이 스킬은 그때 실패해 `status: pending` 으로 남은 것을 처리한다.
중간에 확인을 받지 않는다. 결과는 커밋으로 남으니 `git show` 로 보고 되돌릴 수 있다.

## 절차

1. 자리와 남은 노트를 확인한다. 노트가 없으면 없다고 알리고 끝낸다.

```bash
W="$(sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/kit_paths.py" wiki)"; cd "$W" && git status --short | head
grep -l '^status: pending' raw/inbox/*.md
```

2. 노트를 2건씩 정본화한다. 한 번에 1~3분 걸린다. 합치기, 색인, 점검, 커밋을 이 명령이 다 한다.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/canonicalize.py" raw/inbox/<노트1>.md raw/inbox/<노트2>.md
```

3. 종료 코드가 1 이면 `raw/inbox/.canonicalize.log` 끝줄의 `stage` 를 본다.
   - `lock held`: 다른 정리가 도는 중이다. 끝난 뒤 다시 한다.
   - `lint`: `lint` 칸에 나온 막힌 까닭을 고치고 다시 한다.
   - `citations-lost`·`claims-lost`: 기존 지식이 사라질 뻔해서 되돌린 것이다. 다시 해 보고, 또 그러면 그 노트를 남겨 두고 알린다.
   - `headless`: Claude 로그인이나 사용 한도를 확인한다.
4. 처리한 수, 남은 수, 바뀐 페이지, 새로 생긴 `wiki/conflicts/` 의 `open` 항목을 보고한다.
