"""
Role: 저장 훅(stop_capture)·규칙 주입 훅(session_start)·경로 규칙(kit_paths)·wiki 명령을 빈 홈 폴더에서 끝까지 돌리는 테스트
Key Features: 설정 전 침묵, 블록 → 노트의 모든 칸, 비밀값·제외 폴더 거부, 무인 실행 침묵, 플러그인 폴더가 바뀐 뒤 링크 갱신, 설정·제외 폴더·야간 예약 파일
Dependencies: python3(stdlib unittest), git
Notes:
  - HOME 을 임시 폴더로 바꾼다. 진짜 설정(~/.config/llm-wiki)과 예약(~/Library/LaunchAgents)에 닿지 않는다.
  - 도구는 임시 폴더의 사본을 돌리고 canonicalize.py 를 가짜로 바꾼다. 진짜 claude 를 부르지 않는다. launchctl 도 가짜다.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCK = """앞글
```wiki-candidate
title: 문이 안 열리면 등부터 끈다
slug: {slug}
type: pitfall
when: 문을 여는 명령을 쓸 때
symptoms: ["refused to open the gate"]
entities: [tool]
---
{body}
```"""
BODY = "등을 켠 채로는 세 번 모두 거절됐고 끄자마자 열렸다(2.4 판)."


class HomeCase(unittest.TestCase):
    """빈 홈 폴더와 도구 사본."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="wiki-hooks-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.kit = os.path.join(self.home, "plugins/1")
        shutil.copytree(ROOT, self.kit, ignore=shutil.ignore_patterns(".git", "tests", "__pycache__"))
        with open(self.kit + "/scripts/canonicalize.py", "w", encoding="utf-8") as f:
            f.write("import os, sys\nopen(os.environ['HOME'] + '/canon', 'a').write(' '.join(os.path.basename(a) for a in sys.argv[1:]) + '\\n')\n")
        os.makedirs(self.home + "/bin")
        with open(self.home + "/bin/launchctl", "w") as f:
            f.write('#!/bin/sh\necho "$@" >> "$HOME/launchctl"\n[ "$1" != print ]\n')     # print 는 예약이 없으면 실패한다
        os.chmod(self.home + "/bin/launchctl", 0o755)
        with open(self.home + "/.gitconfig", "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.invalid\n")
        self.work = os.path.join(self.home, "work/alpha")
        os.makedirs(self.work)
        self.wiki = os.path.join(self.home, "llm-wiki")
        self.inbox = os.path.join(self.wiki, "raw/inbox")

    def env(self, **k):
        return {"HOME": self.home, "PATH": self.home + "/bin:" + os.environ["PATH"], "CLAUDE_CODE_ENTRYPOINT": "cli", "LANG": "ko_KR.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1", **k}

    def cli(self, *a, ok=True, **k):
        r = subprocess.run([self.kit + "/bin/wiki", *a], capture_output=True, text=True, encoding="utf-8", env=self.env(**k), cwd=self.work, timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def hook(self, name, payload, kit=None, **k):
        r = subprocess.run([sys.executable, os.path.join(kit or self.kit, "hooks", name)], input=json.dumps(payload), capture_output=True, text=True,
                           encoding="utf-8", env=self.env(**k), cwd=self.work, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout) if r.stdout.strip() else None

    def stop(self, slug="lamp-blocks-gate", body=BODY, **over):
        """저장 훅 한 번 → 그 슬러그의 노트 이름들. Stop 훅의 출력은 턴에 끼어들므로 늘 비어 있어야 한다."""
        env = over.pop("env", {})
        self.assertIsNone(self.hook("stop_capture.py", {"session_id": "s1", "cwd": self.work, "last_assistant_message": BLOCK.format(slug=slug, body=body), **over}, **env))
        return [n for n in os.listdir(self.inbox) if n.endswith(slug + ".md")] if os.path.isdir(self.inbox) else []

    def read(self, rel):
        with open(os.path.join(self.wiki, rel), encoding="utf-8") as f:
            return f.read()

    def config(self):
        with open(self.home + "/.config/llm-wiki/config.json", encoding="utf-8") as f:
            return json.load(f)


class BeforeSetupTest(HomeCase):
    def test_nothing_is_saved_and_one_notice_a_day(self):
        self.assertEqual(self.stop(), [])
        self.assertFalse(os.path.exists(self.wiki))
        first = self.hook("session_start.py", {"cwd": self.work})
        self.assertEqual(list(first), ["systemMessage"])
        self.assertIn("/llm-wiki:setup", first["systemMessage"])
        self.assertIsNone(self.hook("session_start.py", {"cwd": self.work}))
        self.assertNotEqual(self.cli("find", "말", ok=False).returncode, 0)


    def test_lost_wiki_folder_is_told(self):
        self.cli("setup")
        shutil.rmtree(self.wiki)
        self.assertIn(self.wiki, self.hook("session_start.py", {"cwd": self.work})["systemMessage"])
        self.assertEqual(self.stop(), [])


class CaptureTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.cli("setup")

    def test_every_field_and_the_tidy_up_call(self):
        name, = self.stop()
        text = self.read("raw/inbox/" + name)
        for line in (f"captured: {datetime.date.today().isoformat()}", "status: pending", "origin: inline", "dedup_key: lamp-blocks-gate", "project: alpha",
                     "entities: [tool]", "kind: platform", "type: pitfall", 'symptoms: ["refused to open the gate"]', "session: s1", "# 문이 안 열리면 등부터 끈다", BODY):
            self.assertIn(line, text)
        for _ in range(50):
            if os.path.exists(self.home + "/canon"):
                break
            time.sleep(0.1)
        with open(self.home + "/canon") as f:
            self.assertEqual(f.read(), name + "\n")
        self.assertEqual(self.stop(), [name], "같은 슬러그를 두 번 저장했다")
        self.assertIn("dup:lamp-blocks-gate", self.read("raw/inbox/.capture.log"))

    def test_saved_note_is_found(self):
        name, = self.stop()
        self.assertIn(name, self.cli("find", "등을 켠 채 문 열기", "refused to open the gate").stdout)

    def test_worktree_name_is_the_repository(self):
        git = lambda *a: subprocess.run(["git", "-C", self.work, *a], check=True, capture_output=True, env=self.env())
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "x")
        git("worktree", "add", "-q", self.home + "/trees/other")
        name, = self.stop(cwd=self.home + "/trees/other")
        self.assertIn("project: alpha\n", self.read("raw/inbox/" + name))

    def test_secret_is_not_saved_and_not_logged(self):
        key = "ghp_" + "a1B2" * 9
        self.assertEqual(self.stop(body=f"키는 {key} 이다."), [])
        log = self.read("raw/inbox/.capture.log")
        self.assertIn("secret", log)
        self.assertNotIn(key, log)

    def test_excluded_folder_is_not_saved(self):
        self.cli("exclude", "add", self.home + "/work")
        self.assertEqual(self.stop(), [])
        log = self.read("raw/inbox/.capture.log")
        self.assertIn("저장 안 함: 제외 폴더", log)
        for gone in ("lamp", "alpha", "문이 안"):
            self.assertNotIn(gone, log)
        self.assertIsNone(self.hook("session_start.py", {"cwd": self.work}), "제외 폴더에 규칙을 넣었다")
        self.cli("exclude", "remove", self.home + "/work")
        self.assertEqual(len(self.stop()), 1)

    def test_unknown_place_is_not_saved_when_something_is_excluded(self):
        for cwd in ("", None):
            self.assertEqual(self.stop(cwd=cwd), [])

    def test_child_of_the_tidy_up_is_silent(self):
        self.assertEqual(self.stop(env={"WIKI_AUTOCAPTURE": "1"}), [])

    def test_broken_input_never_stops_the_turn(self):
        for raw in ("", "{깨진", "[]", "{}"):
            r = subprocess.run([sys.executable, self.kit + "/hooks/stop_capture.py"], input=raw, capture_output=True, text=True, env=self.env(), cwd=self.work)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_nothing_is_written_into_the_plugin(self):
        before = sorted(os.path.join(d, f) for d, _, fs in os.walk(self.kit) for f in fs)
        self.stop()
        self.hook("session_start.py", {"cwd": self.work})
        self.cli("find", "등")
        self.assertEqual(sorted(os.path.join(d, f) for d, _, fs in os.walk(self.kit) for f in fs), before)


class RulesTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.cli("setup")

    def test_rules_name_the_wiki_folder_and_fit(self):
        got = self.hook("session_start.py", {"cwd": self.work})["hookSpecificOutput"]
        self.assertEqual(got["hookEventName"], "SessionStart")
        text = got["additionalContext"]
        self.assertIn(self.wiki, text)
        self.assertNotIn("{WIKI}", text)
        self.assertIn("wiki find", text)
        self.assertIn("```wiki-candidate", text)
        self.assertLess(len(text), 10_000, "넘으면 Claude Code 가 자른다")

    def test_another_wiki_command_is_not_called(self):
        """PATH 에 다른 `wiki` 가 있으면 그쪽을 부르게 된다. 전체 경로를 적는다."""
        with open(self.home + "/bin/wiki", "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(self.home + "/bin/wiki", 0o755)
        text = self.hook("session_start.py", {"cwd": self.work})["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"`{self.kit}/bin/wiki find", text)
        self.assertNotIn("`wiki find", text)

    def test_headless_gets_nothing(self):
        self.assertIsNone(self.hook("session_start.py", {"cwd": self.work}, CLAUDE_CODE_ENTRYPOINT="sdk-cli"))

    def test_link_follows_an_update(self):
        link = self.home + "/.config/llm-wiki/kit"
        self.hook("session_start.py", {"cwd": self.work})
        self.assertEqual(os.readlink(link), self.kit)
        new = self.home + "/plugins/2"
        shutil.copytree(self.kit, new)
        self.hook("session_start.py", {"cwd": self.work}, kit=new)
        self.assertEqual(os.readlink(link), new)

    def test_every_registered_hook_exists(self):
        with open(ROOT + "/hooks/hooks.json", encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]
        commands = [h for groups in hooks.values() for g in groups for h in g["hooks"]]
        self.assertGreaterEqual(len(commands), 6)
        for h in commands:
            path = next(w.strip('"') for w in (h["command"].split() + h.get("args", [])) if "CLAUDE_PLUGIN_ROOT" in w)
            self.assertTrue(os.path.exists(path.replace("${CLAUDE_PLUGIN_ROOT}", ROOT)), path)
            self.assertIn("timeout", h)


class CommandTest(HomeCase):
    def test_setup_twice_keeps_what_is_there(self):
        self.cli("setup")
        with open(self.wiki + "/wiki/overview.md", "a", encoding="utf-8") as f:
            f.write("내가 쓴 줄\n")
        self.cli("setup")
        self.assertIn("내가 쓴 줄", self.read("wiki/overview.md"))

    def test_setup_refuses_a_folder_with_other_files(self):
        self.assertNotEqual(self.cli("setup", "--dir", self.home + "/work", ok=False).returncode, 0)
        self.assertEqual(os.listdir(self.home + "/work"), ["alpha"])

    def test_defaults_are_off(self):
        self.cli("setup")
        c = self.config()
        self.assertEqual((c["nightly"], c["night_read"], c["backup"], c["exclude"]), (False, False, False, []))

    @unittest.skipUnless(sys.platform == "darwin", "예약은 맥에서만 만든다")
    def test_nightly_on_and_off(self):
        import plistlib
        self.cli("setup")
        plist = self.home + "/Library/LaunchAgents/com.llm-wiki-kit.nightly.plist"
        self.cli("nightly", "on", "--at", "07:05")
        with open(plist, "rb") as f:
            got = plistlib.load(f)
        self.assertEqual((got["StartCalendarInterval"], got["Label"]), ({"Hour": 7, "Minute": 5}, "com.llm-wiki-kit.nightly"))
        self.assertNotIn(self.kit, json.dumps(got), "업데이트하면 사라질 폴더를 적었다")
        self.assertEqual((self.config()["nightly"], self.config()["nightly_at"]), (True, "07:05"))
        for bad in ("25:00", "7", "ab:cd"):
            self.assertNotEqual(self.cli("nightly", "on", "--at", bad, ok=False).returncode, 0, bad)
        self.assertEqual(self.config()["nightly_at"], "07:05")
        self.cli("nightly", "off")
        self.assertFalse(os.path.exists(plist))
        self.assertFalse(self.config()["nightly"])

    def test_backup_needs_a_remote(self):
        self.cli("setup")
        self.assertNotEqual(self.cli("backup", "on", ok=False).returncode, 0)
        self.assertFalse(self.config()["backup"])


if __name__ == "__main__":
    unittest.main()
