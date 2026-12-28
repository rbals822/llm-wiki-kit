"""
Role: 정본화(scripts/canonicalize.py)와 야간(scripts/nightly.sh)을 임시 저장소에서 끝까지 돌리는 테스트
Key Features: 가짜 claude·임시 HOME, 커밋 내용, 실패 뒤 되돌리기·격리·색인 짝(야간·정본화), 한글 파일 이름, 락 충돌, 시나리오 병렬 실행
Dependencies: python3(stdlib unittest), git, bash
Notes:
  - 두 스크립트는 커밋하고 push 한다. **원격이 있거나 스크립트가 다른 위키를 보면 실행하지 않는다**(Env.guard).
    매 실행 직전에 다시 본다 — 환경을 만든 뒤 시나리오가 바꿨을 수 있다.
  - nightly.sh 는 PATH 앞에 $HOME/.local/bin 을 둔다. 임시 HOME 의 그 자리에 가짜 claude 와 가짜 sleep 을 놓는다
    (헤드리스 대기가 5초 단위 폴링이라 진짜 sleep 이면 시나리오마다 5초씩 든다). 진짜 claude 를 찾으면 실행하지 않는다.
  - 야간은 주간 점검 날이거나 pending 이 있을 때만 LLM 을 부른다. 여기의 야간 시나리오는 LLM 이 돈 실행을 보므로 Env 가 늘 부르게
    켜 둔다(WIKI_NIGHTLY_FORCE=1). 언제 부르는지는 test_nightly_limits.py 가 본다.
  - 시나리오는 setUpModule 에서 한꺼번에 병렬로 돌리고, 테스트는 남은 결과만 본다.
  - WIKI_SCRIPTS 로 다른 판의 scripts/ 를 지정할 수 있다 — 고치기 전 구현에서 무엇이 실패하는지 재는 용도.
"""
import concurrent.futures
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.environ.get("WIKI_SCRIPTS") or os.path.join(ROOT, "scripts")
FILES = ("canonicalize.py", "nightly.sh", "nightly-prompt.md", "build-triggers.py", "recall_text.py", "wiki-lint.py",
         "ingest-plan.py", "nightly-stats.py", "note_schema.py", "note_similar.py", "note-area.py",
         "claim-guard.py", "night-read.py", "draft-promote.py", "kit_paths.py", "oscompat.py", "privacy.py")
HEADLESS_SEC = 60        # 이 안에 안 끝나면 시나리오가 걸린 것이다

NOTE = """---
captured: 2026-01-01
domain: both
value: high
status: {status}
origin: manual
dedup_key: {key}
project: alpha
entities: [{ent}]
kind: platform
---

# {title}

본문.
"""
PAGE = """---
type: entity
domain: both
created: 2026-01-01
updated: 2026-01-01
{extra}---

# {name}

> 도구 요약

## 함정

- **{name} 에 대해 처음부터 있던 완결된 주장 한 문장** — 근거 ([[2026-01-01-base]])
"""
# 가짜 claude: PLAN 파일(JSON)에 적힌 대로 파일을 쓰고 끝난다. [[경로, 쓰기 방식, 글], ...]
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
prompt = sys.stdin.read()
home = os.environ["HOME"]
with open(home + "/calls", "a") as f: f.write("x\n")
with open(home + "/seen.json", "w", encoding="utf-8") as f:     # 마지막 호출이 받은 것
    json.dump({"args": sys.argv[1:], "prompt": prompt, "autocapture": os.environ.get("WIKI_AUTOCAPTURE"), "cwd": os.getcwd()}, f)
with open(home + "/plan.json", encoding="utf-8") as f: plan = json.load(f)
for path, mode, text in plan["writes"]:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, mode, encoding="utf-8") as f: f.write(text)
if plan.get("human"):       # 그 사이 사람이 한 일(셸 명령). 여기서 대신 실행하면 시간을 맞출 필요가 없다
    import subprocess
    subprocess.run(plan["human"], shell=True, check=True)
open(home + "/started", "w").close()
time.sleep(plan.get("wait", 0))
print(json.dumps({"result": plan.get("result", "가짜"), "total_cost_usd": 0, "num_turns": 1, "duration_ms": 1}))
sys.exit(plan.get("exit", 0))
'''


class Unsafe(Exception):
    """운영에 닿을 수 있어 실행을 거부했다."""


class Env:
    """임시 HOME 과 원격 없는 임시 저장소 하나."""

    def __init__(self, base, name):
        self.home, self.repo = os.path.join(base, name, "home"), os.path.join(base, name, "repo")
        os.makedirs(os.path.join(self.home, ".local/bin"))
        os.makedirs(os.path.join(self.home, "tmp"))
        os.makedirs(os.path.join(self.repo, "scripts"))
        for f in FILES:
            shutil.copy(os.path.join(SCRIPTS, f), os.path.join(self.repo, "scripts"))
        shutil.copy(os.path.join(ROOT, "templates/gitignore"), os.path.join(self.repo, ".gitignore"))
        self.tool("claude", FAKE.replace("/usr/bin/env python3", sys.executable))
        self.tool("sleep", "#!/bin/sh\nexec /bin/sleep 0.1\n")
        self.env = {"HOME": self.home, "TMPDIR": os.path.join(self.home, "tmp"), "LANG": "ko_KR.UTF-8",
                    "PATH": os.path.join(self.home, ".local/bin") + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                    "GIT_CONFIG_NOSYSTEM": "1", "WIKI_NIGHTLY_RETRY_WAIT": "0", "WIKI_NIGHTLY_FORCE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        with open(os.path.join(self.home, ".gitconfig"), "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.invalid\n")
        self.note("base", status="ingested")
        self.page("wiki/entities/tool.md")
        self.write("wiki/concepts/한글-원래-있던.md", PAGE.format(name="한글", extra=""))
        self.write("wiki/index.md", "# 목록\n")
        self.write("wiki/log.md", "# 기록\n")
        os.makedirs(os.path.join(self.repo, "wiki/_generated"))
        self.git("init", "-q", "-b", "main")
        self.guard()
        self.sh("python3", "scripts/build-triggers.py")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "시작")
        self.plan()

    def tool(self, name, text):
        p = os.path.join(self.home, ".local/bin", name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(p, 0o755)

    def write(self, rel, text, mode="w"):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, mode, encoding="utf-8") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.repo, rel), encoding="utf-8") as f:
            return f.read()

    def exists(self, rel):
        return os.path.exists(os.path.join(self.repo, rel))

    def note(self, key, status="pending", ent="tool"):
        rel = f"raw/inbox/2026-01-01-{key}.md"
        self.write(rel, NOTE.format(key=key, status=status, ent=ent, title=f"{key} 노트의 제목은 완결된 주장이다"))
        return rel

    def page(self, rel, extra=""):
        self.write(rel, PAGE.format(name=os.path.basename(rel)[:-3], extra=extra))

    def plan(self, *writes, **k):
        """다음 헤드리스가 할 일."""
        with open(os.path.join(self.home, "plan.json"), "w", encoding="utf-8") as f:
            json.dump({"writes": writes, **k}, f)
        for f in ("calls", "started"):
            p = os.path.join(self.home, f)
            if os.path.exists(p):
                os.remove(p)

    def sh(self, *cmd):
        return subprocess.run(cmd, cwd=self.repo, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=HEADLESS_SEC)

    def git(self, *a):
        r = self.sh("git", "-c", "core.quotepath=false", *a)
        if r.returncode:
            raise RuntimeError(f"git {a[0]}: {r.stderr}")
        return r.stdout

    def guard(self):
        """운영에 닿을 길이 남아 있으면 Unsafe."""
        if self.sh("git", "remote").stdout.strip():
            raise Unsafe("임시 저장소에 원격이 있다")
        top = self.sh("git", "rev-parse", "--show-toplevel").stdout.strip()
        if os.path.realpath(top or "/") != os.path.realpath(self.repo):
            raise Unsafe("임시 폴더가 자기 저장소가 아니다")
        found = self.sh("python3", "scripts/kit_paths.py", "wiki").stdout.strip()
        if os.path.realpath(found or "/") != os.path.realpath(self.repo):
            raise Unsafe("스크립트가 임시 폴더가 아닌 위키를 본다")
        if self.sh("/bin/bash", "-c", "command -v claude").stdout.strip() != os.path.join(self.home, ".local/bin/claude"):
            raise Unsafe("가짜 claude 가 먼저 잡히지 않는다")

    def canon(self, *notes):
        self.guard()
        return self.sh("python3", "scripts/canonicalize.py", *notes).returncode

    def nightly(self, *args):
        self.guard()
        return self.sh("/bin/bash", "scripts/nightly.sh", *args).returncode

    def last(self, log):
        return json.loads(self.read("raw/inbox/" + log).splitlines()[-1])

    def committed(self):
        return set(self.git("show", "--name-only", "--format=", "HEAD").split())

    def dirty(self):
        return set(self.git("status", "--porcelain", "--untracked-files=all").splitlines())

    def paired(self):
        """색인과 역색인이 같은 빌드의 것인가."""
        code = ("import json, sys; sys.path.insert(0, 'scripts'); import recall_text as r\n"
                "g = 'wiki/_generated/'; print(json.load(open(g + r.LEX_NAME))['key'] == r.index_key(json.load(open(g + 'triggers.json'))['notes']))")
        return self.sh("python3", "-c", code).stdout.strip() == "True"


CLAIM = "\n- **{} 에 대해 헤드리스가 새로 적은 완결된 주장 한 문장** — 근거 ([[2026-01-01-{}]])\n"
BAD = "supersedes: [없는-노트]\n"        # 없는 노트를 뒤집었다고 적으면 lint 가 막는다


def canon_ok(e):
    """한글 이름 새 페이지까지 만드는 정본화."""
    n = e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")],
           ["wiki/concepts/한글-새-페이지.md", "w", PAGE.format(name="한글 새", extra="")])
    return {"rc": e.canon(n), "files": e.committed(), "dirty": e.dirty(), "paired": e.paired(), "note": e.read(n),
            "log": e.last(".canonicalize.log")}


def night_blocked(e):
    """새 페이지가 lint 를 막는 야간 → 롤백·격리 → 다음 정본화와 다음 야간."""
    e.page("wiki/concepts/사람이-쓰던-것.md")          # 야간 전부터 있던 미추적 파일
    e.write("wiki/index.md", "사람이 고치던 줄\n", "a")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "base")],
           ["wiki/concepts/한글-원래-있던.md", "a", CLAIM.format("한글", "base")],
           ["wiki/concepts/새 이름 bad.md", "w", PAGE.format(name="bad", extra=BAD)],
           ["wiki/entities/new.md", "w", PAGE.format(name="new", extra="")],
           ["raw/inbox/2026-01-01-late.md", "w", NOTE.format(key="late", status="pending", ent="tool", title="야간 도중 들어온 노트의 제목이다")])
    r = {"rc": e.nightly(), "log": e.last(".nightly.log"), "dirty": e.dirty(), "paired": e.paired()}
    d = r["log"].get("quarantine_dir", "없음")
    r["kept"] = [e.exists(f"{d}/{f}") for f in ("wiki/concepts/새 이름 bad.md", "wiki/entities/new.md")]
    e.plan()
    r["next_canon"] = e.canon("raw/inbox/2026-01-01-late.md")
    r["next_night"] = e.nightly()
    r["ignored"] = not any("rejected" in f for f in e.git("ls-files").splitlines())
    return r


def night_cannot_move(e):
    """격리 폴더를 만들 수 없어도 나머지 롤백과 재빌드는 끝나야 한다."""
    e.write("raw/inbox/.nightly-rejected", "폴더 자리를 막은 파일\n")
    e.plan(["wiki/concepts/a-new.md", "w", PAGE.format(name="a-new", extra=BAD)],
           ["wiki/entities/tool.md", "a", CLAIM.format("tool", "base")])
    return {"rc": e.nightly(), "log": e.last(".nightly.log"), "dirty": e.dirty(), "paired": e.paired(), "page": e.read("wiki/entities/tool.md")}


HUMAN = "사람이 도중에 쓴 줄"


def copies(e, log):
    """격리 폴더에 남은 파일 → 내용."""
    top = os.path.join(e.repo, log.get("quarantine_dir") or "없음")
    out = {}
    for d, _, fs in os.walk(top):
        for f in fs:
            rel = os.path.relpath(os.path.join(d, f), top)
            out[rel] = e.read(os.path.join(log["quarantine_dir"], rel))
    return out


def night_human_edits(e):
    """야간 도중 사람이 페이지와 추적 중인 노트를 고치고, 다른 페이지의 이름을 바꿨다."""
    e.page("wiki/entities/old.md")
    e.git("add", "-A")
    e.git("commit", "-q", "-m", "페이지 하나 더")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "base")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra=BAD)],
           human=f"echo '{HUMAN}' | tee -a wiki/entities/tool.md >> raw/inbox/2026-01-01-base.md; git mv wiki/entities/old.md wiki/entities/moved.md")
    r = {"rc": e.nightly(), "log": e.last(".nightly.log"), "dirty": e.dirty()}
    return {**r, "copies": copies(e, r["log"]), "page": e.read("wiki/entities/tool.md")}


def night_glob(e):
    """새 파일 이름이 다른 파일에도 맞는 무늬다. 그 다른 파일은 사람이 야간 전부터 고치고 있었다."""
    e.page("wiki/concepts/a1.md")
    e.git("add", "-A")
    e.git("commit", "-q", "-m", "a1")
    e.write("wiki/concepts/a1.md", "사람이 고치던 줄\n", "a")
    e.plan(["wiki/concepts/a[1].md", "w", PAGE.format(name="a[1]", extra=BAD)])
    return {"rc": e.nightly(), "log": e.last(".nightly.log"), "human": e.read("wiki/concepts/a1.md"), "dirty": e.dirty()}


def night_git_stuck(e):
    """다른 git 이 죽으며 남긴 index.lock 때문에 되돌릴 수 없다."""
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "base")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra=BAD)],
           human="touch .git/index.lock")
    r = {"rc": e.nightly(), "log": e.last(".nightly.log")}
    os.remove(os.path.join(e.repo, ".git/index.lock"))
    return {**r, "dirty": e.dirty()}


def locks(e):
    """야간 락·살아 있는 정본화 락·야간끼리."""
    n, r = e.note("fresh"), {}
    for name, lock, age in (("night", ".nightly.lock", 0), ("live", ".canonicalize.lock", 200)):
        p = os.path.join(e.repo, "raw/inbox", lock)
        e.write("raw/inbox/" + lock, "x")
        os.utime(p, (time.time() - age,) * 2)
        r[name] = (e.canon(n), e.last(".canonicalize.log").get("result"), os.path.exists(p))
        if name == "night":
            r["nightly"] = (e.nightly(), e.last(".nightly.log").get("result"), os.path.exists(p))
        if os.path.exists(p):       # 락을 빼앗은 정본화는 끝나며 지운다
            os.remove(p)
    r["note"], r["called"] = e.read(n), os.path.exists(os.path.join(e.home, "calls"))
    return r


def night_ok(e):
    """평소 야간."""
    n = e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")],
           [n, "w", NOTE.format(key="fresh", status="ingested", ent="tool", title="fresh 노트의 제목은 완결된 주장이다")],
           ["wiki/_generated/nightly-2026-01-01.md", "w", "# 리포트\n"])
    return {"rc": e.nightly(), "log": e.last(".nightly.log"), "files": e.committed(), "dirty": e.dirty(), "paired": e.paired()}


def after_canon(e, note, rc):
    """정본화가 실패한 뒤의 모습."""
    return {"rc": rc, "log": e.last(".canonicalize.log"), "dirty": e.dirty(), "paired": e.paired(), "note": e.read(note),
            "lock": e.exists("raw/inbox/.canonicalize.lock")}


def canon_blocked(e):
    """정본화가 lint 를 막는 새 페이지를 만들었다 → 되돌리기 → 다른 노트의 정본화와 야간."""
    n, other = e.note("fresh"), e.note("other")
    e.page("wiki/concepts/사람이-쓰던-것.md")
    e.write("wiki/index.md", "사람이 고치던 줄\n", "a")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")],
           ["wiki/concepts/한글-원래-있던.md", "a", CLAIM.format("한글", "fresh")],
           ["wiki/index.md", "a", "헤드리스가 더한 줄\n"],
           ["wiki/concepts/새 이름 bad[1].md", "w", PAGE.format(name="bad", extra=BAD)])
    r = after_canon(e, n, e.canon(n))
    d = r["log"].get("quarantine_dir", "없음")
    r["moved"] = e.exists(f"{d}/wiki/concepts/새 이름 bad[1].md")
    r["copy"] = e.exists(f"{d}/wiki/entities/tool.md") and "헤드리스가 새로 적은" in e.read(f"{d}/wiki/entities/tool.md")
    r["index"] = e.read("wiki/index.md")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "other")])
    r["next_canon"], r["next_files"] = e.canon(other), e.committed()
    r["next_night"] = e.nightly()
    return r


def canon_headless_fails(e):
    """페이지를 고치다 죽은 헤드리스 → 같은 노트 재시도."""
    n = e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", "\n- **끊긴"], ["wiki/entities/half.md", "w", "---\n반쪽"], exit=1)
    r = after_canon(e, n, e.canon(n))
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")])
    r["retry"], r["files"], r["page"] = e.canon(n), e.committed(), e.read("wiki/entities/tool.md")
    return r


def canon_timeout(e):
    n = e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", "\n- **끊긴"], ["wiki/entities/half.md", "w", "---\n반쪽"], wait=40)
    return after_canon(e, n, e.canon(n, "--timeout", "4"))


def canon_build_fails(e):
    """빌더가 고장 났다. 다시 빌드하는 것도 실패하지만 나머지는 끝나야 한다."""
    n = e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra="")],
           ["scripts/recall_text.py", "a", "\nraise RuntimeError('고장')\n"])
    r = after_canon(e, n, e.canon(n))
    e.git("checkout", "--", "scripts/recall_text.py")
    r["paired"] = e.paired()
    return r


def canon_commit_fails(e):
    """스테이징까지 하고 멈춘 상황 — 색인이 아니라 HEAD 로 돌아가야 한다."""
    n = e.note("fresh")
    e.write("scripts/canonicalize.py", e.read("scripts/canonicalize.py").replace(
        'r = git("commit",', 'raise RuntimeError("커밋 직전 고장")\n        r = git("commit",', 1))
    e.git("commit", "-q", "-am", "고장 심기")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra="")])
    return after_canon(e, n, e.canon(n))


def canon_cannot_restore(e):
    """격리 폴더를 만들 수 없다."""
    n = e.note("fresh")
    e.write("raw/inbox/.nightly-rejected", "폴더 자리를 막은 파일\n")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra=BAD)])
    return after_canon(e, n, e.canon(n))


def canon_meets_nightly(e):
    """헤드리스가 도는 사이 야간이 시작했다 — 야간의 변경과 가릴 수 없다."""
    n = e.note("fresh")
    e.plan(["wiki/entities/new.md", "w", PAGE.format(name="new", extra=BAD)], ["raw/inbox/.nightly.lock", "w", "x"])
    return after_canon(e, n, e.canon(n))


SCENARIOS = (canon_ok, night_blocked, night_cannot_move, locks, night_ok, canon_blocked, canon_headless_fails, canon_timeout,
             canon_build_fails, canon_commit_fails, canon_cannot_restore, canon_meets_nightly)
WORKERS = 6
base, results = None, {}


def two_pages(e):
    """이름을 바꿀 페이지와 지울 페이지."""
    for n in ("old", "gone"):
        e.page(f"wiki/entities/{n}.md")
    e.page("wiki/concepts/a1.md")
    e.git("add", "-A")
    e.git("commit", "-q", "-m", "페이지 더")


def canon_human_mv(e):
    """정본화 도중 사람이 git mv → 정본화 실패 → 다른 노트의 정본화."""
    two_pages(e)
    n, other = e.note("fresh"), e.note("other")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")], ["wiki/entities/new.md", "w", PAGE.format(name="new", extra=BAD)],
           human="git mv wiki/entities/old.md wiki/entities/moved.md")
    r = after_canon(e, n, e.canon(n))
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "other")])
    r["next"] = (e.canon(other), e.last(".canonicalize.log")["result"])
    r["next_files"], r["next_dirty"] = e.committed(), e.dirty()
    r["head"] = set(e.git("ls-tree", "-r", "--name-only", "HEAD", "wiki/entities").split())
    return r


def canon_ok_among_human_work(e):
    """사람이 전부터 올려 둔 것과 도중에 옮기고 지운 것이 있는데 정본화는 성공한다."""
    two_pages(e)
    n = e.note("fresh")
    e.write("wiki/concepts/a1.md", "사람이 고치던 줄\n", "a")
    e.write("wiki/index.md", "사람이 올려 둔 줄\n", "a")
    e.write("사람 문서.md", "저장소의 다른 자리\n")
    e.git("add", "wiki/index.md", "사람 문서.md")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")], ["wiki/concepts/a[1].md", "w", PAGE.format(name="a[1]", extra="")],
           human="git mv wiki/entities/old.md wiki/entities/moved.md; rm wiki/entities/gone.md")
    return {"rc": e.canon(n), "log": e.last(".canonicalize.log"), "files": e.committed(), "dirty": e.dirty(), "paired": e.paired()}


def open_merge(e):
    """사람이 병합을 시작하고 커밋하지 않은 상태로 만든다."""
    e.git("checkout", "-q", "-b", "side")
    e.write("side.md", "옆 가지\n")
    e.git("add", "side.md")
    e.git("commit", "-q", "-m", "옆 가지")
    e.git("checkout", "-q", "main")
    e.git("merge", "-q", "--no-ff", "--no-commit", "side")


def night_during_merge(e):
    """사람이 병합을 끝내지 않은 채 야간이 돈다 — 야간이 그 병합을 대신 커밋하면 안 된다."""
    open_merge(e)
    head = e.git("rev-parse", "HEAD")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "a")])
    return {"rc": e.nightly(), "log": e.last(".nightly.log"), "same_head": e.git("rev-parse", "HEAD") == head,
            "merging": e.exists(".git/MERGE_HEAD"), "dirty": e.dirty()}


def night_during_conflict(e):
    """사람의 stash pop 이 충돌로 멈춘 채 야간이 돈다 — MERGE_HEAD 는 없지만 충돌 표시가 든 페이지를 커밋하면 안 된다."""
    page = "wiki/entities/tool.md"
    old = e.read(page)
    e.write(page, old + "\n사람이 넣어 둔 줄\n")
    e.git("stash", "-q")
    e.write(page, old + "\n그 사이 커밋된 줄\n")
    e.git("commit", "-q", "-am", "먼저 커밋")
    e.sh("git", "stash", "pop", "-q")       # 충돌로 끝나는 것이 맞다
    head = e.git("rev-parse", "HEAD")
    return {"rc": e.nightly(), "log": e.last(".nightly.log"), "same_head": e.git("rev-parse", "HEAD") == head,
            "marked": "<<<<<<<" in e.read(page), "open": bool(e.git("ls-files", "-u"))}


def canon_during_merge(e):
    """사람이 병합을 끝내지 않은 채다 — 정본화가 그 병합을 대신 커밋하면 안 된다."""
    open_merge(e)
    head, n = e.git("rev-parse", "HEAD"), e.note("fresh")
    e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "fresh")])
    return {"rc": e.canon(n), "log": e.last(".canonicalize.log"), "same_head": e.git("rev-parse", "HEAD") == head,
            "merging": e.exists(".git/MERGE_HEAD"), "dirty": e.dirty()}


SCENARIOS += (night_human_edits, night_glob, night_git_stuck, canon_human_mv, canon_ok_among_human_work, canon_during_merge, night_during_merge, night_during_conflict)


def setUpModule():
    global base
    base = os.path.realpath(tempfile.mkdtemp(prefix="wiki-pipeline-"))

    def run(f):
        try:
            return f(Env(base, f.__name__))
        except Exception as e:      # 한 시나리오가 깨져도 나머지는 본다
            return e
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        for f, r in zip(SCENARIOS, pool.map(run, SCENARIOS)):
            results[f.__name__] = r


def tearDownModule():
    shutil.rmtree(base, ignore_errors=True)


class ScenarioCase(unittest.TestCase):
    maxDiff = None

    def result(self, f):
        r = results[f.__name__]
        if isinstance(r, Exception):
            raise r
        return r


class PipelineTest(ScenarioCase):
    """평소 흐름과 야간 롤백."""
    def test_canonicalize_commits_everything_it_made(self):
        r = self.result(canon_ok)
        self.assertEqual((r["rc"], r["log"]["result"]), (0, "ok"), r["log"])
        self.assertIn("status: ingested", r["note"])
        # 한글 이름 페이지가 빠지면 로그는 ok 인데 파일만 남는다. 역색인은 커밋되면 안 된다
        self.assertEqual(r["files"], {"raw/inbox/2026-01-01-fresh.md", "wiki/entities/tool.md", "wiki/concepts/한글-새-페이지.md",
                                      "wiki/_generated/triggers.json", "wiki/log.md"})
        self.assertEqual((r["dirty"], r["paired"]), (set(), True))

    def test_nightly_commits_and_pairs(self):
        r = self.result(night_ok)
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["pushed"]), (0, "ok", False))
        self.assertEqual(r["files"], {"raw/inbox/2026-01-01-fresh.md", "wiki/entities/tool.md", "wiki/_generated/triggers.json",
                                      "wiki/_generated/nightly-2026-01-01.md", "wiki/log.md"})
        self.assertEqual((r["dirty"], r["paired"]), (set(), True))

    def test_blocked_nightly_keeps_index_and_lexicon_paired(self):
        r = self.result(night_blocked)
        self.assertEqual((r["rc"], r["log"]["stage"]), (1, "lint"))
        self.assertTrue(r["paired"], "롤백 뒤 색인과 역색인이 다른 판이다")
        self.assertTrue(r["log"].get("rebuilt"))

    def test_blocked_nightly_restores_korean_names_and_keeps_human_work(self):
        left = {f[3:].strip('"') for f in self.result(night_blocked)["dirty"]}
        self.assertNotIn("wiki/concepts/한글-원래-있던.md", left, "한글 이름 파일이 되돌아가지 않았다")
        self.assertNotIn("wiki/entities/tool.md", left)
        # 야간 전부터 있던 것과 원본 노트는 그대로 둔다. 색인은 다시 빌드해 바뀔 수 있다
        self.assertEqual(left - {"wiki/_generated/triggers.json"},
                         {"wiki/concepts/사람이-쓰던-것.md", "wiki/index.md", "raw/inbox/2026-01-01-late.md"})

    def test_blocked_nightly_moves_new_pages_aside(self):
        r = self.result(night_blocked)
        self.assertEqual(r["log"].get("quarantined"), 2, r["log"])
        self.assertEqual(set(r["log"]["quarantined_files"].split(", ")), {"wiki/concepts/새 이름 bad.md", "wiki/entities/new.md"})
        self.assertEqual(r["kept"], [True, True], "옮긴 파일이 격리 폴더에 없다")
        self.assertTrue(r["ignored"])

    def test_pipeline_recovers_after_blocked_nightly(self):
        r = self.result(night_blocked)
        self.assertEqual((r["next_canon"], r["next_night"]), (0, 0), "막은 파일이 남아 이후 실행이 계속 막힌다")

    def test_rollback_without_a_copy_is_refused(self):
        r = self.result(night_cannot_move)
        self.assertEqual((r["rc"], r["log"].get("quarantined"), r["log"].get("quarantine_failed")), (1, 0, "wiki/concepts/a-new.md"))
        self.assertEqual(r["log"].get("restore_failed"), "wiki/entities/tool.md")
        self.assertIn("헤드리스가 새로 적은", r["page"], "사본을 못 남겼는데 되돌렸다")
        self.assertIn("?? wiki/concepts/a-new.md", r["dirty"])
        self.assertTrue(r["paired"], "사본을 못 남기자 나머지 롤백이 멈췄다")

    def test_rollback_keeps_copies_of_human_edits(self):
        r = self.result(night_human_edits)
        self.assertEqual((r["rc"], r["log"]["stage"]), (1, "lint"))
        self.assertNotIn(HUMAN, r["page"])          # 되돌리기는 한다
        for f in ("wiki/entities/tool.md", "raw/inbox/2026-01-01-base.md"):
            self.assertIn(HUMAN, r["copies"].get(f, "사본 없음"), f)

    def test_rollback_leaves_human_rename_staged(self):
        r = self.result(night_human_edits)
        self.assertIn("R  wiki/entities/old.md -> wiki/entities/moved.md", r["dirty"])
        self.assertNotIn("restore_failed", r["log"])

    def test_rollback_reads_names_literally(self):
        r = self.result(night_glob)
        self.assertEqual(r["rc"], 1)
        self.assertIn("사람이 고치던 줄", r["human"], "a[1].md 를 되돌리다가 a1.md 를 되돌렸다")
        self.assertEqual(r["log"].get("quarantined_files"), "wiki/concepts/a[1].md")

    def test_unrestored_names_are_logged(self):
        r = self.result(night_git_stuck)
        self.assertEqual(set(r["log"].get("restore_failed", "").split(", ")), {"wiki/entities/tool.md", "wiki/_generated/triggers.json"})
        self.assertIn(" M wiki/entities/tool.md", r["dirty"])
        self.assertEqual(r["log"].get("quarantined_files"), "wiki/entities/new.md")

    def test_lock_conflicts(self):
        r = self.result(locks)
        self.assertEqual(r["night"], (1, "deferred", True))
        self.assertEqual(r["nightly"], (3, "skip", True))
        # 헤드리스 제한(300초) 안의 락은 살아 있는 것이다
        self.assertEqual(r["live"], (1, "deferred", True), "살아 있는 정본화의 락을 빼앗았다")
        self.assertIn("status: pending", r["note"])
        self.assertFalse(r["called"], "락에 막혔는데 헤드리스를 불렀다")


class UndoTest(ScenarioCase):
    """정본화가 실패한 뒤 이번 실행의 흔적만 없어지는지."""

    def undone(self, f, stage):
        """어느 실패든 지켜야 하는 것: 노트는 pending, 락 해제, 실패 기록."""
        r = self.result(f)
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["stage"]), (1, "fail", stage), r["log"])
        self.assertIn("status: pending", r["note"])
        self.assertFalse(r["lock"], "락이 남았다")
        r["left"] = {l[3:].strip("\"") for l in r["dirty"]} - {"wiki/_generated/triggers.json", "raw/inbox/2026-01-01-fresh.md", "raw/inbox/.nightly-rejected"}
        return r

    def test_lint_failure_leaves_only_human_changes(self):
        r = self.undone(canon_blocked, "lint")
        self.assertEqual(r["left"], {"wiki/concepts/사람이-쓰던-것.md", "wiki/index.md", "raw/inbox/2026-01-01-other.md"})
        # 실행 전부터 바뀌어 있던 파일은 헤드리스가 더 고쳤어도 손대지 않는다
        self.assertIn("사람이 고치던 줄", r["index"])
        self.assertIn("헤드리스가 더한 줄", r["index"])
        self.assertTrue(r["paired"])

    def test_lint_failure_is_logged_and_nothing_is_lost(self):
        r = self.undone(canon_blocked, "lint")
        self.assertEqual(r["log"].get("quarantined_files"), ["wiki/concepts/새 이름 bad[1].md"])
        self.assertEqual(set(r["log"].get("restored", ())), {"wiki/entities/tool.md", "wiki/concepts/한글-원래-있던.md"})
        self.assertEqual((r["moved"], r["copy"], r["log"]["rebuilt"]), (True, True, True))

    def test_other_runs_are_not_blocked(self):
        r = self.undone(canon_blocked, "lint")
        self.assertEqual((r["next_canon"], r["next_night"]), (0, 0), "막은 페이지가 남아 이후 실행이 막힌다")
        self.assertIn("wiki/entities/tool.md", r["next_files"])

    def test_headless_failure_then_retry_commits_the_page(self):
        r = self.undone(canon_headless_fails, "headless")
        self.assertEqual(r["left"], set())
        self.assertEqual(r["retry"], 0)
        # 앞 실행의 변경이 남아 있으면 이 페이지는 커밋에서 빠지는데 로그는 ok 다
        self.assertIn("wiki/entities/tool.md", r["files"])
        self.assertNotIn("끊긴", r["page"])

    def test_timeout(self):
        self.assertEqual(self.undone(canon_timeout, "timeout")["left"], set())

    def test_build_failure(self):
        r = self.undone(canon_build_fails, "build-triggers")
        self.assertEqual(r["left"], {"scripts/recall_text.py"})     # wiki/ 밖은 건드리지 않는다
        self.assertEqual((r["log"]["rebuilt"], r["paired"]), (False, True))

    def test_failure_after_staging(self):
        r = self.undone(canon_commit_fails, "exception")
        self.assertEqual(r["left"], set())
        self.assertTrue(r["paired"])

    def test_human_rename_survives_failure_and_next_commit(self):
        r = self.undone(canon_human_mv, "lint")
        self.assertIn("R  wiki/entities/old.md -> wiki/entities/moved.md", r["dirty"], "사람이 바꾼 이름이 풀렸다")
        self.assertEqual(set(r["log"].get("kept_staged", ())), {"wiki/entities/old.md", "wiki/entities/moved.md"})
        self.assertEqual(r["log"].get("quarantined_files"), ["wiki/entities/new.md"])
        self.assertEqual(r["next"], (0, "ok"))
        self.assertEqual(r["next_files"], {"wiki/entities/tool.md", "raw/inbox/2026-01-01-other.md", "wiki/_generated/triggers.json", "wiki/log.md"})
        self.assertIn("wiki/entities/old.md", r["head"], "다음 정본화가 사람의 삭제를 커밋했다")
        self.assertIn("R  wiki/entities/old.md -> wiki/entities/moved.md", r["next_dirty"])

    def test_success_commits_only_its_own_files(self):
        r = self.result(canon_ok_among_human_work)
        self.assertEqual((r["rc"], r["log"]["result"], "commit_error" in r["log"]), (0, "ok", False), r["log"])
        self.assertEqual(r["files"], {"raw/inbox/2026-01-01-fresh.md", "wiki/entities/tool.md", "wiki/concepts/a[1].md", "wiki/_generated/triggers.json",
                                      "wiki/log.md"})
        self.assertEqual(r["dirty"], {"R  wiki/entities/old.md -> wiki/entities/moved.md", " D wiki/entities/gone.md", " M wiki/concepts/a1.md",
                                      "M  wiki/index.md", 'A  "사람 문서.md"'})
        self.assertTrue(r["paired"])

    def test_does_not_finish_a_human_merge(self):
        r = self.result(canon_during_merge)
        self.assertEqual((r["same_head"], r["merging"], r["log"]["commit"]), (True, True, None), "사람의 병합을 정본화가 커밋했다")
        self.assertTrue(r["log"]["commit_error"])         # 문구는 git 의 언어에 따라 다르다
        self.assertEqual(r["dirty"], {"A  side.md", " M wiki/entities/tool.md", " M wiki/_generated/triggers.json", " M wiki/log.md",
                                      "?? raw/inbox/2026-01-01-fresh.md"})

    def test_nightly_does_not_finish_a_human_merge(self):
        r = self.result(night_during_merge)
        self.assertEqual((r["same_head"], r["merging"], r["log"].get("reason")), (True, True, "git-work-in-progress"), "사람의 병합을 야간이 커밋했다")
        self.assertIn(" M wiki/entities/tool.md", r["dirty"])

    def test_nightly_does_not_commit_conflict_markers(self):
        r = self.result(night_during_conflict)
        self.assertEqual((r["marked"], r["open"], r["same_head"]), (True, True, True), "충돌 표시가 든 페이지를 야간이 커밋했다")
        self.assertEqual(r["log"].get("reason"), "git-work-in-progress")

    def test_restore_failure_does_not_stop_cleanup(self):
        r = self.undone(canon_cannot_restore, "lint")
        self.assertEqual(set(r["log"].get("restore_failed", ())), {"wiki/entities/tool.md", "wiki/entities/new.md"})
        self.assertEqual(r["left"], {"wiki/entities/tool.md", "wiki/entities/new.md"}, "사본을 못 남겼는데 되돌렸다")
        self.assertTrue(r["paired"])

    def test_does_not_touch_files_while_nightly_runs(self):
        r = self.undone(canon_meets_nightly, "lint")
        self.assertEqual(r["log"].get("restore_skipped"), "nightly running")
        self.assertEqual(r["left"], {"wiki/entities/new.md"})

    def test_git_failure_is_not_an_empty_list(self):
        # 빈 목록이면 "실행 전에는 깨끗했다" 가 돼 사람이 고치던 파일까지 되돌린다
        spec = importlib.util.spec_from_file_location("canon_under_test", os.path.join(SCRIPTS, "canonicalize.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        broken = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal")
        with mock.patch.object(m.subprocess, "run", return_value=broken), self.assertRaises(RuntimeError):
            m.changed_files()


class GuardTest(unittest.TestCase):
    """운영에 닿을 수 있으면 두 스크립트를 실행하지 않는지."""

    def setUp(self):
        self.e = Env(base, self._testMethodName)
        self.addCleanup(lambda: self.assertFalse(os.path.exists(os.path.join(self.e.home, "calls")), "실행하고 말았다"))

    def refused(self, why):
        for run in (self.e.nightly, lambda: self.e.canon(self.e.note("x"))):
            with self.assertRaisesRegex(Unsafe, why):
                run()

    def test_remote(self):
        self.e.git("remote", "add", "origin", "/nowhere")
        self.refused("원격")

    def test_other_wiki(self):
        self.e.env["LLM_WIKI_DIR"] = self.e.home
        self.refused("임시 폴더가 아닌")

    def test_real_claude(self):
        os.remove(os.path.join(self.e.home, ".local/bin/claude"))
        self.refused("claude")


if __name__ == "__main__":
    unittest.main()
