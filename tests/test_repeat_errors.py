"""
Role: 되풀이 오류 집계(scripts/repeat-errors.py)의 틀 만들기·세기·위키 대조를 보는 테스트
Key Features: 값·경로·식별자가 출력에 남지 않음, 성공으로 표시된 오류, 파일을 읽은 출력 거르기, 이어 받은 세션의 중복, 기간 밖 제외
Dependencies: python3(stdlib unittest)
Notes: 가짜 대화 기록과 가짜 위키만 쓴다. 스크립트는 자기 위치로 위키를 찾으므로 임시 폴더에 사본을 두고 돌린다
"""
import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts/repeat-errors.py")
spec = importlib.util.spec_from_file_location("repeat_errors", SCRIPT)
mod = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(mod)


class TemplateTest(unittest.TestCase):
    def test_values_never_survive(self):
        secrets = ("kim.minsu@corp.example", "/Users/someone/비밀 폴더/a.txt", "sk-live-abcdef0123456789abcdef", "010-1234-5678", "customer_id",
                   "https://x.example/p?token=abc", "context/acme/plan.md", "캠페인목록.xlsx", "$API_KEY", "7ee94f181d")
        for s in secrets:
            for line in (f"Error: request failed for {s} after retry", f"fatal: '{s}' does not appear to be a git repository",
                         f"(eval):3: no matches found: {s}", f"KeyError while loading the table: \"{s}"):
                with self.subTest(line):
                    out = mod.template(line)
                    for piece in (s, s.split("/")[-1], s.split("@")[0]):
                        self.assertNotIn(piece.lower(), out.lower())

    def test_same_error_becomes_one_template(self):
        a, b = (mod.template(f"(eval):{n}: no matches found: --include=*.{x}") for n, x in ((1, "md"), (12, "ts")))
        self.assertEqual((a, b), ("(eval):<n>: no matches found: <v>",) * 2)
        self.assertEqual(mod.template("Output too large (42.4KB). Full output saved to: /Users/a/b c/d.txt"),
                         mod.template("Output too large (131KB). Full output saved to: /Users/z/y.txt"))

    def test_apostrophe_is_not_a_quote_and_gate_names_stay(self):
        self.assertIn("doesn't want to proceed", mod.template("The user doesn't want to proceed with this tool use"))
        self.assertIn("push-gate:", mod.template("PreToolUse:Bash hook error: push-gate: 단독으로만 실행합니다"))

    def test_leftover_id_drops_the_line(self):
        self.assertEqual(mod.template("Error: bad token AbcdefghijklmnopqrstuvwxyzABCD given"), "")
        self.assertEqual(mod.template("Error: 42"), "")


class LinesTest(unittest.TestCase):
    def test_success_output_counts_only_fixed_shapes(self):
        z = "(eval):1: no matches found: *.md"
        self.assertEqual(mod.error_lines("앞\n" + z + "\n뒤", False, "ls *.md; echo 끝"), [z])
        self.assertEqual(mod.error_lines("처리에 실패한 error 이야기", False, "echo x"), [])
        self.assertEqual(mod.error_lines(z, False, None), [], "Bash 가 아닌 도구의 성공 출력은 보지 않는다")

    def test_output_of_a_reading_command(self):
        log = "TypeError: x is not a function\n(eval):1: no matches found: a*"
        self.assertEqual(mod.error_lines(log, False, "cd x && cat log.txt"), ["(eval):1: no matches found: a*"])
        self.assertEqual(len(mod.error_lines(log, False, "node app.js")), 2)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="repeat-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(self.dir + "/scripts")
        os.makedirs(self.dir + "/wiki/entities")
        os.makedirs(self.dir + "/projects/p")
        os.makedirs(self.dir + "/raw/inbox")
        for f in ("repeat-errors.py", "kit_paths.py", "oscompat.py", "recall_text.py", "note_schema.py", "privacy.py"):
            shutil.copy(os.path.join(os.path.dirname(SCRIPT), f), self.dir + "/scripts/")
        with open(self.dir + "/wiki/entities/zsh.md", "w") as f:
            f.write("zsh 는 `no matches found` 를 낸다")

    def session(self, name, *results, days=0, call=None):
        """results: (글, 오류 표시, 명령)"""
        at = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with open(f"{self.dir}/projects/p/{name}.jsonl", "w") as f:
            f.write("깨진 줄 \"tool_result\"\n")
            for i, (text, bad, command) in enumerate(results):
                cid = call or f"{name}-{i}"
                for kind, block in (("assistant", {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": command}}),
                                    ("user", {"type": "tool_result", "tool_use_id": cid, "is_error": bad, "content": [{"type": "text", "text": text}]})):
                    f.write(json.dumps({"type": kind, "timestamp": at, "message": {"content": [block]}}, ensure_ascii=False) + "\n")

    def run_it(self, *args):
        return subprocess.run([sys.executable, self.dir + "/scripts/repeat-errors.py", "--projects", self.dir + "/projects", *args],
                              capture_output=True, text=True, encoding="utf-8")

    def test_excluded_folder_is_not_counted(self):
        for i in range(5):
            self.session(f"s{i}", (f"Exit code 1\nwidget: the flux capacitor failed {i}", True, "widget"))
        self.assertIn("flux capacitor", self.run_it().stdout)
        os.makedirs(self.dir + "/conf")
        with open(self.dir + "/conf/config.json", "w") as f:
            json.dump({"exclude": ["/Users/x/private"]}, f)
        with open(self.dir + "/projects/p/s4.jsonl", "a") as f:
            f.write(json.dumps({"cwd": "/Users/x/private/me"}) + "\n")
        with mock.patch.dict(os.environ, LLM_WIKI_CONFIG_DIR=self.dir + "/conf"):
            self.assertNotIn("flux capacitor", self.run_it().stdout, "제외 폴더의 대화를 셌다")

    def test_table(self):
        for i in range(5):
            self.session(f"s{i}", (f"(eval):{i}: no matches found: secret{i}*", False, "ls secret*; true"),
                         (f"Exit code 1\nwidget: the flux capacitor failed on /Users/me/{i}", True, "widget"))
        self.session("old", ("(eval):1: no matches found: x*", False, "ls x*"), days=9)
        out = self.run_it().stdout
        self.assertIn("| 5 | 5 | 5 | `(eval):<n>: no matches found: <v>` | 예방 후보 | wiki/entities/zsh.md |", out)
        self.assertIn("| 5 | 5 | 0 | `widget: the flux capacitor failed on <p>` | 적재 후보 | - |", out)
        for gone in ("secret", "/Users/me"):
            self.assertNotIn(gone, out)

    def test_threshold_and_days(self):
        for i in range(4):
            self.session(f"s{i}", ("(eval):1: no matches found: x*", False, "ls x*"))
        self.session("old", ("(eval):1: no matches found: x*", False, "ls x*"), days=9)
        self.assertNotIn("no matches found", self.run_it().stdout)
        self.assertIn("| 5 | 5 |", self.run_it("--days", "30").stdout)
        self.assertIn("| 4 | 4 |", self.run_it("--min-sessions", "4").stdout)

    def test_resumed_sessions_count_once(self):
        for i in range(6):
            self.session(f"s{i}", ("(eval):1: no matches found: x*", False, "ls x*"), call="같은 호출")
        self.assertIn("되풀이된 틀 0종", self.run_it().stdout)

    def test_no_records_is_a_failure(self):
        r = self.run_it()
        self.assertEqual((r.returncode, r.stdout), (1, ""))


if __name__ == "__main__":
    unittest.main()
