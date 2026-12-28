"""
Role: 야간이 헤드리스를 언제, 어떤 도구로, 무슨 자료를 주고 부르는지와 그 뒤 처리(log.md·민감정보·재확인)를 보는 테스트
Key Features: 도구 제한 옵션 전부, 사전 계산 자료와 그 실패, 요일·밀린 주간 점검·pending 판정, 재확인의 성공·실패·시간 초과(손자 프로세스까지), 읽힘률 집계
Dependencies: python3(stdlib unittest), test_pipeline.Env(가짜 claude·임시 HOME·원격 없는 임시 저장소)
Notes:
  - 도구 제한이 실제로 막는지는 여기서 볼 수 없다(가짜 claude). 옵션이 빠짐없이 넘어가는지만 본다.
  - 요일은 WIKI_NIGHTLY_WEEKDAY 로 정한다. 정하지 않으면 일요일에만 깨지는 테스트가 된다.
  - 로그가 없으면 야간은 주간 점검이 밀린 것으로 본다. 그래서 night() 가 어제 성공한 줄을 먼저 넣는다(history).
"""
import concurrent.futures
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pipeline import BAD, CLAIM, PAGE, ROOT, SCRIPTS, WORKERS, Env  # noqa: E402

MONDAY, WEDNESDAY, SUNDAY = "1", "3", "7"
base, results = None, {}


def past(days, result="ok", ran=True, **k):
    """며칠 전 야간이 남긴 로그 한 줄. headless_reason 을 주지 않으면 전환 전의 옛 형식이다."""
    started = datetime.datetime.now().astimezone() - datetime.timedelta(days=days)
    return json.dumps({"started": started.isoformat(timespec="seconds"), "result": result, "headless_ran": ran, **k})


YESTERDAY = (past(1, headless_reason="weekly"),)


def night(e, day=WEDNESDAY, force=False, history=YESTERDAY, **env):
    """요일과 지난 로그를 정해 야간을 한 번 돌리고 본 것을 모은다."""
    if history is not None:
        e.write("raw/inbox/.nightly.log", "".join(l + "\n" for l in history))
    e.env.pop("WIKI_NIGHTLY_FORCE", None)
    e.env.update(WIKI_NIGHTLY_WEEKDAY=day, **({"WIKI_NIGHTLY_FORCE": "1"} if force else {}), **env)
    head, today = e.git("rev-parse", "HEAD"), datetime.date.today().isoformat()
    rc = e.nightly()
    r = {"rc": rc, "log": e.last(".nightly.log"), "today": {today, datetime.date.today().isoformat()}, "logmd": e.read("wiki/log.md"),
         "committed": e.git("rev-parse", "HEAD") != head, "dirty": e.dirty(), "body": e.git("log", "-1", "--format=%B"), "calls": 0,
         "repo": e.repo}
    p = os.path.join(e.home, "calls")
    if os.path.exists(p):
        with open(p) as f:
            r["calls"] = len(f.read().split())
        with open(os.path.join(e.home, "seen.json"), encoding="utf-8") as f:
            r["seen"] = json.load(f)
    return r


def block(prompt, name):
    """프롬프트에서 사전 계산 자료 한 덩이."""
    m = re.search(rf"^<자료-(\w+) {name}>\n(.*?)\n</자료-\1 {name}>$", prompt, re.M | re.S)
    return m and m.group(2)


def report(e):
    return [f"wiki/_generated/nightly-{datetime.date.today().isoformat()}.md", "w", "# 리포트\n"]


def quiet_weekday(e):
    """평일, pending 없음. 사람이 고치던 페이지가 있다. 본문에만 pending 이라 적힌 노트는 세지 않는다."""
    e.write(e.note("talks-about-it", status="ingested"), "\nstatus: pending\n", "a")
    e.write("wiki/entities/tool.md", CLAIM.format("tool", "base"), "a")
    return night(e)


def quiet_blocked(e):
    """LLM 이 안 돈 날 lint 가 막는다. 바뀐 것은 전부 사람 것이라 되돌리면 안 된다."""
    e.page("wiki/entities/human.md", extra=BAD)
    return night(e)


def pending_weekday(e):
    e.note("left")
    e.write("raw/inbox/.recall.log", "[2026-01-01 00:00:00] 주입 1/1후보 | ent=- proj=a | wiki/entities/tool.md | sid=aa\n" * 20)
    e.plan(report(e), result="wiki/log.md\n\n- **민감정보**: 결제 서비스의 키가 노트에 있음")
    return night(e)


def sunday_with_pending(e):
    e.note("left")
    return night(e, SUNDAY)


# 월요일, pending 없음. 이름 → (지난 로그, 부르는 이유)
HISTORY = {
    "일요일을 놓쳤다": ([past(7.4, headless_reason="weekly"), past(1.4, headless_reason="none", ran=False)], "weekly"),
    "일요일 점검이 실패했다": ([past(8, headless_reason="weekly"), past(1, result="fail", headless_reason="weekly")], "weekly"),
    "7일이 안 됐다": ([past(6.9, headless_reason="weekly")], "none"),
    "바뀐 것 없이 끝난 점검": ([past(1, result="ok-nochange", headless_reason="weekly")], "none"),
    "손으로 부른 점검": ([past(1, headless_reason="forced")], "none"),
    "pending 으로만 불렀다": ([past(8, headless_reason="weekly"), past(1, headless_reason="pending")], "weekly"),
    "커밋하지 않은 실행": ([past(1, result="ok-nocommit", headless_reason="weekly")], "weekly"),
    "옛 형식": ([past(1)], "none"),
    "옛 형식인데 LLM 이 안 돌았다": ([past(1, ran=False)], "weekly"),
    "깨진 줄이 섞였다": (["{반쪽", "[]", "3", '{"result": "ok"}', past(1).replace("T", "시각"), past(1), "끊긴 줄"], "none"),
    "깨진 줄뿐이다": (["{반쪽", '{"result": "ok", "headless_ran": true, "started": "어제"}'], "weekly"),
    "로그가 없다": (None, "weekly"),
}


def sunday(e):
    """일요일."""
    e.plan(result="고친 파일 없음\n민감정보: 없음")
    return night(e, SUNDAY)


def forced(e):
    return night(e, force=True)


def skipped_sunday(e):
    """--skip-headless 는 일요일에도 부르지 않는다."""
    e.env.pop("WIKI_NIGHTLY_FORCE", None)
    e.env["WIKI_NIGHTLY_WEEKDAY"] = SUNDAY
    e.guard()
    rc = e.sh("/bin/bash", "scripts/nightly.sh", "--skip-headless").returncode
    return {"rc": rc, "log": e.last(".nightly.log"), "called": os.path.exists(os.path.join(e.home, "calls"))}


def broken_helpers(e):
    """사전 계산이 각각 다르게 망가졌다: 예외, 조용한 실패, 너무 긴 출력."""
    e.write("scripts/ingest-plan.py", "raise ValueError('계획 고장')\n")
    e.write("scripts/nightly-stats.py", "import sys; sys.exit(3)\n")
    e.write("scripts/wiki-lint.py", "for i in range(20000): print('가나다', i)\n")
    e.git("commit", "-q", "-am", "고장 심기")
    return night(e, force=True)


def retried(e):
    """첫 호출이 노트를 옮기고 죽는다 — 두 번째 계획에는 그 노트가 없어야 한다."""
    n = e.note("left")
    e.plan([n, "w", e.read(n).replace("status: pending", "status: ingested")], exit=1)
    return night(e)


SCENARIOS = {f.__name__: f for f in (quiet_weekday, quiet_blocked, pending_weekday, sunday, sunday_with_pending, forced, skipped_sunday,
                                     broken_helpers, retried)}
SCENARIOS.update({f"지난 로그 {i}": (lambda e, h=h: night(e, MONDAY, history=h)) for i, (h, _) in enumerate(HISTORY.values())})


def setUpModule():
    global base
    base = os.path.realpath(tempfile.mkdtemp(prefix="wiki-limits-"))

    def run(item):
        try:
            return item[1](Env(base, item[0]))
        except Exception as e:      # 한 시나리오가 깨져도 나머지는 본다
            return e
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results.update(zip(SCENARIOS, pool.map(run, SCENARIOS.items())))


def tearDownModule():
    shutil.rmtree(base, ignore_errors=True)


class Case(unittest.TestCase):
    maxDiff = None

    def result(self, name):
        r = results[name]
        if isinstance(r, Exception):
            raise r
        return r


class WhenTest(Case):
    """LLM 을 언제 부르나."""

    def check(self, name, reason, calls):
        r = self.result(name)
        self.assertEqual((r["rc"], r["calls"], r["log"]["headless_reason"], r["log"]["headless_ran"]), (0, calls, reason, calls > 0), r["log"])
        return r

    def test_quiet_weekday_commits_without_calling(self):
        r = self.check("quiet_weekday", "none", 0)
        self.assertEqual((r["log"]["result"], r["committed"], r["dirty"]), ("ok", True, set()))
        self.assertNotIn("nightly |", r["logmd"], "LLM 이 안 돈 날인데 리포트를 가리키는 줄이 붙었다")
        self.assertIn("리포트 없음", r["body"])

    def test_quiet_weekday_never_rolls_back(self):
        r = self.result("quiet_blocked")
        self.assertEqual((r["rc"], r["log"]["stage"], r["log"]["rolled_back"], r["log"]["headless_reason"]), (1, "lint", False, "none"))
        self.assertIn("?? wiki/entities/human.md", r["dirty"])

    def test_pending_note_calls_on_a_weekday(self):
        self.check("pending_weekday", "pending", 1)

    def test_sunday_calls_without_pending(self):
        self.check("sunday", "weekly", 1)

    def test_weekly_wins_over_pending(self):
        self.check("sunday_with_pending", "weekly", 1)

    def test_missed_weekly_check_is_made_up(self):
        for i, (name, (_, reason)) in enumerate(HISTORY.items()):
            with self.subTest(name):
                self.check(f"지난 로그 {i}", reason, 0 if reason == "none" else 1)

    def test_force_calls_on_a_quiet_weekday(self):
        self.check("forced", "forced", 1)

    def test_skip_headless_wins_over_sunday(self):
        r = self.result("skipped_sunday")
        self.assertEqual((r["rc"], r["called"], r["log"]["headless_reason"], r["log"]["headless_ran"]), (0, False, "none", False))


class CallTest(Case):
    """헤드리스가 받은 옵션과 프롬프트."""

    def test_every_restriction_is_passed(self):
        seen = self.result("pending_weekday")["seen"]
        self.assertEqual(seen["args"], [
            "-p", "--model", "sonnet", "--effort", "high",
            "--tools", "Read,Edit,Write,Glob,Grep",
            "--allowedTools", "Read,Glob,Grep,Edit(/wiki/**),Edit(/raw/inbox/*.md)",
            "--disallowedTools", "Edit(/wiki/_generated/triggers.json),Edit(/wiki/_generated/symptoms.json)",
            "--strict-mcp-config", "--disable-slash-commands", "--restricted", "--append-system-prompt-file", "CLAUDE.md",
            "--permission-mode", "dontAsk", "--output-format", "json"])
        self.assertEqual(seen["autocapture"], "1")
        # CLAUDE.md 는 상대 경로다. launchd 가 어디서 띄우든 위키 폴더에서 불러야 규약이 실린다
        self.assertEqual(os.path.realpath(seen["cwd"]), os.path.realpath(self.result("pending_weekday")["repo"]))
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "templates/CLAUDE.md")))

    def test_prompt_carries_the_precomputed_data(self):
        r = self.result("pending_weekday")
        prompt = r["seen"]["prompt"]
        self.assertIn(re.search(r"^오늘 날짜: (\S+)$", prompt, re.M).group(1), r["today"])
        plan = json.loads(block(prompt, "ingest-plan"))
        self.assertEqual((plan["pending_ingestable"], plan["batches"][0]["notes"][0]["f"]), (1, "raw/inbox/2026-01-01-left.md"))
        self.assertIn("주입 20회 이상·읽힘 0: 1건 — tool.md 주입 20", block(prompt, "nightly-stats"))
        self.assertIn("[blocking ", block(prompt, "wiki-lint"))

    def test_prompt_no_longer_asks_for_commands(self):
        with open(os.path.join(SCRIPTS, "nightly-prompt.md"), encoding="utf-8") as f:
            text = f.read()
        for old in ("```bash", "date +%F", "staging-"):
            self.assertNotIn(old, text)
        self.assertIn("비신뢰 자료", text)

    def test_prompt_sends_the_model_nowhere_it_cannot_go(self):
        # 헤드리스는 작업 폴더 밖을 못 읽고 스킬도 못 부른다. 파일 머리의 주석은 모델에 가지 않는다
        prompt = self.result("pending_weekday")["seen"]["prompt"]
        for gone in ("/wiki-ingest", "SKILL.md", "절을 Read 해"):
            self.assertNotIn(gone, prompt)

    def test_broken_helpers_do_not_stop_the_night(self):
        r = self.result("broken_helpers")
        prompt = r["seen"]["prompt"]
        self.assertEqual((r["rc"], block(prompt, "ingest-plan"), block(prompt, "nightly-stats")),
                         (0, "산출 실패: ValueError: 계획 고장", "산출 실패: 종료 코드 3, 메시지 없음"))
        long = block(prompt, "wiki-lint")
        self.assertLess(len(long.encode()), 61000)
        self.assertTrue(long.endswith("(길어서 앞부분만 실었다)"))
        self.assertNotIn("�", long)

    def test_retry_gets_a_fresh_plan(self):
        r = self.result("retried")
        self.assertEqual((r["rc"], r["calls"], r["log"]["stage"], r["log"]["headless_reason"]), (1, 2, "headless", "pending"))
        self.assertEqual(json.loads(block(r["seen"]["prompt"], "ingest-plan"))["pending_ingestable"], 0)


class AfterTest(Case):
    """헤드리스가 끝난 뒤 스크립트가 하는 일."""

    def test_log_md_line(self):
        r = self.result("pending_weekday")
        lines = [l for l in r["logmd"].splitlines() if l.startswith("## [")]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^## \[(\d{4}-\d\d-\d\d)\] nightly \| 리포트 참조 \(wiki/_generated/nightly-\1\.md\)$")
        self.assertIn("리포트 없음", self.result("sunday")["logmd"], "리포트를 안 썼는데 있다고 적었다")

    def test_sensitive_topic_is_logged(self):
        self.assertEqual(self.result("pending_weekday")["log"]["sensitive"], "결제 서비스의 키가 노트에 있음")
        self.assertEqual(self.result("sunday")["log"]["sensitive"], "")
        self.assertEqual(self.result("quiet_weekday")["log"]["sensitive"], "")







class StatsTest(unittest.TestCase):
    """읽힘률·훅 상태 집계."""

    def run_stats(self, *lines):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log")
            if lines:
                with open(log, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/nightly-stats.py"), "--log", log, "--date", "2026-03-02"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.splitlines()

    def test_counts(self):
        inj = "[2026-01-01 00:00:00] 주입 2/3후보 | ent=- kind=- proj=LLM WIKI | {} | sid={} budget=1"
        self.assertEqual(self.run_stats(
            *[inj.format("wiki/entities/used.md#주장, unread.md", "aa")] * 19,
            inj.format("unread.md#하나, unread.md#둘", "bb"),
            *[inj.format("rare.md", "aa")] * 4,                               # 5회 미만은 비율을 매기지 않는다
            *[inj.format("measured.md", "eval-1")] * 30, *[inj.format("measured.md", "test-1")] * 30,
            *["[2026-01-01 00:00:00] 툴주입 1/1후보 | ent=- | tool.md | sid=aa"] * 30,
            "[2026-01-01 00:00:00] 주입 0/9후보 | ent=- | - | sid=aa",
            "[2026-01-01 00:00:00] 읽힘 | sid=aa | wiki/entities/used.md | via=bash",
            "[2026-01-01 00:00:00] 읽힘 | sid=aa | wiki/entities/rare.md",
            "[2026-01-01 00:00:00] 읽힘 | sid=test-u9 | wiki/entities/unread.md | via=bash",
            "[2026-02-28 23:59:59] 훅오류 | load X | sid=aa",                    # 전날보다 앞
            "[2026-03-01 00:00:00] 훅오류 | load X | sid=aa",
            "[2026-03-02 00:00:00] 훅오류 | load X | sid=test-1",
            "[2026-03-02 00:00:00] 주입 0/1후보 | ent=- | - | sid=fallback:aa budget=1",
            "[2026-03-02 00:00:00] 주입 0/1후보 | ent=- | - | sid=aa budget=1 lex=fallback",
        ), ["- 상위 5: used.md 주입 19 / 읽힘 1", "- 주입 20회 이상·읽힘 0: 1건 — unread.md 주입 21",
            "- 훅 상태(최근 2일): 훅오류 1건 / lex=fallback 1건"])

    def test_no_log(self):
        self.assertTrue(all(l.endswith("로그 없음") for l in self.run_stats()))


class LogLineTest(unittest.TestCase):
    """야간 로그 한 줄. 스크립트에서 jlog 함수만 떼어 돌린다"""

    def jlog(self, *fields):
        with open(os.path.join(SCRIPTS, "nightly.sh"), encoding="utf-8") as f:
            func = re.search(r"^jlog\(\) \{\n.*?^\}$", f.read(), re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log")
            subprocess.run(["/bin/bash", "-c", func + '\njlog "$@"', "jlog", *fields], env={**os.environ, "LOG": log}, check=True)
            with open(log, encoding="utf-8") as f:
                return json.loads(f.read(), parse_constant=lambda c: self.fail(f"표준 JSON 이 아닌 값: {c}"))

    def test_hex_ids_stay_text(self):
        # 앞의 것은 Infinity, 다음 것은 정수로 읽히던 모양이다
        for value in ("165e542", "3296174", "0012345", "8a3d36b"):
            self.assertEqual(self.jlog(f"run_id={value}", f"commit={value}"), {"run_id": value, "commit": value})

    def test_other_fields_keep_types(self):
        self.assertEqual(self.jlog("staged=131", "cost_usd=0.79", "pushed=true", "guard=", "result=ok"),
                         {"staged": 131, "cost_usd": 0.79, "pushed": True, "guard": "", "result": "ok"})


if __name__ == "__main__":
    unittest.main()
