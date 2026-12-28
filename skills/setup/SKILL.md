---
name: setup
description: LLM Wiki 를 처음 설정하거나 설정을 바꾼다. 위키 폴더, 야간 자동 정리(On/Off·시각), 밤 읽기, 제외 폴더, GitHub 백업을 정한다. "/llm-wiki:setup", "위키 설정해줘", "야간 정리 켜줘/꺼줘", "야간 정리 시간 바꿔줘", "이 폴더는 위키에 저장하지 마" 에 쓴다.
---

# LLM Wiki 설정

모든 설정은 Bash 의 `wiki` 명령으로 한다. 설정 파일을 직접 고치지 않는다.

먼저 `command -v wiki` 를 본다. `${CLAUDE_PLUGIN_ROOT}/bin/wiki` 가 아니면 이름이 같은 다른 명령이다. 그때는 아래의 `wiki` 를 모두 이 전체 경로로 바꿔 부른다.

## 처음 설정

1. `wiki status` 를 부른다. 이미 설정돼 있으면 지금 값을 보이고 무엇을 바꿀지 묻는다.
2. 저장 전에 알려야 할 것을 먼저 말한다:
   - 앞으로 Claude Code 로 하는 대화에서 배울 만한 것이 나오면 이 PC 의 위키 폴더에 자동으로 저장된다.
   - 저장할 때마다 노트 내용이 Claude 로 전송돼 정리되고, 내 Claude 사용량을 쓴다.
   - 다른 사람에게는 공유되지 않는다. GitHub 백업은 직접 켰을 때만 한다.
3. `AskUserQuestion` 으로 한 번에 묻는다:
   - **위키 폴더**: `~/llm-wiki` (권장) / 직접 입력. 작업하는 프로젝트 폴더가 아니라 노트가 쌓일 폴더다. iCloud·Dropbox 처럼 자동 동기화되는 폴더, 데스크탑·문서 폴더는 피한다.
   - **야간 자동 정리**: 끔 (권장, 나중에 켤 수 있음) / 매일 22:00 / 다른 시각. 켜면 그 시각에 PC 가 켜져 있어야 하고 사용량을 쓴다. 맥에서만 된다.
   - **밤 읽기**: 끔 (권장) / 켬. 그날의 Claude Code 대화를 통째로 읽어 후보 노트를 남긴다. 사용량이 크고 야간 정리가 켜져 있어야 돈다.
   - **제외 폴더**: 없음 / 직접 입력. 거기서 한 대화는 저장하지도 읽지도 않는다.
4. 답대로 부른다. 고르지 않은 것은 부르지 않는다.

```bash
wiki setup --dir ~/llm-wiki
wiki nightly on --at 22:00
wiki night-read on
wiki exclude add ~/개인폴더
wiki status
```

5. `wiki status` 의 결과를 보이고, **새 세션부터** 적용된다고 알린다.

## 바꾸기

| 하려는 일 | 명령 |
|---|---|
| 야간 정리 켜기·시각 바꾸기 | `wiki nightly on --at 07:30` |
| 야간 정리 끄기 | `wiki nightly off` |
| 밤 읽기 | `wiki night-read on` / `off` |
| 폴더 제외 | `wiki exclude add <폴더>` / `remove` / `list` |
| GitHub 백업 | `wiki backup on` / `off`. 먼저 **비공개** 저장소를 만들어 연결해야 한다 |
| 고장 확인 | `wiki health` |

GitHub 저장소를 대신 만들거나 push 하지 않는다. 필요한 명령을 알려 주고 사용자가 정하게 한다.
