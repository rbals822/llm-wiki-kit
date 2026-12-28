#!/usr/bin/env python3
"""
Role: 위키 폴더와 사용자 설정이 어디 있는지 정하는 한 곳. 스크립트와 훅이 모두 이 파일을 쓴다
Key Features: 설정 읽기·쓰기, 위키 폴더 찾기, 제외 폴더 판정, 프로젝트 이름, 사람이 보는 세션인지 판정
Dependencies: 표준 라이브러리만
Notes:
  - 도구(플러그인 폴더)와 지식(위키 폴더)은 다른 곳에 있다. 플러그인 폴더는 업데이트마다 바뀌므로 거기에 아무것도 쓰지 않는다.
  - 위키 폴더를 찾는 순서: 환경 변수 LLM_WIKI_DIR → 이 파일의 윗폴더가 위키면 그곳(시험용 사본) → 설정 파일 → ~/llm-wiki
  - 설정 파일이 없으면 아직 설정하지 않은 것이다. 훅은 그때 아무것도 저장하지 않는다(ready).
  - 훅이 부르므로 python 3.9 에서 돌아야 하고, 읽다가 실패해도 예외를 올리지 않는다.
사용: python3 kit_paths.py wiki | get <키>
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import oscompat  # noqa: E402

oscompat.utf8_streams()      # 모든 훅과 스크립트가 이 파일을 부르므로 여기서 한 번만 맞춘다

HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("LLM_WIKI_CONFIG_DIR") or os.path.join(HOME, ".config", "llm-wiki")
CONFIG = os.path.join(CONFIG_DIR, "config.json")
KIT_LINK = os.path.join(CONFIG_DIR, "kit")      # 지금 설치된 플러그인 폴더를 가리키는 링크. 야간 실행이 이 길로 도구를 찾는다
LABEL = "com.llm-wiki-kit.nightly"
PLIST = os.path.join(HOME, "Library", "LaunchAgents", LABEL + ".plist")
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_WIKI = os.path.join(HOME, "llm-wiki")
DEFAULTS = {"wiki": DEFAULT_WIKI, "exclude": [], "nightly": False, "nightly_at": "22:00", "night_read": False, "backup": False}

# 사람이 앞에 있는 화면. `claude -p` 같은 자동 실행(sdk-*)에 안내를 넣으면 그 결과물이 바뀐다
ATTENDED = {"cli", "claude-desktop", "claude-vscode"}


def load_config():
    """설정. 파일이 없거나 깨졌으면 기본값."""
    out = dict(DEFAULTS)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            got = json.load(f)
        out.update({k: v for k, v in got.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    except (OSError, ValueError, AttributeError):
        pass
    return out


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = f"{CONFIG}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump({k: cfg[k] for k in DEFAULTS}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    oscompat.replace(tmp, CONFIG)


def wiki_dir():
    if os.environ.get("LLM_WIKI_DIR"):
        return os.path.abspath(os.path.expanduser(os.environ["LLM_WIKI_DIR"]))
    if os.path.isdir(os.path.join(KIT, "raw", "inbox")):
        return KIT
    return os.path.abspath(os.path.expanduser(load_config()["wiki"]))


WIKI = wiki_dir()
INBOX = os.path.join(WIKI, "raw", "inbox")


def ready():
    """설정을 마쳤나. 아니면 훅은 조용히 끝난다."""
    return os.path.isdir(INBOX) and (os.path.isfile(CONFIG) or bool(os.environ.get("LLM_WIKI_DIR")) or WIKI == KIT)


def attended():
    """사람이 보는 세션인가. LLM_WIKI_HEADLESS=1 이면 자동 실행도 그렇게 본다."""
    if os.environ.get("WIKI_AUTOCAPTURE"):
        return False
    return os.environ.get("CLAUDE_CODE_ENTRYPOINT") in ATTENDED or os.environ.get("LLM_WIKI_HEADLESS") == "1"


def wiki_cmd():
    """안내문에 적을 명령. 같은 이름의 다른 `wiki` 가 PATH 에 있으면 그쪽이 먼저 불리므로 이 도구의 전체 경로를 적는다."""
    mine = os.path.join(KIT, "bin", "wiki")
    found = shutil.which("wiki")
    # Windows 에서는 같은 폴더의 wiki.cmd 가 찾아지므로 파일이 아니라 폴더를 견준다
    ours = not found or same_path(os.path.dirname(os.path.realpath(found))) == same_path(os.path.dirname(mine))
    return "wiki" if ours else shlex.quote(oscompat.slash(mine))


def same_path(p):
    """견줄 수 있는 꼴. 맥의 한글 폴더 이름은 자모가 풀려 오기도 하고, Windows 는 `\\` 와 `/`, 대소문자가 섞여 온다."""
    return oscompat.slash(os.path.normcase(unicodedata.normalize("NFC", os.path.realpath(os.path.expanduser(p))))).rstrip("/")


def excluded(cwd, folders=None):
    """사용자가 뺀 폴더(또는 그 아래)인가. 어디인지 모르면 뺀다 — 남기면 안 되는 것을 남기는 쪽이 더 나쁘다."""
    if not cwd:
        return True
    folders = load_config()["exclude"] if folders is None else folders
    if not folders:
        return False
    here = [same_path(cwd), same_path(main_worktree(cwd))]
    return any((h + "/").startswith(same_path(f) + "/") for h in here for f in folders if isinstance(f, str) and f)


CWD = re.compile(rb'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')


def excluded_talk(path, folders=None):
    """제외 폴더에서 한 적이 있는 대화 기록인가. 읽지 못하면 뺀다."""
    folders = load_config()["exclude"] if folders is None else folders
    if not folders:
        return False
    try:
        with open(path, "rb") as f:
            seen = {m for line in f for m in CWD.findall(line)}
        return any(excluded(json.loads(c), folders) for c in seen)
    except (OSError, ValueError):
        return True


def main_worktree(p):
    """git 워크트리면 본체 폴더로 접는다. 같은 프로젝트가 워크트리마다 다른 이름으로 갈리지 않게 한다."""
    try:
        r = subprocess.run(["git", "-C", p, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, encoding="utf-8", timeout=2)
        common = r.stdout.strip()
        if r.returncode == 0 and common.endswith("/.git"):
            return common[:-len("/.git")]
    except (OSError, subprocess.SubprocessError):
        pass
    return p


def project_name(cwd):
    """작업 폴더 → 프로젝트 이름. git 저장소면 저장소 폴더 이름, 아니면 그 폴더 이름. 홈이나 최상위면 None."""
    if not cwd:
        return None
    root = oscompat.slash(main_worktree(cwd)).rstrip("/")
    if not root or same_path(root) == same_path(HOME):
        return None
    name = re.sub(r"\s+", " ", unicodedata.normalize("NFC", os.path.basename(root))).strip()
    return name or None


if __name__ == "__main__":
    if sys.argv[1:] == ["wiki"]:
        print(WIKI)
    elif len(sys.argv) == 3 and sys.argv[1] == "get" and sys.argv[2] in DEFAULTS:
        v = load_config()[sys.argv[2]]
        print(int(v) if isinstance(v, bool) else v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
