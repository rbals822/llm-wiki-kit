"""
Role: Windows 에서 깨졌던 자리를 어느 PC 에서나 다시 확인하는 테스트
Key Features: 가짜 python3(종료 코드 49) 건너뛰기, cp949 입출력, fcntl·pwrite·getuid 없이 훅과 명령 돌리기, `\\` 경로의 제외 폴더, 잠금
Dependencies: python3(stdlib unittest), sh, git
Notes:
  - 맥·리눅스에서는 Windows 를 흉내 낸다. msvcrt 는 파일 잠금을 흉내 낸 가짜라 진짜 잠금은 windows-latest CI 만 확인한다.
  - 하위 폴더 판정은 사생활 문제라(제외한 대화가 저장된다) 경로 규칙만 ntpath 로 바꿔 끼워 직접 본다.
"""
import json
import ntpath
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import kit_paths  # noqa: E402
import oscompat  # noqa: E402

BLOCK = """앞글
```wiki-candidate
title: 문이 안 열리면 등부터 끈다
slug: door-light
type: pitfall
when: 문을 여는 명령을 쓸 때
entities: [tool]
---
등을 켠 채로는 세 번 모두 거절됐고 끄자마자 열렸다(2.4 판).
```"""
# Windows 에 없는 것을 지운다. sitecustomize 로 넣으면 훅이 띄우는 자식에게도 걸린다
NO_POSIX = """
import os, sys
class Gone:
    def find_spec(self, name, path=None, target=None):
        if name in ("fcntl", "pwd", "grp", "resource"):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Gone())
sys.modules.pop("fcntl", None)
for name in ("pwrite", "pread", "getuid"):
    if hasattr(os, name):
        delattr(os, name)
"""
FAKE_MSVCRT = """
import errno, os
LK_NBLCK, LK_UNLCK = 2, 0
held = set()
def locking(fd, mode, n):
    st = os.fstat(fd); key = (st.st_dev, st.st_ino, os.lseek(fd, 0, 1))
    if mode == LK_UNLCK:
        held.discard(key)
    elif key in held:
        raise OSError(errno.EACCES, "locked")
    else:
        held.add(key)
"""


class RunnerTest(unittest.TestCase):
    """scripts/py.sh 가 진짜 파이썬을 고르는가."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="wiki-py-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def put(self, name, body):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, 0o755)

    def run_sh(self, text="", OS="Windows_NT"):
        env = {"PATH": self.d, "OS": OS}
        return subprocess.run([shutil.which("sh"), os.path.join(ROOT, "scripts", "py.sh"), "x.py", "한글 말"], input=text,
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)

    @unittest.skipIf(oscompat.WINDOWS, "PATH 를 바꿔 끼우는 시험은 sh 가 있는 폴더에 기대지 않는 곳에서만 한다")
    def test_store_alias_is_skipped_and_input_survives(self):
        self.put("python", 'echo "Python was not found" >&2; exit 49')
        self.put("python3", 'read -r line; echo "$PYTHONUTF8 $2 $line"')
        r = self.run_sh("입력\n")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "1 한글 말 입력"), r.stderr)

    @unittest.skipIf(oscompat.WINDOWS, "위와 같음")
    def test_exit_code_passes_and_missing_python_never_blocks(self):
        self.put("python", "exit 3")
        self.assertEqual(self.run_sh().returncode, 3)
        self.put("python", "exit 49")
        self.assertEqual(self.run_sh().returncode, 1, "2 로 끝나면 훅이 도구를 막는다")

    @unittest.skipIf(oscompat.WINDOWS, "맥·리눅스의 길")
    def test_other_systems_use_python3(self):
        self.put("python", "echo wrong")
        self.put("python3", "echo right")
        self.assertEqual(self.run_sh(OS="").stdout.strip(), "right")


class PathTest(unittest.TestCase):
    def windows(self):
        """경로 규칙만 Windows 로 바꾼다. realpath 는 진짜 디스크를 보므로 정리만 하는 normpath 로 대신한다."""
        fake = mock.Mock(wraps=ntpath)
        fake.realpath, fake.expanduser, fake.normcase = ntpath.normpath, lambda p: p, lambda p: p.replace("/", "\\").lower()
        return (mock.patch.object(kit_paths.os, "path", fake), mock.patch.object(oscompat.os, "sep", "\\"),
                mock.patch.object(kit_paths, "main_worktree", lambda p: p))

    def test_folders_below_an_excluded_one(self):
        a, b, c = self.windows()
        with a, b, c:
            for cwd, folder, want in ((r"C:\Users\me\private\deep\er", r"C:\Users\me\private", True),
                                      (r"C:\Users\me\private", "C:/Users/me/private/", True),
                                      (r"c:\users\ME\Private\x", r"C:\Users\me\private", True),
                                      (r"C:\Users\me\개인\일기", r"C:\Users\me\개인", True),
                                      (r"C:\Users\me\private2", r"C:\Users\me\private", False),
                                      (r"D:\work", r"C:\Users\me\private", False),
                                      (r"D:\work", "D:\\", True)):
                self.assertEqual(kit_paths.excluded(cwd, [folder]), want, (cwd, folder))

    def test_index_paths_use_slashes(self):
        with mock.patch.object(oscompat.os, "sep", "\\"), mock.patch.object(oscompat.os.path, "relpath", ntpath.relpath):
            self.assertEqual(oscompat.rel(r"C:\w\wiki\entities\a.md", r"C:\w"), "wiki/entities/a.md")


class LockTest(unittest.TestCase):
    def test_second_holder_waits_and_content_stays_readable(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            a = os.open(p, os.O_RDWR | os.O_CREAT | oscompat.BINARY)
            b = os.open(p, os.O_RDWR | oscompat.BINARY)
            try:
                self.assertTrue(oscompat.try_lock(a))
                os.write(a, b"{}\n")
                self.assertFalse(oscompat.try_lock(b))
                with open(p, "rb") as f:
                    self.assertEqual(f.read(), b"{}\n", "잠근 동안 남이 읽지 못한다")
            finally:
                oscompat.unlock_close(a)
            self.assertTrue(oscompat.try_lock(b))
            oscompat.unlock_close(b)

    def test_folder(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = oscompat.open_folder_lock(d), oscompat.open_folder_lock(d)
            self.assertEqual((oscompat.try_lock(a), oscompat.try_lock(b)), (True, False))
            oscompat.unlock_close(a)
            oscompat.unlock_close(b)


class EndToEndTest(unittest.TestCase):
    """설정 → 규칙 주입 → 저장 → 찾기 → 알림을 cp949 환경에서 돌린다. 맥·리눅스에서는 fcntl 등을 지운 채로 한다."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="wiki-win-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.kit = os.path.join(self.home, "plugin")
        shutil.copytree(ROOT, self.kit, ignore=shutil.ignore_patterns(".git", "tests", "__pycache__"))
        with open(os.path.join(self.kit, "scripts", "canonicalize.py"), "w", encoding="utf-8") as f:
            f.write("")                         # 진짜 claude 를 부르지 않는다
        bin_, site = os.path.join(self.home, "bin"), os.path.join(self.home, "site")
        os.makedirs(bin_)
        os.makedirs(site)
        # setup 은 claude 가 있는지만 본다
        for name, body in (("claude", "#!/bin/sh\n"), ("claude.cmd", "@exit /b 0\r\n")):
            with open(os.path.join(bin_, name), "w", newline="") as f:
                f.write(body)
            os.chmod(os.path.join(bin_, name), 0o755)
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("LLM_WIKI", "WIKI_", "CLAUDE"))},
                    "HOME": self.home, "USERPROFILE": self.home, "PATH": bin_ + os.pathsep + os.environ["PATH"],
                    "CLAUDE_CODE_ENTRYPOINT": "cli", "PYTHONIOENCODING": "cp949", "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1"}
        self.env.pop("PYTHONUTF8", None)
        if not oscompat.WINDOWS:
            for name, body in (("sitecustomize.py", NO_POSIX), ("msvcrt.py", FAKE_MSVCRT)):
                with open(os.path.join(site, name), "w", encoding="utf-8") as f:
                    f.write(body)
            self.env["PYTHONPATH"] = site
            # 훅이 진짜로 msvcrt 쪽 길을 가게 한다
            p = os.path.join(self.kit, "scripts", "oscompat.py")
            with open(p, encoding="utf-8") as f:
                t = f.read()
            t = t.replace('WINDOWS = os.name == "nt"', "WINDOWS = True")
            t = t.replace('{"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}', '{"start_new_session": True}')
            with open(p, "w", encoding="utf-8") as f:
                f.write(t)
        self.work = os.path.join(self.home, "work")
        os.makedirs(os.path.join(self.work, "개인", "일기"))

    def py(self, script, *args, payload=None):
        """py.sh 를 거치지 않고 부른다. 스크립트 스스로 UTF-8 을 맞추는지 본다."""
        r = subprocess.run([sys.executable, os.path.join(self.kit, *script.split("/")), *args], cwd=self.work, env=self.env, timeout=60,
                           input=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertNotIn(b"\r", r.stdout)
        return r.stdout.decode("utf-8")         # cp949 로 나갔으면 여기서 죽는다

    def notes(self):
        return [n for n in os.listdir(os.path.join(self.home, "llm-wiki", "raw", "inbox")) if n.endswith("door-light.md")]

    def test_from_setup_to_find(self):
        wiki = os.path.join(self.home, "llm-wiki")
        self.assertIn("위키 폴더", self.py("scripts/wiki_cli.py", "setup"))
        self.py("scripts/wiki_cli.py", "exclude", "add", os.path.join(self.work, "개인"))

        got = json.loads(self.py("hooks/session_start.py", payload={"cwd": self.work, "session_id": "s1"}))
        self.assertIn(oscompat.slash(wiki), got["hookSpecificOutput"]["additionalContext"])

        stop = {"hook_event_name": "Stop", "session_id": "s1", "last_assistant_message": BLOCK}
        self.py("hooks/stop_capture.py", payload={**stop, "cwd": os.path.join(self.work, "개인", "일기")})
        self.assertEqual(self.notes(), [], "제외 폴더의 하위 폴더에서 한 대화를 저장했다")
        self.py("hooks/stop_capture.py", payload={**stop, "cwd": self.work})
        self.assertEqual(len(self.notes()), 1)
        with open(os.path.join(wiki, "raw", "inbox", self.notes()[0]), "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertIn("문이 안 열리면", raw.decode("utf-8"))

        self.py("scripts/build-triggers.py")
        with open(os.path.join(wiki, "wiki", "_generated", "triggers.json"), encoding="utf-8") as f:
            self.assertNotIn("\\\\", f.read())
        found = self.py("scripts/wiki_cli.py", "find", "문이 안 열리면", "등")
        self.assertIn("raw/inbox/" + self.notes()[0], found)
        self.assertIn("[정상]", self.py("scripts/wiki_cli.py", "health"))
        self.py("scripts/wiki-health.py", payload={"session_id": "s1", "cwd": self.work})

    def test_registered_command_runs_in_the_shell(self):
        """hooks.json 의 글자 그대로를 셸에 준다. Claude Code 는 Windows 에서 Git Bash 로 부른다."""
        self.py("scripts/wiki_cli.py", "setup")
        with open(os.path.join(self.kit, "hooks", "hooks.json"), encoding="utf-8") as f:
            command = json.load(f)["hooks"]["SessionStart"][0]["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", self.kit)
        r = subprocess.run([shutil.which("sh"), "-c", command], cwd=self.work, env=self.env, capture_output=True, timeout=60,
                           input=json.dumps({"cwd": self.work, "session_id": "s3"}).encode("utf-8"))
        self.assertIn("위키", json.loads(r.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"], r.stderr)
        r = subprocess.run([shutil.which("sh"), os.path.join(self.kit, "bin", "wiki"), "status"], cwd=self.work, env=self.env, capture_output=True, timeout=60)
        self.assertIn("위키 폴더", r.stdout.decode("utf-8"), r.stderr)

    @unittest.skipUnless(oscompat.WINDOWS, "cmd 가 있어야 한다")
    def test_cmd_entry(self):
        self.py("scripts/wiki_cli.py", "setup")
        r = subprocess.run([os.path.join(self.kit, "bin", "wiki.cmd"), "find", "없는 말", "한글 (괄호)"], cwd=self.work, env=self.env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        r.stdout.decode("utf-8")

    def test_nudge_counts_and_speaks_once(self):
        self.py("scripts/wiki_cli.py", "setup")
        inbox = os.path.join(self.home, "llm-wiki", "raw", "inbox")
        for i in range(12):
            with open(os.path.join(inbox, f"2026-01-01-n{i}.md"), "w", encoding="utf-8") as f:
                f.write("---\nstatus: ingested\n---\n# 노트\n")
        call = {"hook_event_name": "PreToolUse", "session_id": "s2", "prompt_id": "p", "cwd": self.work, "tool_name": "PowerShell",
                "tool_input": {"command": "Get-ChildItem"}}
        said = [self.py("hooks/nudge.py", payload=call) for _ in range(7)]
        self.assertEqual([bool(x) for x in said], [False] * 4 + [True] + [False] * 2)
        self.assertIn("위키를 찾지 않았다", json.loads(said[4])["hookSpecificOutput"]["additionalContext"])

    def test_nightly_says_it_is_not_supported(self):
        self.py("scripts/wiki_cli.py", "setup")
        r = subprocess.run([sys.executable, os.path.join(self.kit, "scripts", "wiki_cli.py"), "nightly", "run"], cwd=self.work, env=self.env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Windows", r.stderr.decode("utf-8"))


class RegisteredHooksTest(unittest.TestCase):
    def test_every_hook_goes_through_the_runner(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as f:
            groups = [g for gs in json.load(f)["hooks"].values() for g in gs]
        for g in groups:
            self.assertNotEqual(g.get("matcher"), "Bash", "Windows 는 PowerShell 도구도 쓴다")
            for h in g["hooks"]:
                self.assertTrue(h["command"].startswith('sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" '), h["command"])

    def test_no_warning_when_compiled(self):
        """새 파이썬은 잘못된 `\\` 를 경고하고, 나중 판에서는 오류로 바꾼다. 경고는 저장할 때마다 .hook.log 에 쌓인다."""
        for folder in ("hooks", "scripts"):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if name.endswith(".py"):
                    with open(os.path.join(ROOT, folder, name), encoding="utf-8") as f, warnings.catch_warnings():
                        warnings.simplefilter("error")
                        compile(f.read(), name, "exec")

    def test_no_posix_only_calls_outside_oscompat(self):
        bad = []
        for folder in ("hooks", "scripts"):
            for name in os.listdir(os.path.join(ROOT, folder)):
                if name.endswith(".py") and name != "oscompat.py":
                    with open(os.path.join(ROOT, folder, name), encoding="utf-8") as f:
                        text = f.read()
                    bad += [(name, w) for w in ("import fcntl", "fcntl.flock", "os.pwrite", "start_new_session", "os.path.relpath(") if w in text]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
