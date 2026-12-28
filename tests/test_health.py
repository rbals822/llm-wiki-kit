"""
Role: 장애 알림(scripts/wiki-health.py)이 문제일 때만, 종류마다 하루 한 번 알리는지 임시 위키 폴더로 검사한다
Key Features: 정상 무출력, 신호별 알림과 경계, 밤 읽기가 돌았는가, 하루 한 번·새 종류·다음 날, 깨진 로그 줄, 동시 실행, 예외 알림, 무인 세션 침묵, --print
Dependencies: python3(stdlib unittest), scripts/wiki-health.py
Notes:
  - 스크립트를 서브프로세스로 돌린다. 훅으로 불릴 때의 계약(종료 코드 0, stderr 없음, JSON 한 줄)을 그대로 보기 위해서다.
  - 읽을 폴더와 상태 파일은 환경변수로 임시 폴더에 묶는다. 운영 raw/inbox 에는 닿지 않는다.
"""
import concurrent.futures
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
SCRIPT = os.path.join(ROOT, "scripts", "wiki-health.py")
HOUR = 3600


def ago(hours, zone=False):
    """몇 시간 전 시각. 야간 로그는 시간대가 붙고 정본화·소환 로그는 안 붙는다."""
    t = datetime.datetime.now() - datetime.timedelta(hours=hours)
    return (t.astimezone() if zone else t).isoformat(timespec="seconds")


class HealthCase(unittest.TestCase):
    """검사마다 정상 상태의 위키 폴더를 새로 만든다. 각 검사는 거기서 하나만 망가뜨린다."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="wiki-health-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.inbox = os.path.join(self.root, "raw", "inbox")
        os.makedirs(self.inbox)
        self.state = os.path.join(self.inbox, ".health.json")
        self.conf = os.path.join(self.root, "conf")
        self.config(nightly=True, backup=True, exclude=["/Users/x/Project/private"])
        self.note("done", "ingested", 100)
        self.note("fresh", "pending", 1)
        self.nightly(result="ok", hours=10)
        self.log(".canonicalize.log", json.dumps({"notes": ["done"], "result": "ok", "ts": ago(3)}))
        self.log(".recall.log", self.hook_error(1), self.hook_error(2))      # 두 건까지는 정상이다

    def config(self, **k):
        os.makedirs(self.conf, exist_ok=True)
        with open(os.path.join(self.conf, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"wiki": self.root, **k}, f)

    def note(self, stem, status, hours, body="본문"):
        p = os.path.join(self.inbox, stem + ".md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"---\ncaptured: 2026-01-01\nstatus: {status}\nkind: platform\n---\n\n# {stem}\n\n{body}\n")
        t = time.time() - hours * HOUR
        os.utime(p, (t, t))

    def log(self, name, *lines):
        with open(os.path.join(self.inbox, name), "a", encoding="utf-8") as f:
            f.write("".join(l + "\n" for l in lines))

    def nightly(self, hours=1, **rec):
        self.log(".nightly.log", json.dumps({"started": ago(hours, True), "finished": ago(hours, True), **rec}, ensure_ascii=False))

    @staticmethod
    def hook_error(hours, sid="0a1b2c3d", kind="KeyError"):
        return f"[{ago(hours).replace('T', ' ')}] 훅오류 | main {kind} at=symptom_output.py:10 | sid={sid}"

    def raw(self, *args, script=SCRIPT, **env):
        e = {k: v for k, v in os.environ.items() if k != "WIKI_AUTOCAPTURE" and not k.startswith("LLM_WIKI")}
        e.update({"HOME": self.root, "LLM_WIKI_CONFIG_DIR": self.conf, "WIKI_HEALTH_STATE": self.state, "CLAUDE_CODE_ENTRYPOINT": "cli", **env})
        r = subprocess.run([sys.executable, script, *args], capture_output=True, timeout=20, env=e, input=b"{}")
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        return r.stdout.decode("utf-8")

    def message(self, **env):
        """알림 글. 없으면 빈 문자열. 출력은 systemMessage 하나만 든 JSON 한 줄이어야 한다."""
        out = self.raw(**env)
        if not out:
            return ""
        self.assertEqual(out.count("\n"), 1)
        d = json.loads(out)
        self.assertEqual(list(d), ["systemMessage"])
        return d["systemMessage"]


class TestSignals(HealthCase):
    def test_healthy_is_silent_and_writes_nothing(self):
        before = sorted(os.listdir(self.inbox))
        self.assertEqual(self.raw(), "")
        self.assertEqual(sorted(os.listdir(self.inbox)), before)

    def test_old_pending(self):
        # 정본화가 시작도 못 하면 로그에 아무 흔적이 없다. 로그가 없어도 잡아야 한다
        os.remove(os.path.join(self.inbox, ".canonicalize.log"))
        self.note("stuck", "pending", 3)
        self.note("older", '"pending"', 50)
        msg = self.message()
        self.assertIn("정본화 안 된 노트 2건", msg)
        self.assertIn("50시간 전 older", msg)
        self.assertNotIn("락 충돌", msg)

    def test_pending_boundary_and_body_text(self):
        self.note("edge", "pending", 1.95)
        self.note("quote", "ingested", 100, body="예시:\nstatus: pending\n")
        self.assertEqual(self.message(), "")

    def test_deferred_pending_is_named(self):
        # 락 충돌로 밀린 노트는 야간이 가져간다. 같은 신호로 알리되 정상 대기임을 적는다
        self.note("wait", "pending", 3)
        self.log(".canonicalize.log", json.dumps({"note": "wait", "result": "deferred", "ts": ago(3)}))
        self.assertIn("1건은 락 충돌로 밀려", self.message())

    def test_nightly_failed(self):
        self.nightly(result="fail", stage="lint")
        self.nightly(result="skip", why="lock held", hours=0.5)      # skip 이 실패를 가리면 안 된다
        msg = self.message()
        self.assertIn("야간 작업이 실패했다(단계 lint, 마지막 성공 10시간 전)", msg)

    def test_nightly_recovered(self):
        self.nightly(result="fail", stage="lint", hours=5)
        for result in ("ok", "ok-nocommit", "ok-nochange"):
            self.nightly(result=result, hours=1)
            self.assertEqual(self.message(), "", result)

    def test_nightly_stale(self):
        for hours, silent in ((35, True), (37, False)):
            os.remove(os.path.join(self.inbox, ".nightly.log"))
            self.nightly(result="ok", hours=hours)
            self.nightly(result="skip", why="lock held", hours=1)
            self.assertEqual(self.message() == "", silent, hours)

    def test_nightly_log_missing(self):
        os.remove(os.path.join(self.inbox, ".nightly.log"))
        self.assertIn("성공한 기록이 없다", self.message())

    def test_hook_errors(self):
        self.log(".recall.log", self.hook_error(25), self.hook_error(1, "eval-ab1"), self.hook_error(1, "test1234"),
                 f"[{ago(1).replace('T', ' ')}] 주입 1/3후보 | '훅오류 |' 를 인용한 줄 | sid=0a1b2c3d")
        self.assertEqual(self.message(), "", "하루가 지났거나 평가·테스트가 낸 것은 세지 않는다")
        self.log(".recall.log", self.hook_error(0.1, kind="ValueError"))
        msg = self.message()
        self.assertIn("소환 훅 오류 3건", msg)
        self.assertIn("ValueError", msg)

    def test_hook_error_found_in_big_log(self):
        self.log(".recall.log", *["[2026-01-01 00:00:00] 주입 0/1후보 | " + "가" * 300] * 5000, *[self.hook_error(1)] * 3)
        self.assertGreater(os.path.getsize(os.path.join(self.inbox, ".recall.log")), 4_000_000)
        self.assertIn("소환 훅 오류 3건", self.message())


    def test_backup_ok_or_one_miss_is_silent(self):
        self.nightly(result="ok", pushed=False, hours=200)      # sync 칸이 없던 때의 줄은 세지 않는다
        self.nightly(result="ok", sync="ok", hours=49)
        self.nightly(result="ok", sync="push-failed", hours=25)
        self.nightly(result="ok-nochange", sync="pull-failed")
        self.assertEqual(self.message(), "")

    def test_backup_broken(self):
        for first, last in (("ok", "push-failed"), ("ok", "off"), ("pull-failed", "pull-failed")):
            with self.subTest(first=first, last=last):
                for p in (os.path.join(self.inbox, ".nightly.log"), self.state):
                    if os.path.exists(p):
                        os.remove(p)
                self.nightly(result="ok", sync=first, hours=73)
                self.nightly(result="ok", sync=last)
                self.assertIn(f"GitHub 백업이 3일째 안 됐다(마지막 상태 {last})", self.message())

    def test_sensitive(self):
        self.nightly(result="ok", sensitive="")
        self.log(".canonicalize.log", json.dumps({"result": "ok", "sensitive": [], "ts": ago(1)}),
                 json.dumps({"result": "ok", "sensitive": ["옛 주제"], "ts": ago(25)}))
        self.assertEqual(self.message(), "")
        self.nightly(result="ok", sensitive="비밀주제")
        self.log(".canonicalize.log", json.dumps({"result": "ok", "sensitive": ["비밀주제"], "ts": ago(1)}))
        msg = self.message()
        self.assertIn(".nightly.log 1건, .canonicalize.log 1건", msg)
        self.assertNotIn("비밀주제", msg)


    def test_broken_lines_are_skipped(self):
        for name in (".nightly.log", ".canonicalize.log"):
            self.log(name, "{깨진 줄", "[1, 2]", "", '{"result": "fail"')
        with open(os.path.join(self.inbox, ".recall.log"), "ab") as f:
            f.write("[언젠가] 훅오류 | main\n".encode() + b"\xff\xfe[2026\n")
        self.assertEqual(self.message(), "")

    def test_switched_off_is_silent(self):
        """켜지 않은 것은 고장이 아니다."""
        os.remove(os.path.join(self.inbox, ".nightly.log"))
        self.config(nightly=False, backup=False)
        self.assertEqual(self.message(), "")
        self.assertIn("야간 정리: 꺼져 있음", self.raw("--print"))

    def test_just_switched_on_waits_for_the_first_night(self):
        os.remove(os.path.join(self.inbox, ".nightly.log"))
        plist = os.path.join(self.root, "Library/LaunchAgents/com.llm-wiki-kit.nightly.plist")
        os.makedirs(os.path.dirname(plist))
        open(plist, "w").close()
        self.assertEqual(self.message(), "")
        os.utime(plist, (time.time() - 37 * HOUR,) * 2)
        self.assertIn("성공한 기록이 없다", self.message())


class TestNightRead(HealthCase):
    """밤 읽기는 저장한 수가 아니라 돌았는지를 본다."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(self.home, ".claude", "projects", "p"))

    def ask(self, name="1"):
        return self.message(HOME=self.home, WIKI_HEALTH_STATE=self.state + name)

    def read(self, hours, result="ok", step="read", **k):
        self.log(".night.log", json.dumps({"step": step, "started": ago(hours, True), "finished": ago(hours, True), "result": result, **k}, ensure_ascii=False))

    def session(self, hours, tools=12, entry="cli", cwd="/Users/x/Project/alpha", sid="s1"):
        """그 시각에 도구를 쓴 대화 기록."""
        t = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with open(os.path.join(self.home, ".claude", "projects", "p", sid + ".jsonl"), "w", encoding="utf-8") as f:
            for i in range(tools):
                f.write(json.dumps({"type": "assistant", "timestamp": t, "cwd": cwd, "entrypoint": entry,
                                    "message": {"content": [{"type": "tool_use", "id": f"{sid}{i}", "name": "Bash", "input": {}}]}}, separators=(",", ":")) + "\n")

    def test_before_the_first_night_is_silent(self):
        self.session(3)
        self.assertEqual(self.ask(), "", "켜기 전의 야간 기록에는 night 칸이 없다")

    def test_no_candidates_is_normal(self):
        self.session(3)
        self.nightly(result="ok", hours=20, night="ok")
        self.read(20, read=3, drafts=0)
        self.read(20, step="promote", promoted=0, failed=0)
        self.assertEqual(self.ask(), "")

    def test_sessions_but_no_reading(self):
        self.session(3)
        self.nightly(result="ok", hours=20, night="fail", night_err="night-read.py: SyntaxError: 고장")
        self.assertIn("밤에 대화를 읽지 못했다(성공한 적 없음, night-read.py: SyntaxError: 고장)", self.ask())
        self.read(60, read=3)
        self.read(20, result="fail", err="call")
        self.assertIn("(마지막 성공 60시간 전, call)", self.ask("2"))

    def test_yesterday_ok_but_last_night_failed(self):
        self.session(3)
        self.nightly(result="ok", hours=2, night="fail")
        self.read(26, read=3)
        self.read(2, result="fail", err="끊김")
        self.assertIn("끊김", self.ask())

    def test_no_work_is_silent(self):
        self.nightly(result="ok", hours=20, night="fail")
        for k in ({"tools": 9}, {"entry": "sdk-cli"}, {"hours": 90}, {"cwd": "/Users/x/Project/private/me"}, {"cwd": "/private/tmp/x"}):
            self.session(**{"hours": 3, **k})
            self.assertEqual(self.ask(), "", k)

    def test_switched_off_or_nightly_itself_stopped_is_silent(self):
        self.session(3)
        self.nightly(result="ok", hours=2, night="off")
        self.assertEqual(self.ask(), "")
        os.remove(os.path.join(self.inbox, ".nightly.log"))
        self.nightly(result="ok", hours=60, night="ok")
        self.read(60, read=3)
        msg = self.ask("2")
        self.assertIn("야간 작업이 돌지 않는다", msg)
        self.assertNotIn("대화를 읽지 못했다", msg, "같은 고장을 두 번 알린다")

    def test_dry_run_does_not_hide_a_failure(self):
        self.session(3)
        self.nightly(result="ok", hours=20, night="fail")
        self.nightly(result="ok-nocommit", hours=1, night="skip")
        self.assertIn("대화를 읽지 못했다", self.ask())

    def test_promotion_failure(self):
        self.nightly(result="ok", hours=2, night="fail")
        self.read(2, read=3)
        self.read(2, step="promote", result="fail", failed=4, promoted=0)
        self.assertIn("후보를 올리지 못했다(실패 4건", self.ask())

    def test_message_hook_turned_off_is_silent(self):
        # 메시지마다 띄우기를 끄면 소환 기록에 주입·순위 줄이 끊기고 새 종류의 줄만 남는다
        t = f"[{ago(1).replace('T', ' ')}] "
        for lines in ([t + "찾기알림 | 이유=도구5 | sid=0a1b2c3d", t + "문구침묵(되풀이) | wiki/entities/a.md | sid=0a1b2c3d", t + "큰파일막음 | 글자=48210 파일=4 | sid=0a1b2c3d"], []):
            with open(os.path.join(self.inbox, ".recall.log"), "w", encoding="utf-8") as f:
                f.write("".join(l + "\n" for l in lines))
            self.assertEqual(self.ask(), "")
        os.remove(os.path.join(self.inbox, ".recall.log"))
        self.assertEqual(self.ask(), "")


class TestOncePerDay(HealthCase):
    def test_same_kind_once_new_kind_again(self):
        self.note("stuck", "pending", 3)
        self.assertIn("정본화 안 된", self.message())
        self.assertEqual(self.message(), "")
        self.nightly(result="fail", stage="headless")
        msg = self.message()
        self.assertIn("야간 작업이 실패", msg)
        self.assertNotIn("정본화 안 된", msg)
        self.assertEqual(self.message(), "")

    def test_next_day_again(self):
        self.note("stuck", "pending", 3)
        self.message()
        with open(self.state, encoding="utf-8") as f:
            st = json.load(f)
        st["date"] = "2026-01-01"
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(st, f)
        self.assertIn("정본화 안 된", self.message())
        self.assertEqual(self.message(), "")

    def test_broken_state_file_is_rewritten(self):
        self.note("stuck", "pending", 3)
        today = datetime.date.today().isoformat()
        for text in ("{", "[]", '{"date": "%s"}' % today, '{"date": "%s", "shown": [1]}' % today):
            with open(self.state, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertIn("정본화 안 된", self.message(), text)
            self.assertEqual(self.message(), "", text)

    def test_simultaneous_sessions(self):
        self.note("stuck", "pending", 3)
        self.nightly(result="fail", stage="lint")
        with concurrent.futures.ThreadPoolExecutor(12) as ex:
            got = [m for m in ex.map(lambda _: self.message(), range(24)) if m]
        self.assertEqual(len(got), 1, got)
        with open(self.state, encoding="utf-8") as f:
            self.assertEqual(sorted(json.load(f)["shown"]["cli"]), ["nightly", "pending"])
        self.assertEqual([n for n in os.listdir(self.inbox) if ".tmp" in n], [])

    def test_surfaces_do_not_eat_each_other(self):
        self.note("stuck", "pending", 3)
        self.assertEqual(self.message(CLAUDE_CODE_ENTRYPOINT="sdk-cli"), "", "claude -p 에는 볼 사람이 없다")
        for surface in ("claude-desktop", "cli"):
            self.assertIn("정본화 안 된", self.message(CLAUDE_CODE_ENTRYPOINT=surface), surface)
            self.assertEqual(self.message(CLAUDE_CODE_ENTRYPOINT=surface), "", surface)


class TestSelf(HealthCase):
    def test_headless_child_is_silent(self):
        self.note("stuck", "pending", 3)
        self.assertEqual(self.raw(WIKI_AUTOCAPTURE="1"), "")
        self.assertFalse(os.path.exists(self.state))

    def test_one_broken_check_is_reported_and_others_run(self):
        # 로그 자리에 폴더가 있으면 읽다가 죽는다. 야간 로그를 읽는 점검 넷이 죽고 나머지는 돌아야 한다
        p = os.path.join(self.inbox, ".nightly.log")
        os.remove(p)
        os.mkdir(p)
        self.note("stuck", "pending", 3)
        msg = self.message()
        self.assertIn("점검기가 고장났다(nightly: IsADirectoryError", msg)
        self.assertIn("정본화 안 된", msg)
        self.assertEqual(self.message(), "")

    def test_crash_outside_checks_is_reported_once(self):
        # 점검 묶음 자체가 죽는 고장. 사본에 고장을 심는다
        with open(SCRIPT, encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("def run_checks():"), 1)
        os.makedirs(os.path.join(self.root, "scripts"))
        for name in ("kit_paths.py", "oscompat.py"):
            shutil.copy(os.path.join(ROOT, "scripts", name), os.path.join(self.root, "scripts"))
        broken = os.path.join(self.root, "scripts", "broken.py")
        with open(broken, "w", encoding="utf-8") as f:
            f.write(src.replace("def run_checks():", "def run_checks():\n    raise RuntimeError('노트 원문')\n\n\ndef unused():"))
        msg = json.loads(self.raw(script=broken))["systemMessage"]
        self.assertIn("점검기가 고장났다(main: RuntimeError", msg)
        self.assertNotIn("노트 원문", msg)
        self.assertEqual(self.raw(script=broken), "")

    def test_unwritable_state_still_notifies(self):
        self.note("stuck", "pending", 3)
        os.mkdir(self.state)
        for _ in range(2):
            msg = self.message()
            self.assertIn("정본화 안 된", msg)
            self.assertIn("점검기가 고장났다(상태 파일", msg)

    def test_missing_inbox_is_left_to_the_other_hook(self):
        shutil.rmtree(self.inbox)       # 없어진 위키 폴더는 session_start.py 가 알린다
        self.assertEqual(self.message(WIKI_HEALTH_STATE=os.path.join(self.root, "s.json")), "")

    def test_print_ignores_state(self):
        self.note("stuck", "pending", 3)
        self.message()
        with open(self.state, encoding="utf-8") as f:
            before = f.read()
        out = self.raw("--print").splitlines()
        self.assertEqual([l[:4] for l in out], ["[문제]"] + ["[정상]"] * 5)
        with open(self.state, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)


if __name__ == "__main__":
    unittest.main()
