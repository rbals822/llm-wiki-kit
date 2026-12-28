"""
Role: 문구 일치 소환의 회귀 테스트 — 오류로 나온 자리 판정, 실행 직후·실패 훅, 되풀이 문구 빼기, 빌더의 증상 색인과 새 분류, 재생 시험
Key Features: 판정 규칙 표(오류로 나온 줄 / 인용된 줄), 임시 wiki 에서 훅을 실제 프로세스로 실행, 세션당 1회·예산·상태 파일 보존,
              symptoms.json 형식과 우선순위, type·when·scope·entity 읽기, 가짜 대화 기록 재생과 되풀이 문구 목록
Dependencies: python3(stdlib unittest), tests/recall/test_index.py 의 임시 wiki, scripts/recall_text.py·symptom-replay.py·symptom-mute.py,
              환경변수 RECALL_HOOKS_DIR(기본 ~/.claude/hooks)
Notes:
  - 판정 표의 줄은 실제 기록에서 본 모양이다. 이름과 경로는 지어낸 것으로 바꿨다.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_index
from test_index import ROOT, recall_text

FEEDBACK, FAILURE = "symptom_output.py", "symptom_failure.py"
ZSH = "no matches found"
GIT = "could not read file '-'"


class RuleTest(unittest.TestCase):
    def judge(self, phrase, text, cmd="run.sh"):
        return recall_text.is_error_line(cmd, recall_text.symptom_window(text), phrase)

    def test_error_lines(self):
        for phrase, text, cmd in (
            (ZSH, "(eval):1: no matches found: --include=*.ts", "grep -rn x --include=*.ts ."),
            (ZSH, "a.md\n(eval):12: no matches found: docs/*수액*", "cat a.md; ls docs/*수액*"),
            (ZSH, "zsh:3: no matches found: x*", "zsh -c 'ls x*'"),
            # 셸이 직접 낸 오류는 기록을 읽는 명령에서도 오류다
            (ZSH, "(eval):1: no matches found: *.jsonl", "ls ~/.claude/projects/*/*.jsonl"),
            (GIT, "error: could not read file '-'", "git merge -F - x"),
            ("remote: Repository not found", "remote: Repository not found.\nfatal: x", "git fetch 2>&1 | tail -2"),
            ("Could not resolve host", "curl: (6) Could not resolve host: example.com", "curl x"),
            ("is not supported for this image model", "Complexity 'medium' is not supported for this image model.", "gti"),
            ("In-app message is expired", "12:50:37.301 [Mgr] java.lang.Exception: In-app message is expired. Doing", "adb logcat"),
            ("Failed to fetch", '{"check1":{"err":"TypeError: Failed to fetch"}}', "node q.js"),
            ("Failed to fetch", "lib.chrome.ChromeError: 탭 안 오류: TypeError: Failed to fetch", "python3 q.py"),
            ("Failed to fetch", "\x1b[31mTypeError: Failed to fetch\x1b[0m", "node q.js"),
            # 파이썬 스택: 던진 소스 줄이 먼저, 진짜 오류 줄이 끝에
            ("cannot open book", 'Traceback (most recent call last):\n    raise BookError("cannot open book")\n'
                                 'x.BookError: cannot open book', "python3 a.py"),
            # 문구가 한국어면 한국어 줄이라도 오류일 수 있다
            ("승인 기록이 없습니다", "오류: 승인 기록이 없습니다", "node a.js"),
        ):
            with self.subTest(text):
                self.assertTrue(self.judge(phrase, text, cmd))

    def test_quoted_lines(self):
        for phrase, text, cmd in (
            (ZSH, '**실측**: zsh가 "no matches found" 에러를 낸다', "cat zsh.md"),
            (ZSH, "`no matches found` 는 1,066번 났다", "cat plan.md"),
            (ZSH, "#326 [결과] (eval):1: no matches found: *.md\n(eval):1: no matches found: *.md", "sed -n 1,9p log.md"),
            (ZSH, "결과 07:52 | (eval):1: no matches found: *.ts", "python3 ctx.py"),
            (GIT, "- **`git merge -F -` 는 could not read file '-' 로 끝난다**", "cat git.md"),
            (GIT, "docs/git.md:12:error: could not read file '-'", "grep -rn 'could not' docs"),
            (GIT, "12-error: could not read file '-'", "grep -n -B2 x a.md"),
            (GIT, "    67\terror: could not read file '-'", "cat -n a.log"),
            (GIT, "+error: could not read file '-'", "git diff"),
            (GIT, "     12 error: could not read file '-'", "sort a.log | uniq -c"),
            ("XSRF check failed", "// 「XSRF check failed」 403 이다", "sed -n 1,9p a.mjs"),
            ("adb: device not found", "정리 단계의 adb: device not found 로 죽는다", "cat a.md"),
            ("Failed to fetch", 'const E = { message: "TypeError: Failed to fetch" };', "cat a.test.ts"),
            ("JSONDecodeError", "    except json.JSONDecodeError as e:", "cat a.py"),
            ("remote: Repository not found", "remote: Repository not found.", "python3 show.py ~/.claude/projects/a/b.jsonl"),
            ("Failed to fetch", "x" * 400 + " Failed to fetch", "cat big.json"),
        ):
            with self.subTest(text[:60]):
                self.assertFalse(self.judge(phrase, text, cmd))

    def test_phrase_written_by_the_command_itself(self):
        repo = "remote: Repository not found"
        for phrase, text, cmd in (
            (ZSH, "no matches found", "echo 'no matches found'"),
            (ZSH, "(eval):1: no matches found: *.ts", "echo '(eval):1: no matches found: *.ts'"),
            (ZSH, "(eval):1: no matches found: *.ts", "grep -h 'no matches found' notes.txt"),
            (ZSH, "zsh:3: no matches found: a*", "cd x; grep -rh \"no matches\" notes"),
            (repo, repo + ".", "rg -N 'fatal|repository not found' notes.txt"),
            (repo, "x\n" + repo + ".", f"printf 'x\\n%s.\\n' '{repo}'"),
        ):
            with self.subTest(cmd):
                self.assertFalse(self.judge(phrase, text, cmd))
        for phrase, text, cmd in (
            # 문구를 검색하는 명령에서도 셸은 진짜 오류를 낸다. 못 찾은 파일 이름이 명령에 있다
            (ZSH, "(eval):1: no matches found: *.없음", "grep -c 'no matches found' *.없음"),
            # 다른 명령의 출력을 거르는 grep 은 진짜 오류를 지나가게 한다
            (repo, repo + ".", "git fetch 2>&1 | grep -i 'not found'"),
            (repo, repo + ".", "grep -c x a.md; git fetch"),
        ):
            with self.subTest(cmd):
                self.assertTrue(self.judge(phrase, text, cmd))

    def test_memory_notes_folder_is_not_a_transcript(self):
        cmd = "cat ~/.claude/projects/p/memory/a.md; git fetch"
        self.assertTrue(self.judge("remote: Repository not found", "remote: Repository not found.", cmd))

    def test_window_keeps_both_ends_and_drops_the_cut_line(self):
        n = recall_text.SYMPTOM_HEAD + recall_text.SYMPTOM_TAIL
        text = "머리\n" + "가" * (2 * n) + GIT + "\n" + "나" * (recall_text.SYMPTOM_TAIL - 20) + "\nerror: 끝"
        win = recall_text.symptom_window(text)
        self.assertLessEqual(len(win), n + 1)
        self.assertTrue(win.startswith("머리") and win.endswith("error: 끝"))
        self.assertNotIn(GIT, win, "줄 중간에서 잘린 조각이 줄 첫머리로 보인다")

    def test_longer_phrase_first(self):
        items = [{"s": "read file", "p": "a", "t": "a"}, {"s": "could not read file", "p": "b", "t": "b"}]
        self.assertEqual([x["p"] for x in recall_text.symptom_match(items, "git x", "error: could not read file '-'")], ["b", "a"])


class HookCase(unittest.TestCase):
    """임시 wiki 에 훅 사본을 두고 프로세스로 돌린다."""
    ITEMS = [{"s": ZSH, "p": "wiki/entities/zsh.md#glob", "t": "zsh 는 글롭이 안 맞으면 명령을 멈춘다"},
             {"s": GIT, "p": "wiki/entities/git.md#merge", "t": "git merge -F - 는 표준 입력을 안 읽는다"}]
    ERR = "(eval):1: no matches found: *.ts"

    def setUp(self):
        self.w = test_index.Wiki()
        self.addCleanup(shutil.rmtree, self.w.root, True)
        self.log = os.path.join(self.w.root, "raw/inbox/.recall.log")
        self.state = os.path.join(self.w.root, "raw/inbox/.recall-state/s1.json")
        self.symptoms(self.ITEMS)

    def symptoms(self, items):
        self.w.write("wiki/_generated/symptoms.json", json.dumps({"v": 1, "items": items}, ensure_ascii=False))

    def mute(self, *phrases):
        self.w.write("wiki/_generated/symptom-mute.json", json.dumps({"v": 1, "made": "2026-12-24", "items": [
            {"s": s, "p": "x", "sessions": 9, "times": 41} for s in phrases]}, ensure_ascii=False))

    def install(self, name):
        os.makedirs(os.path.join(self.w.root, "hooks"), exist_ok=True)
        shutil.copy(os.path.join(ROOT, "hooks", name), os.path.join(self.w.root, "hooks"))

    def run_hook(self, name, payload, **env):
        e = {k: v for k, v in os.environ.items() if k != "WIKI_AUTOCAPTURE" and not k.startswith("LLM_WIKI")}
        e["HOME"] = self.w.root
        r = subprocess.run([sys.executable, "-B", os.path.join(self.w.root, "hooks", name)], capture_output=True, text=True,
                           timeout=20, env={**e, **env}, input=payload if isinstance(payload, str) else json.dumps(payload))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout else None

    def read_log(self):
        if not os.path.exists(self.log):
            return ""
        with open(self.log, encoding="utf-8") as f:
            return f.read()

    def read_state(self):
        with open(self.state, encoding="utf-8") as f:
            return json.load(f)

    def write_state(self, **st):
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(st, f)


class FeedbackHookTest(HookCase):
    def setUp(self):
        super().setUp()
        self.install(FEEDBACK)

    def post(self, out, cmd="ls *.ts; echo", tool="Bash", sid="s1", **env):
        resp = out if not isinstance(out, str) else {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}
        return self.run_hook(FEEDBACK, {"hook_event_name": "PostToolUse", "session_id": sid, "tool_name": tool, "cwd": "/tmp",
                                        "tool_input": {"command": cmd}, "tool_response": resp}, **env)

    def test_injects_once_per_session_without_prior_state(self):
        got = self.post(self.ERR)
        self.assertEqual(got["hookEventName"], "PostToolUse")
        self.assertIn("wiki/entities/zsh.md#glob", got["additionalContext"])
        self.assertIn(self.ITEMS[0]["t"], got["additionalContext"])
        st = self.read_state()
        self.assertEqual(st["injected"], ["wiki/entities/zsh.md#glob"])
        self.assertEqual(st["tokens"], len(got["additionalContext"]) // 2)
        self.assertIsNone(self.post(self.ERR), "같은 세션에서 두 번 떴다")
        self.assertIsNotNone(self.post(self.ERR, sid="s2"))
        self.assertRegex(self.read_log(), r"문구주입 1/1후보 \| via=ok \| zsh\.md#glob \| sid=s1 budget=\d+")
        self.assertIn("문구침묵(중복)", self.read_log())

    def test_second_phrase_still_fires_after_first(self):
        self.post(self.ERR)
        got = self.post(self.ERR + "\nerror: " + GIT)
        self.assertIn("git.md#merge", got["additionalContext"])

    def test_one_item_per_output(self):
        got = self.post(self.ERR + "\nerror: " + GIT)
        self.assertEqual(got["additionalContext"].count("└"), 1)

    def test_silent_cases(self):
        self.assertIsNone(self.post("평범한 출력"))
        self.assertIsNone(self.post('zsh 가 "no matches found" 를 낸다', cmd="cat zsh.md"))
        self.assertIsNone(self.post(self.ERR, tool="Read"))
        self.assertIsNone(self.post(self.ERR, WIKI_AUTOCAPTURE="1"))
        self.assertIsNone(self.run_hook(FEEDBACK, ""))
        self.assertIsNone(self.run_hook(FEEDBACK, "{깨진"))
        self.assertFalse(os.path.exists(self.state))
        self.assertEqual(self.read_log(), "")

    def test_response_shapes(self):
        self.assertIsNotNone(self.post({"stdout": "", "stderr": self.ERR}))
        self.assertIsNotNone(self.run_hook(FEEDBACK, {"session_id": "s2", "tool_name": "Bash", "tool_input": {"command": "x"},
                                                      "tool_response": self.ERR}))
        for sid, bad in enumerate((None, [], 3, {}, {"stdout": None}, {"stdout": self.ERR, "isImage": True})):
            self.assertIsNone(self.post(bad, sid=f"b{sid}"), repr(bad))

    def test_missing_or_broken_index_is_silent(self):
        os.unlink(os.path.join(self.w.root, "wiki/_generated/symptoms.json"))
        self.assertIsNone(self.post(self.ERR))
        self.w.write("wiki/_generated/symptoms.json", "{")
        self.assertIsNone(self.post(self.ERR))

    def test_muted_phrase_is_only_logged(self):
        self.mute(ZSH)
        self.assertIsNone(self.post(self.ERR))
        self.assertFalse(os.path.exists(self.state), "띄우지 않은 것이 예산과 중복 억제에 들어갔다")
        self.assertRegex(self.read_log(), r"\] 문구침묵\(되풀이\) \| zsh\.md#glob \| sid=s1\n$")
        self.assertIn("git.md#merge", self.post(self.ERR + "\nerror: " + GIT)["additionalContext"], "빼지 않은 문구까지 침묵했다")

    def test_broken_mute_list_mutes_nothing(self):
        for k, body in enumerate(("{", "[]", '{"items": 3}', '{"items": [3]}', '{"v": 1}')):
            self.w.write("wiki/_generated/symptom-mute.json", body)
            self.assertIsNotNone(self.post(self.ERR, sid=f"m{k}"), body)

    def test_budget_shared_with_other_hooks(self):
        self.write_state(injected=["a.md"], tokens=2499, guided=True)
        self.assertIsNone(self.post(self.ERR))
        self.assertEqual(self.read_state(), {"injected": ["a.md"], "tokens": 2499, "guided": True})
        self.assertIn("문구침묵(예산)", self.read_log())

    def test_keeps_other_hooks_fields(self):
        self.write_state(injected=["a.md"], tokens=100, guided=True, read=["a.md"], shadowed=["b.md"])
        self.post(self.ERR)
        st = self.read_state()
        self.assertEqual((st["injected"], st["guided"], st["read"], st["shadowed"]),
                         (["a.md", "wiki/entities/zsh.md#glob"], True, ["a.md"], ["b.md"]))
        self.assertGreater(st["tokens"], 100)

    def test_read_record_unchanged_and_silent(self):
        self.write_state(injected=["wiki/entities/zsh.md#glob"], tokens=10, guided=True)
        path = os.path.join(self.w.root, "wiki/entities/zsh.md")
        self.assertIsNone(self.post("본문", cmd=f"cat '{path}'"))
        self.assertIsNone(self.post("본문", cmd=f"cat '{path}'"))
        self.assertIsNone(self.run_hook(FEEDBACK, {"session_id": "s1", "tool_name": "Read", "tool_input": {"file_path": path}}))
        self.assertEqual(self.read_state()["read"], ["wiki/entities/zsh.md"])
        self.assertEqual(self.read_log().count("읽힘 | sid=s1 | wiki/entities/zsh.md | via=bash"), 1)
        self.assertEqual(self.read_log().count("읽힘"), 1)


class FailureHookTest(HookCase):
    def setUp(self):
        super().setUp()
        self.install(FAILURE)

    def fail(self, err, cmd="ls *.ts", **over):
        return self.run_hook(FAILURE, {"hook_event_name": "PostToolUseFailure", "session_id": "s1", "tool_name": "Bash",
                                       "cwd": "/tmp", "tool_input": {"command": cmd}, "error": err, **over})

    def test_phrase_needs_no_product_name(self):
        got = self.fail("Exit code 1\n" + self.ERR)
        self.assertEqual(got["hookEventName"], "PostToolUseFailure")
        self.assertIn("zsh.md#glob", got["additionalContext"])
        self.assertIn("via=fail", self.read_log())

    def test_similar_words_alone_stay_silent(self):
        """제품 이름과 에러 낱말이 제목과 겹쳐도 띄우지 않는다."""
        self.w.page("ffmpeg", "- **ffmpeg 의 yuv420p 크로마 함정을 적은 완결된 주장 문장** — 근거\n")
        self.w.build()
        self.symptoms(self.ITEMS)      # 빌드가 빈 증상 색인으로 덮었다
        self.assertIsNone(self.fail("Exit code 1\nincompatible pixel format yuv420p", cmd="ffmpeg -i a.ts"))
        self.assertIsNotNone(self.fail("Exit code 1\n" + self.ERR, cmd="ffmpeg -i *.ts"))
        self.assertIsNone(self.fail("Exit code 1\n" + self.ERR, cmd="ffmpeg -i *.ts"))
        self.assertNotIn("실패", self.read_log())

    def test_missing_symptom_index_is_silent(self):
        os.unlink(os.path.join(self.w.root, "wiki/_generated/symptoms.json"))
        self.assertIsNone(self.fail("Exit code 1\n" + self.ERR))

    def test_muted_phrase_is_only_logged(self):
        self.mute(ZSH)
        self.assertIsNone(self.fail("Exit code 1\n" + self.ERR))
        self.assertFalse(os.path.exists(self.state))
        self.assertRegex(self.read_log(), r"\] 문구침묵\(되풀이\) \| zsh\.md#glob \| sid=s1\n$")

    def test_phrase_shared_between_two_hooks(self):
        self.install(FEEDBACK)
        self.fail("Exit code 1\n" + self.ERR)
        self.assertIsNone(self.run_hook(FEEDBACK, {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "ls *.ts"},
                                                   "tool_response": {"stdout": self.ERR, "stderr": ""}}))

    def test_interrupted_is_silent(self):
        self.assertIsNone(self.fail("Exit code 1\n" + self.ERR, is_interrupt=True))


class BuilderTest(unittest.TestCase):
    CLAIM = "- **도구가 이 오류를 내면 설정부터 확인하는 완결된 주장** — 근거"

    def setUp(self):
        self.w = test_index.Wiki()
        self.addCleanup(shutil.rmtree, self.w.root, True)

    def symptoms(self):
        self.w.build()
        with open(os.path.join(self.w.gen, "symptoms.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual((sorted(data), data["v"]), (["items", "v"], 1))
        return {x["s"]: (x["p"], x["t"]) for x in data["items"] if sorted(x) == ["p", "s", "t"]}

    def item(self, part):
        return next(n for n in self.w.idx["notes"] if part in n["f"] + "#" + n.get("a", ""))

    def test_page_and_note_symptoms(self):
        self.w.page("tool", self.CLAIM + "\n  - 증상: `error: bad config`, ``bad `quoted` value``\n\n"
                    "- **증상 줄이 없는 다른 주장도 함께 적어 둔 문장** — 근거\n")
        self.w.note("one", "노트 제목이다", status="pending", extra='symptoms: ["plain, with comma", "short"]\n')
        got = self.symptoms()
        self.assertEqual(set(got), {"error: bad config", "bad `quoted` value", "plain, with comma"})
        self.assertTrue(got["error: bad config"][0].startswith("wiki/entities/tool.md#도구가-이-오류를"))
        self.assertEqual(got["error: bad config"][1], self.item("tool.md#도구가")["t"])
        self.assertEqual(got["plain, with comma"], ("raw/inbox/2026-01-01-one.md", "노트 제목이다"))
        self.assertIn("짧아 버린 증상 문구 1개", self.w.stdout)

    def test_page_claim_wins_over_note(self):
        self.w.note("one", "노트 제목이다", status="pending", extra='symptoms: ["error: bad config"]\n')
        self.w.page("tool", self.CLAIM + "\n  - 증상: `error: bad config`\n")
        self.assertTrue(self.symptoms()["error: bad config"][0].startswith("wiki/entities/tool.md#"))

    def test_child_symptom_belongs_to_child_claim(self):
        self.w.page("tool", "## 여러 주장을 묶은 긴 소제목 하나\n\n" + self.CLAIM + "\n  - 증상: `error: bad config`\n")
        self.assertIn("#도구가-이-오류를", self.symptoms()["error: bad config"][0])

    def test_excluded_notes(self):
        sym = 'symptoms: ["phrase of {}"]\n'
        self.w.note("old", "뒤집힌 노트", status="superseded", extra=sym.format("old"))
        self.w.note("target", "지목된 노트", status="pending", extra=sym.format("target"))
        self.w.note("new", "뒤집은 노트", status="pending", extra=sym.format("new") + "supersedes: [target]\n")
        self.w.note("fact", "사실 노트", status="pending", extra="type: fact\n" + sym.format("fact"))
        self.w.note("decision", "결정 노트", status="pending", kind="decision", extra=sym.format("decision"))
        self.w.note("harness", "항상 적용할 노트", status="pending", kind="harness", extra=sym.format("harness"))
        self.assertEqual(set(self.symptoms()), {"phrase of new", "phrase of harness"})

    def test_type_decides_over_kind(self):
        for key, kind, extra in (("a", "harness", "type: pitfall\n"), ("b", "decision", "type: method\n"),
                                 ("c", "craft-visual", "type: principle\n"), ("d", "platform", "type: fact\n"),
                                 ("e", "harness", ""), ("f", "platform", "scope: always\n"),
                                 ("g", "harness", "type: decision\n"), ("h", "platform", "type: 모르는값\n")):
            self.w.note(key, f"노트 {key} 의 완결된 제목", status="pending", kind=kind, extra=extra)
        self.w.build()
        got = {os.path.basename(n["f"])[11:-3]: (n["k"], bool(n.get("shadow"))) for n in self.w.idx["notes"]}
        # 옛 harness(a)는 type 을 달아도 세기만 한다. 자동으로 띄워 본 v4 에서 새로 맞힌 것 없이 오발만 늘었다(note_schema.auto_eligible)
        self.assertEqual(got, {"a": ("harness", True), "b": ("verification", False), "c": ("craft-visual", False),
                               "e": ("harness", True), "f": ("harness", True), "h": ("platform", False)})

    def test_when_is_strong_text(self):
        cited = self.w.note("cited", "인용된 노트의 제목", extra='when: "두꺼비를 등록할 때"\n')
        self.w.note("free", "혼자 있는 노트의 제목", status="pending", extra="when: 개구리를 설명할 때\n")
        self.w.page("tool", self.CLAIM + f" ([[{cited}]])\n  - 언제: 도롱뇽을 옮길 때\n")
        self.w.build()
        notes = self.w.idx["notes"]
        strong = lambda w: [notes[i]["f"] for i in self.w.lex["post"][w][0]]
        self.assertEqual(strong("두꺼비"), ["wiki/entities/tool.md"])
        self.assertEqual(strong("도롱뇽"), ["wiki/entities/tool.md"])
        self.assertEqual(strong("개구리"), ["raw/inbox/2026-01-01-free.md"])
        self.assertFalse(any("때" in n["t"] for n in notes), "제목에 섞였다")

    def test_sub_page_belongs_to_product(self):
        self.w.page("claude-code", "- **입구 페이지에 남긴 완결된 주장 한 문장이다** — 근거\n")
        self.w.write("wiki/entities/claude-code-hooks.md", "---\ntype: entity\nentity: claude-code\nupdated: 2026-01-01\n---\n\n"
                     "# 훅\n\n> 요약\n\n" + self.CLAIM + "\n")
        self.w.build()
        n = self.item("claude-code-hooks.md#도구가")
        self.assertEqual((n["e"], n["pe"], n["vol"]), (["claude-code"], "claude-code", 1))
        self.assertNotIn("claude-code-hooks", self.w.idx["by_entity"])
        self.assertNotIn("pe", self.item("claude-code.md#입구"))

    def test_written_with_the_other_outputs(self):
        self.w.build()
        os.unlink(self.w.out)
        os.makedirs(self.w.out)            # 마지막 교체를 실패시킨다
        r = self.w.run()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([f for f in os.listdir(self.w.gen) if ".tmp" in f], [])


class ReplayTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("symptom_replay", os.path.join(ROOT, "scripts", "symptom-replay.py"))
        self.m = importlib.util.module_from_spec(spec)
        was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec.loader.exec_module(self.m)
        finally:
            sys.dont_write_bytecode = was
        self.w = test_index.Wiki()
        self.addCleanup(shutil.rmtree, self.w.root, True)
        self.n = 0

    def call(self, sid, cmd, out, error=False, day="2099-01-01"):
        self.n += 1
        cid = f"t{self.n}"
        use = {"message": {"content": [{"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": cmd}}]}}
        res = {"sessionId": sid, "timestamp": f"{day}T00:00:{self.n:02}", "message": {"content": [
            {"type": "tool_result", "tool_use_id": cid, "is_error": error, "content": out}]},
            "toolUseResult": f"Error: {out}" if error else {"stdout": out, "stderr": ""}}
        return json.dumps(use) + "\n" + json.dumps(res) + "\n"

    def test_counts_like_the_hooks(self):
        err = "(eval):1: no matches found: *.ts"
        body = (self.call("s1", "ls *.ts; echo", err) + self.call("s1", "ls *.ts; echo", err)
                + self.call("s2", "ls *.ts", "Exit code 1\n" + err, error=True)
                + self.call("s3", "cat zsh.md", '"no matches found" 를 낸다')
                + self.call("s4", "ls *.ts", err, day="2000-01-01")
                # 실행되지 않은 명령 — 훅이 불리지 않는다
                + self.call("s5", "ls *.ts", "PreToolUse:Bash hook error: " + err, error=True))
        os.makedirs(os.path.join(self.w.root, "p/sub"))
        self.w.write("p/a.jsonl", body)
        self.w.write("p/sub/copy.jsonl", body)          # 이어서 연 대화는 앞 기록을 다시 담는다
        n, fired, count = self.m.replay([{"s": ZSH, "p": "z", "t": "z"}], os.path.join(self.w.root, "p"), 30, jobs=1)
        self.assertEqual(n, 4)
        self.assertEqual([(x["sid"], x["via"]) for x in fired], [("s1", "ok"), ("s2", "fail")])
        c = count[ZSH]
        self.assertEqual((c["오류"], c["인용"], c["뜸"], len(c["세션"])), (3, 1, 2, 2))
        _, fired, count = self.m.replay([{"s": ZSH, "p": "z", "t": "z"}], os.path.join(self.w.root, "p"), 30, jobs=1, mute={ZSH})
        self.assertEqual((fired, count[ZSH]["오류"], count[ZSH]["뜸"]), ([], 3, 0), "뺀 문구도 세기는 해야 계속 빠져 있다")

    def mute_run(self, *args):
        out = os.path.join(self.w.root, "mute.json")
        r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "symptom-mute.py"), "--out", out, "--projects",
                            os.path.join(self.w.root, "p"), "--symptoms", os.path.join(self.w.root, "sym.json"), *args],
                           capture_output=True, text=True, timeout=60)
        return r, out

    def test_mute_list_from_transcripts(self):
        self.w.write("sym.json", json.dumps({"v": 1, "items": [{"s": ZSH, "p": "z.md", "t": "z"}, {"s": GIT, "p": "g.md", "t": "g"}]}))
        body = "".join(self.call(f"s{k}", "ls *.ts; echo", "(eval):1: no matches found: *.ts") for k in range(6))
        body += self.call("s0", "ls *.ts; echo", "(eval):1: no matches found: *.ts")
        body += "".join(self.call(f"s{k}", "git merge -F - x; echo", "error: " + GIT) for k in range(5))      # 5세션은 넘지 않은 것이다
        body += "".join(self.call(f"q{k}", "cat a.md", f"- `{GIT}` 는 인용이다") for k in range(9))
        os.makedirs(os.path.join(self.w.root, "p"))
        self.w.write("p/a.jsonl", body)
        for jobs in ("1", "2"):         # 맥에서는 갈래를 나누면 자식이 파일을 다시 불러온다
            r, out = self.mute_run("--jobs", jobs)
            self.assertEqual((r.returncode, r.stderr, r.stdout.count("\n")), (0, "", 1))
            with open(out, encoding="utf-8") as f:
                got = json.load(f)
            self.assertEqual((got["v"], got["items"]), (1, [{"s": ZSH, "p": "z.md", "sessions": 6, "times": 7}]))
            self.assertRegex(got["made"], r"^\d{4}-\d\d-\d\d$")
        self.assertEqual(recall_text.muted(out), {ZSH})
        # 볼 기록이 없으면 있던 목록을 지킨다
        os.unlink(os.path.join(self.w.root, "p/a.jsonl"))
        r, out = self.mute_run("--jobs", "1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(recall_text.muted(out), {ZSH})


if __name__ == "__main__":
    unittest.main()
