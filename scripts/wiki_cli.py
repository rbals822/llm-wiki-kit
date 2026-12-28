#!/usr/bin/env python3
"""
Role: `wiki` 명령의 본체. 찾기와 설정(위키 폴더·야간 정리·밤 읽기·백업·제외 폴더)을 맡는다
Key Features: find, setup, status, nightly on|off|status|run, night-read on|off, backup on|off, exclude add|remove|list, health
Dependencies: kit_paths.py, wiki-search.py, build-triggers.py, wiki-health.py, nightly.sh, templates/, launchctl(맥 전용), git
Notes:
  - setup 은 여러 번 불러도 된다. 이미 있는 파일은 덮지 않는다.
  - 야간 예약은 ~/.config/llm-wiki/kit 링크로 도구를 찾는다. 플러그인 폴더의 경로는 업데이트마다 바뀐다.
  - 물어보지 않는다. 묻는 일은 setup 스킬이 맡는다.
"""
import argparse
import os
import plistlib
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kit_paths  # noqa: E402
import oscompat  # noqa: E402

FIND_HELP = '쓰는 법: wiki find "이제 하려는 일" "쓰려는 방법이나 명령" "여기서 틀리기 쉬운 점" "제품 이름과 영어 표현"'
TEMPLATES = os.path.join(kit_paths.KIT, "templates")


def fail(msg):
    print(msg, file=sys.stderr)
    return 1


def python(name, *args):
    """같은 폴더의 스크립트를 부른다 → 종료 코드."""
    return subprocess.run([sys.executable or "python3", os.path.join(HERE, name), *args]).returncode


# ---------- 설정 ----------

def risky_place(path):
    """자동 동기화되거나 예약 실행이 못 읽는 자리면 까닭을 준다."""
    p = kit_paths.same_path(path) + "/"
    low = p.lower()
    home = kit_paths.same_path(kit_paths.HOME)
    if any(x in low for x in ("/library/mobile documents/", "/library/cloudstorage/", "/dropbox/", "/onedrive")):
        return "자동 동기화 폴더라 파일이 충돌할 수 있습니다"
    if not oscompat.WINDOWS and any(p.startswith(f"{home}/{x}/") for x in ("Desktop", "Documents", "Downloads")):
        return "맥이 이 폴더의 예약 실행을 막을 수 있고, iCloud 로 동기화되고 있을 수 있습니다"
    return ""


def make_wiki(path):
    """빈 위키 틀을 만든다. 있는 파일은 그대로 둔다 → 새로 만든 파일 수."""
    made = 0
    for folder in ("raw/inbox", "wiki/entities", "wiki/concepts", "wiki/topics", "wiki/sources", "wiki/conflicts", "wiki/_generated", "drafts"):
        os.makedirs(os.path.join(path, folder), exist_ok=True)
    for folder, _, names in os.walk(TEMPLATES):
        for name in names:
            rel = oscompat.rel(os.path.join(folder, name), TEMPLATES)
            # 점으로 시작하는 이름은 저장소의 설정으로 읽힐 수 있어 템플릿에서는 다른 이름으로 둔다
            dst = os.path.join(path, ".gitignore" if rel == "gitignore" else rel)
            if not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(os.path.join(folder, name), dst)
                made += 1
    return made


def git(path, *args):
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, encoding="utf-8")


def setup(a):
    for tool in ("git", "claude"):
        if not shutil.which(tool):
            return fail(f"{tool} 명령이 없습니다. 먼저 설치하세요.")
    path = os.path.abspath(os.path.expanduser(a.dir or kit_paths.load_config()["wiki"]))
    if os.path.exists(path) and not os.path.isdir(path):
        return fail(f"폴더가 아닙니다: {path}")
    if os.path.isdir(path) and os.listdir(path) and not os.path.isdir(os.path.join(path, "raw", "inbox")):
        return fail(f"비어 있지 않은 폴더입니다: {path}\n빈 폴더나 새 경로를 고르세요.")
    os.makedirs(path, exist_ok=True)
    made = make_wiki(path)
    top = git(path, "rev-parse", "--show-toplevel").stdout.strip()
    if not top or kit_paths.same_path(top) != kit_paths.same_path(path):
        if git(path, "init", "-q").returncode:
            return fail(f"git 저장소를 만들지 못했습니다: {path}")
        if oscompat.WINDOWS:
            git(path, "config", "core.autocrlf", "false")       # 되돌릴 때 줄바꿈이 바뀌면 안 고친 노트까지 바뀐 것으로 보인다
    # 정본화는 바뀐 것만 되돌리려고 git 을 쓴다. 이름이 없는 PC 에서도 커밋되게 이 저장소에만 적는다
    for key, value in (("user.name", "llm-wiki"), ("user.email", "llm-wiki@localhost")):
        if not git(path, "config", key).stdout.strip():
            git(path, "config", key, value)
    cfg = kit_paths.load_config()
    cfg["wiki"] = path
    kit_paths.save_config(cfg)
    link_kit()
    env = dict(os.environ, LLM_WIKI_DIR=path)
    built = subprocess.run([sys.executable or "python3", os.path.join(HERE, "build-triggers.py")], env=env, capture_output=True, text=True, encoding="utf-8")
    if built.returncode:
        return fail("색인을 만들지 못했습니다.\n" + built.stderr[-500:])
    if git(path, "rev-parse", "-q", "--verify", "HEAD").returncode:
        git(path, "add", "-A")
        done = git(path, "commit", "-q", "-m", "빈 위키를 만들었다")
        if done.returncode:
            return fail("첫 커밋을 하지 못했습니다.\n" + (done.stderr or done.stdout)[-500:])
    print(f"위키 폴더: {path}" + (f" (파일 {made}개를 새로 만듦)" if made else " (이미 있던 위키를 그대로 씀)"))
    why = risky_place(path)
    if why:
        print(f"주의: {why}. 다른 자리를 권합니다(예: ~/llm-wiki).")
    print("새 세션부터 규칙이 들어가고 노트가 저장됩니다.")
    return 0


def link_kit():
    """야간 실행이 도구를 찾는 링크를 지금 자리로 맞춘다."""
    if oscompat.WINDOWS:
        return              # 야간 예약이 없어 쓰는 곳이 없고, 링크를 만들 권한도 보통 없다
    link = kit_paths.KIT_LINK
    os.makedirs(os.path.dirname(link), exist_ok=True)
    tmp = f"{link}.tmp{os.getpid()}"
    os.symlink(kit_paths.KIT, tmp)
    oscompat.replace(tmp, link)


def need_setup():
    return 0 if kit_paths.ready() else fail("아직 설정 전입니다. Claude Code 에서 /llm-wiki:setup 을 실행하거나 `wiki setup` 을 부르세요.")


# ---------- 야간 정리 ----------

def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, encoding="utf-8")


def loaded():
    return sys.platform == "darwin" and launchctl("print", f"gui/{os.getuid()}/{kit_paths.LABEL}").returncode == 0


def plist(cfg):
    """예약 파일의 내용. PATH 는 지금 claude·python3·git 이 있는 자리를 앞에 둔다. 예약 실행은 로그인 셸의 PATH 를 받지 못한다."""
    hour, minute = map(int, cfg["nightly_at"].split(":"))
    out = os.path.join(cfg["wiki"], "raw", "inbox", ".nightly.out")
    dirs = [os.path.dirname(p) for p in (shutil.which("claude"), shutil.which("node"), sys.executable, shutil.which("git")) if p]
    env = {"PATH": ":".join(dict.fromkeys(dirs + ["/usr/bin", "/bin", "/usr/sbin", "/sbin"])), "HOME": kit_paths.HOME,
           "LANG": os.environ.get("LANG") or "ko_KR.UTF-8"}
    for key in ("LLM_WIKI_CONFIG_DIR", "CLAUDE_CONFIG_DIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return {"Label": kit_paths.LABEL, "ProgramArguments": ["/bin/bash", os.path.join(kit_paths.KIT_LINK, "scripts", "nightly.sh")],
            "WorkingDirectory": cfg["wiki"], "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "StandardOutPath": out, "StandardErrorPath": out, "EnvironmentVariables": env, "ProcessType": "Background", "Nice": 5}


def nightly(a):
    cfg = kit_paths.load_config()
    if a.action == "off":
        # 도구를 지운 뒤에도 끌 수 있게 설정을 확인하지 않는다
        if sys.platform == "darwin":
            launchctl("bootout", f"gui/{os.getuid()}/{kit_paths.LABEL}")
            if os.path.exists(kit_paths.PLIST):
                os.remove(kit_paths.PLIST)
        cfg["nightly"] = False
        kit_paths.save_config(cfg)
        if loaded():
            return fail("예약이 아직 남아 있습니다. `launchctl list | grep llm-wiki` 를 확인하세요.")
        print("야간 정리를 껐습니다. 노트 저장과 찾기는 그대로 됩니다.")
        return 0
    if need_setup():
        return 1
    if a.action == "status":
        print(f"야간 정리: {'켜짐, 매일 ' + cfg['nightly_at'] if cfg['nightly'] else '꺼짐'}"
              + ("" if cfg["nightly"] == loaded() else " (설정과 실제 예약이 다릅니다. 다시 켜거나 끄세요)"))
        print(f"밤 읽기: {'켜짐' if cfg['night_read'] else '꺼짐'}" + (" (야간 정리가 꺼져 있어 돌지 않음)" if cfg["night_read"] and not cfg["nightly"] else ""))
        return 0
    if a.action == "run" and oscompat.WINDOWS:
        return fail("야간 정리는 아직 Windows 에서 돌지 않습니다. 노트 저장과 찾기는 그대로 됩니다.")
    if a.action == "run":
        return subprocess.run(["/bin/bash", os.path.join(HERE, "nightly.sh")]).returncode
    if sys.platform != "darwin":
        return fail("야간 예약은 아직 맥에서만 됩니다. 손으로 돌리려면 `wiki nightly run` 을 부르세요.")
    at = a.at or cfg["nightly_at"]
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", at)
    if not m:
        return fail(f"시각을 24시간제 HH:MM 으로 적으세요: {at}")
    cfg.update(nightly=True, nightly_at=f"{int(m[1]):02d}:{m[2]}")
    link_kit()
    os.makedirs(os.path.dirname(kit_paths.PLIST), exist_ok=True)
    with open(kit_paths.PLIST, "wb") as f:
        plistlib.dump(plist(cfg), f)
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{kit_paths.LABEL}")
    got = launchctl("bootstrap", domain, kit_paths.PLIST)
    if got.returncode and not loaded():
        os.remove(kit_paths.PLIST)
        return fail("예약하지 못했습니다.\n" + (got.stderr or got.stdout).strip())
    kit_paths.save_config(cfg)
    print(f"야간 정리를 켰습니다. 매일 {cfg['nightly_at']} 에 돕니다. 그때 PC 가 켜져 있어야 하고 내 Claude 사용량을 씁니다.")
    return 0


# ---------- 나머지 ----------

def switch(key, on, name):
    if need_setup():
        return 1
    cfg = kit_paths.load_config()
    if key == "backup" and on:
        remote = git(cfg["wiki"], "remote", "get-url", "origin")
        if remote.returncode:
            return fail("연결된 저장소가 없습니다. **비공개** GitHub 저장소를 만들어 위키 폴더에서 연결하고 한 번 push 한 뒤 다시 켜세요.\n"
                        f"  cd \"{cfg['wiki']}\" && git remote add origin <주소> && git push -u origin HEAD")
        print("주의: 이 저장소가 비공개인지 직접 확인하세요. 위키에는 업무 내용이 들어 있습니다.")
    cfg[key] = on
    kit_paths.save_config(cfg)
    print(f"{name}: {'켜짐' if on else '꺼짐'}")
    if on and not cfg["nightly"]:
        print("야간 정리가 꺼져 있어 아직 돌지 않습니다. `wiki nightly on --at 22:00` 으로 켜세요.")
    return 0


def exclude(a):
    if need_setup():
        return 1
    cfg = kit_paths.load_config()
    if a.action != "list":
        if not a.folder:
            return fail("폴더를 적으세요.")
        path = os.path.abspath(os.path.expanduser(a.folder))
        left = [f for f in cfg["exclude"] if kit_paths.same_path(f) != kit_paths.same_path(path)]
        cfg["exclude"] = left + ([path] if a.action == "add" else [])
        kit_paths.save_config(cfg)
    print("제외 폴더: " + (", ".join(cfg["exclude"]) or "없음"))
    return 0


def status():
    if need_setup():
        return 1
    cfg = kit_paths.load_config()
    notes = sum(n.endswith(".md") for n in os.listdir(kit_paths.INBOX))
    pages = sum(len([n for n in os.listdir(os.path.join(kit_paths.WIKI, "wiki", d)) if n.endswith(".md")])
                for d in ("entities", "concepts", "topics") if os.path.isdir(os.path.join(kit_paths.WIKI, "wiki", d)))
    print(f"위키 폴더: {kit_paths.WIKI}\n노트 {notes}건, 페이지 {pages}개")
    nightly(argparse.Namespace(action="status"))
    print(f"GitHub 백업: {'켜짐' if cfg['backup'] else '꺼짐'}\n제외 폴더: {', '.join(cfg['exclude']) or '없음'}")
    return 0


def main():
    if sys.argv[1:2] == ["find"]:
        words = [w for w in sys.argv[2:] if w != "--"]
        if not words or words[0] in ("-h", "--help"):
            print(FIND_HELP, file=sys.stdout if words else sys.stderr)
            return 0 if words else 2
        return need_setup() or python("wiki-search.py", "--", *words)
    ap = argparse.ArgumentParser(prog="wiki", description="내 PC 의 개인 LLM Wiki", epilog=FIND_HELP)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="명령")
    sub.add_parser("find", help="위키에서 찾는다")
    p = sub.add_parser("setup", help="위키 폴더를 만들고 켠다")
    p.add_argument("--dir", help="노트와 페이지를 저장할 폴더(기본 ~/llm-wiki)")
    sub.add_parser("status", help="지금 설정을 본다")
    p = sub.add_parser("nightly", help="야간 자동 정리")
    p.add_argument("action", choices=("on", "off", "status", "run"))
    p.add_argument("--at", help="도는 시각, 24시간제 HH:MM")
    for name, text in (("night-read", "그날 대화를 읽어 후보 노트를 남기는 밤 읽기"), ("backup", "내 비공개 GitHub 저장소로 백업")):
        p = sub.add_parser(name, help=text)
        p.add_argument("action", choices=("on", "off"))
    p = sub.add_parser("exclude", help="저장하지도 읽지도 않을 폴더")
    p.add_argument("action", choices=("add", "remove", "list"))
    p.add_argument("folder", nargs="?")
    sub.add_parser("health", help="고장난 것이 있는지 본다")
    a = ap.parse_args()
    if a.cmd == "setup":
        return setup(a)
    if a.cmd == "nightly":
        return nightly(a)
    if a.cmd == "night-read":
        return switch("night_read", a.action == "on", "밤 읽기")
    if a.cmd == "backup":
        return switch("backup", a.action == "on", "GitHub 백업")
    if a.cmd == "exclude":
        return exclude(a)
    if a.cmd == "health":
        return need_setup() or python("wiki-health.py", "--print")
    return status()


if __name__ == "__main__":
    sys.exit(main())
