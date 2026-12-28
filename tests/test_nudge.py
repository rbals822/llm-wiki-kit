"""
Role: 찾기 알림 훅(hooks/nudge.py)의 회귀 테스트 — 안 찾은 세션에 한 번 알림, 계획 되돌리기, 무인 실행에서 침묵, 함께 불린 도구에서 한 번만
Key Features: 임시 위키에서 훅을 실제 프로세스로 실행, 프로세스 여러 개를 동시에 실행, 판단이 든 답의 표, 고장났을 때 통과
Dependencies: python3(stdlib unittest)
Notes:
  - 이 시험은 Claude Code 안에서도 돈다. CLAUDE_·WIKI_ 환경 변수를 지우고 시험이 정한 값만 준다.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JUDGMENT = ("**이미지는 PNG 로 두는 편이 낫습니다.** 글자가 든 그림은 JPG 로 바꾸면 가장자리가 번집니다.\n\n"
            + "- 용량이 걱정되면 색 수를 줄입니다. 이 화면은 색이 여덟 개라 줄여도 눈에 띄지 않습니다.\n" * 12)


class NudgeCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="wiki-nudge-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.inbox = os.path.join(self.root, "raw", "inbox")
        self.states = os.path.join(self.inbox, ".recall-state")
        self.work = os.path.join(self.root, "work")
        self.hooks = os.path.join(self.root, "hooks")
        for d in (self.inbox, self.work, self.hooks):
            os.makedirs(d)
        # 사본의 윗폴더에 raw/inbox 가 있어 임시 폴더를 위키로 본다
        os.makedirs(os.path.join(self.root, "scripts"))
        for name in ("kit_paths.py", "oscompat.py"):
            shutil.copy(os.path.join(ROOT, "scripts", name), os.path.join(self.root, "scripts"))
        self.hook = os.path.join(self.hooks, "nudge.py")
        shutil.copy(os.path.join(ROOT, "hooks/nudge.py"), self.hooks)
        for i in range(10):
            open(os.path.join(self.inbox, f"2026-01-01-n{i}.md"), "w").close()
        os.makedirs(os.path.join(self.root, ".config/llm-wiki"))
        with open(os.path.join(self.root, ".config/llm-wiki/config.json"), "w", encoding="utf-8") as f:
            json.dump({"wiki": self.root, "exclude": ["/Users/x/Project/private"]}, f)

    def env(self, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "WIKI_", "LLM_WIKI"))}
        return {**base, "CLAUDE_CODE_ENTRYPOINT": "cli", "HOME": self.root, **env}

    def start(self, payload, **env):
        """훅을 띄우기만 한다. 함께 도는 시험이 쓴다."""
        p = subprocess.Popen([sys.executable, "-B", self.hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env(**env))
        p.stdin.write(payload if isinstance(payload, str) else json.dumps(payload))
        p.stdin.close()
        return p

    def finish(self, p):
        out, err = p.stdout.read(), p.stderr.read()
        p.stdout.close()
        p.stderr.close()
        self.assertEqual((p.wait(20), err), (0, ""))
        return json.loads(out) if out else None

    def run_hook(self, payload, **env):
        return self.finish(self.start(payload, **env))

    def payload(self, tool="Read", sid="s1-aaaaaaaa", turn="p1", cmd=None, **over):
        return {"hook_event_name": "PreToolUse", "session_id": sid, "prompt_id": turn, "tool_name": tool, "cwd": self.work,
                "tool_input": {"command": cmd} if cmd is not None else {}, **over}

    def tool(self, *a, env=None, **k):
        return self.run_hook(self.payload(*a, **k), **(env or {}))

    def stop(self, text=JUDGMENT, sid="s1-aaaaaaaa", env=None, **over):
        return self.run_hook({"hook_event_name": "Stop", "session_id": sid, "prompt_id": "p1", "cwd": self.work,
                              "stop_hook_active": False, "last_assistant_message": text, "background_tasks": [], **over}, **(env or {}))

    def seed(self, sid="s1-aaaaaaaa", **st):
        """상태를 미리 만든다. 도구를 네 번 돌리는 대신 쓴다."""
        os.makedirs(self.states, exist_ok=True)
        with open(os.path.join(self.states, sid + ".find.json"), "w", encoding="utf-8") as f:
            json.dump(st, f)

    def state(self, sid="s1-aaaaaaaa"):
        with open(os.path.join(self.states, sid + ".find.json"), encoding="utf-8") as f:
            return json.load(f)

    def log(self):
        try:
            with open(os.path.join(self.inbox, ".recall.log"), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def write(self, rel, text):
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def assertNudged(self, out):
        self.assertIn("wiki find", out["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("permissionDecision", out["hookSpecificOutput"], "다섯 번째 도구에서는 막지 않는다")


class ToolCountTest(NudgeCase):
    def test_fifth_tool_once_per_session(self):
        got = [self.tool() for _ in range(6)]
        self.assertEqual([bool(x) for x in got], [False] * 4 + [True, False])
        self.assertNudged(got[4])
        self.assertRegex(self.log(), r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] 찾기알림 \| 이유=도구5 \| sid=s1-aaaaa\n$")
        self.seed(**{**self.state(), "turn": "p2", "n": 4})
        self.assertIsNone(self.tool(turn="p2"), "다음 사용자 말에서 또 떴다")
        self.assertIsNone(self.stop(), "이미 알린 세션의 답을 되돌렸다")

    def test_new_prompt_starts_over(self):
        self.seed(turn="p1", n=4)
        self.assertIsNone(self.tool(turn="p2"))
        self.assertEqual(self.state()["n"], 1)

    def test_parallel_tools_nudge_once(self):
        """한 응답에서 도구 열여섯 개가 함께 불린 꼴."""
        for k in range(3):
            sid = f"par{k}-aaaaaaa"
            with self.subTest(sid):
                running = [self.start(self.payload(sid=sid)) for _ in range(16)]
                self.assertEqual(sum(1 for p in running if self.finish(p)), 1)
                self.assertEqual(self.log().count(f"sid={sid[:8]}"), 1)

    def test_subagent_tools_do_not_count(self):
        self.seed(turn="p1", n=4)
        self.assertIsNone(self.tool(agent_id="a1", agent_type="Explore"))
        self.assertEqual(self.state()["n"], 4)

    def test_found_by_command_or_log(self):
        for cmd in ('wiki find "a" "b"', "'/a b/bin/wiki' find x", "cd x && python3 scripts/wiki-search.py 'a'"):
            with self.subTest(cmd):
                self.seed(turn="p1", n=4)
                self.assertIsNone(self.tool("Bash", cmd=cmd))
                self.assertIsNone(self.tool())
                self.assertIsNone(self.stop())
                self.assertTrue(self.state()["found"])
        with open(os.path.join(self.inbox, ".search.log"), "w", encoding="utf-8") as f:
            f.write("[2026-12-24 19:07:56] 검색 | sid=logged-a | 말=4 결과=15 강함=3 후보=2 | a.md | 말 / 말\n")
        self.seed("logged-aaaa", turn="p1", n=4)
        self.assertIsNone(self.tool(sid="logged-aaaa"))
        self.seed("other-aaaaa", turn="p1", n=4)
        self.assertIsNotNone(self.tool(sid="other-aaaaa"), "다른 세션이 찾은 것으로 넘어갔다")

    def test_private_workspace_is_left_alone(self):
        self.seed(turn="p1", n=4)
        self.assertIsNone(self.tool(cwd="/Users/x/Project/private/me"))
        self.assertIsNone(self.stop(cwd="/Users/x/Project/private"))


class WhoTest(NudgeCase):
    def fifth(self, sid, env):
        self.seed(sid, turn="p1", n=4)
        return self.tool(sid=sid, env=env)


    def test_unattended_is_never_touched(self):
        cases = {"claude -p": {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, "모르는 진입점": {"CLAUDE_CODE_ENTRYPOINT": "other"},
                 "진입점 없음": {"CLAUDE_CODE_ENTRYPOINT": ""}, "정본화·야간": {"WIKI_AUTOCAPTURE": "1"}}
        for name, env in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.fifth("s1-aaaaaaaa", env))
                self.assertIsNone(self.tool("ExitPlanMode", env=env))
                self.assertIsNone(self.stop(env=env))
                self.assertIsNone(self.run_hook({"hook_event_name": "SubagentStart", "agent_type": "Explore", "session_id": "s1-aaaaaaaa"}, **env))
        self.assertEqual(self.log(), "")

    def test_almost_empty_wiki_is_left_alone(self):
        """찾아도 나올 것이 없는데 알리면 방해만 된다."""
        os.remove(os.path.join(self.inbox, "2026-01-01-n0.md"))
        self.assertIsNone(self.fifth("s1-aaaaaaaa", {}))
        self.assertIsNone(self.stop())

    def test_plain_headless_leaves_no_state(self):
        self.tool(env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
        self.assertFalse(os.path.exists(self.states))

    def test_subagent_start(self):
        def start(kind):
            return self.run_hook({"hook_event_name": "SubagentStart", "agent_type": kind, "agent_id": "a1", "session_id": "s1-aaaaaaaa", "cwd": self.work})
        for kind in ("Explore", "Plan"):
            got = start(kind)["hookSpecificOutput"]
            self.assertEqual(got["hookEventName"], "SubagentStart")
            self.assertIn("wiki find", got["additionalContext"])
        self.assertIsNone(start("general-purpose"))


class PlanTest(NudgeCase):
    def test_sent_back_once(self):
        got = self.tool("ExitPlanMode")["hookSpecificOutput"]
        self.assertEqual(got["permissionDecision"], "deny")
        self.assertIn("찾아봄", got["permissionDecisionReason"])
        self.assertIsNone(self.tool("ExitPlanMode"), "두 번째도 막았다")
        self.assertIn("찾기알림 | 이유=계획 | sid=s1-aaaaa", self.log())
        self.seed(**{**self.state(), "turn": "p1", "n": 4})
        self.assertIsNone(self.tool(), "계획에서 알린 세션에 또 알렸다")

    def test_still_checked_after_a_nudge(self):
        self.seed(nudged="도구5")
        self.assertIsNotNone(self.tool("ExitPlanMode"))

    def test_passes_when_found(self):
        self.seed(found=True)
        self.assertIsNone(self.tool("ExitPlanMode"))


class StopTest(NudgeCase):
    def test_sent_back_once(self):
        got = self.stop()
        self.assertEqual(got["decision"], "block")
        self.assertIn("wiki find", got["reason"])
        self.assertIn("되풀이하지 말고", got["reason"])
        self.assertIsNone(self.stop())
        self.assertIn("찾기알림 | 이유=답끝 | sid=s1-aaaaa", self.log())


    def test_left_alone(self):
        self.assertIsNone(self.stop("커밋했습니다. " + JUDGMENT))
        self.assertIsNone(self.stop(stop_hook_active=True))
        self.assertIsNone(self.stop(background_tasks=[{"id": "x"}]))
        self.assertIsNone(self.stop(agent_id="a1"))
        self.assertIsNone(self.stop(None))
        self.assertEqual(self.log(), "")


class BrokenTest(NudgeCase):
    """고장나면 통과한다."""
    def test_garbage_input(self):
        for raw in ("", "{깨진", "[]", "3", "{}", json.dumps({"hook_event_name": "PreToolUse"}), json.dumps({"hook_event_name": "Stop", "session_id": 3}),
                    json.dumps({"hook_event_name": "PreToolUse", "session_id": "s", "prompt_id": "p", "tool_name": "Bash", "tool_input": None})):
            with self.subTest(raw):
                self.assertIsNone(self.run_hook(raw))

    def test_state_that_cannot_be_written(self):
        """적을 수 없는데 막으면 끝없이 막게 된다."""
        with open(self.states, "w", encoding="utf-8") as f:
            f.write("폴더 자리에 파일이 있다")
        self.assertIsNone(self.tool("ExitPlanMode"))
        self.assertIsNone(self.stop())

    def test_broken_state_file(self):
        self.seed()
        with open(os.path.join(self.states, "s1-aaaaaaaa.find.json"), "w", encoding="utf-8") as f:
            f.write("{깨진")
        for _ in range(6):
            self.assertIsNone(self.tool())
        self.assertIsNone(self.stop())

    def test_locked_state_gives_up_quickly(self):
        import fcntl
        self.seed(turn="p1", n=4)
        with open(os.path.join(self.states, "s1-aaaaaaaa.find.json"), "r+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            t = time.time()
            self.assertIsNone(self.tool())
            self.assertLess(time.time() - t, 3)

    def test_session_id_cannot_leave_the_folder(self):
        self.tool(sid="../../../evil")
        self.assertEqual([n for n in os.listdir(self.states)], ["..-..-evil.find.json".lstrip(".-")])


class CleanTest(NudgeCase):
    def test_old_files_go_when_a_session_starts(self):
        os.makedirs(self.states)
        now = time.time()
        for name, days in (("old.json", 8), ("new.json", 6), ("old.find.json", 31), ("new.find.json", 8), ("keep.txt", 99)):
            path = os.path.join(self.states, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write("{}")
            os.utime(path, (now - days * 86400,) * 2)
        self.tool()
        self.assertEqual(sorted(os.listdir(self.states)), ["keep.txt", "new.find.json", "new.json", "s1-aaaaaaaa.find.json"])


class JudgmentTest(unittest.TestCase):
    """판단이 든 답을 가르는 규칙. 문장은 모두 지어냈다."""
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("wiki_nudge", os.path.join(ROOT, "hooks/nudge.py"))
        cls.m = importlib.util.module_from_spec(spec)
        was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec.loader.exec_module(cls.m)
        finally:
            sys.dont_write_bytecode = was

    FILL = "\n" + "- 표의 숫자는 어제 받은 자료이고 오늘 값은 아직 없습니다.\n" * 25

    def test_judgment(self):
        for head in ("**아니요, 한 세션이 둘 다 맡는 편이 낫습니다.**", "가능합니다. 인증 번호는 자동화로 받는 것을 추천합니다.",
                     "느려진 원인은 색인이 두 번 만들어지는 것입니다.", "네, 차이가 납니다. 도구 목록이 더 실리기 때문입니다.",
                     "처음 실패한 것은 계정이 빠져서입니다."):
            with self.subTest(head):
                self.assertTrue(self.m.is_judgment(head + self.FILL))

    def test_not_judgment(self):
        for text in ("권장은 A안입니다.", "평범한 설명입니다." + self.FILL, "계획을 정리하면 이렇습니다." + self.FILL,
                     "파일 다섯 개를 커밋했습니다. 원인은 아래에 적습니다." + self.FILL, "검토를 마쳤고 결론은 보류입니다. 권장 순서는 아래와 같습니다." + self.FILL,
                     "초안을 `main` 에 합쳐 올렸습니다(`0e2d5d93`). 권장안은 아래입니다." + self.FILL, "검사가 진행 중입니다. 권장안은 끝나면 냅니다." + self.FILL, "말씀대로 고치고 있습니다. 권장안은 끝나면 냅니다." + self.FILL,
                     "# 「어떤 글」 요약\n권장하는 방법이 셋 나옵니다." + self.FILL, "이렇게 보내면 됩니다.\n```\n권장안\n" + "가" * 900 + "\n```", ""):
            with self.subTest(text[:40]):
                self.assertFalse(self.m.is_judgment(text))


if __name__ == "__main__":
    unittest.main()
