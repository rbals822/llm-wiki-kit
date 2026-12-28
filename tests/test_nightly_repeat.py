"""
Role: 야간이 되풀이된 오류 집계를 주간 점검 날에만, 시간 제한 안에서, 실패해도 멈추지 않고 리포트에 붙이는지 보는 테스트
Key Features: 성공·평일·리포트 없음·실패·빈 출력·시간 초과(손자 프로세스까지)·스크립트 없음
Dependencies: python3(stdlib unittest), test_pipeline.Env, test_nightly_limits(night·report)
Notes: 집계 스크립트는 가짜다. 집계 내용은 test_repeat_errors.py 가 본다
"""
import concurrent.futures
import datetime
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_nightly_limits import SUNDAY, WEDNESDAY, night, report  # noqa: E402
from test_pipeline import WORKERS, Env  # noqa: E402

REPORT = f"wiki/_generated/nightly-{datetime.date.today().isoformat()}.md"
HEAD = "## 되풀이된 도구 오류"
base, results = None, {}


def scenario(code, day=SUNDAY, written=True, **env):
    def run(e):
        if code is not None:
            e.write("scripts/repeat-errors.py", code)
            e.git("add", "-A")
            e.git("commit", "-q", "-m", "집계")
        if day == WEDNESDAY:
            e.note("left")
        e.plan(*([report(e)] if written else []))
        r = night(e, day, **env)
        r["report"] = e.read(REPORT) if e.exists(REPORT) else None
        r["home"], r["files"] = e.home, e.committed()
        return r
    return run


HANG = "import subprocess, time\nprint('반쪽', flush=True)\nsubprocess.Popen(['/bin/sh', '-c', '/bin/sleep 5; touch \"$HOME/survived\"'])\ntime.sleep(60)\n"
SCENARIOS = {
    "ok": scenario("print('| 표 |')\n"),
    "weekday": scenario("print('| 표 |')\n", day=WEDNESDAY),
    "no_report": scenario("print('| 표 |')\n", written=False),
    "fails": scenario("print('반쪽')\nraise ValueError('집계 고장')\n"),
    "empty": scenario("pass\n"),
    "hangs": scenario(HANG, WIKI_NIGHTLY_REPEAT_TIMEOUT="2"),
    "missing": scenario(None),
}


def setUpModule():
    global base
    base = os.path.realpath(tempfile.mkdtemp(prefix="wiki-repeat-"))

    def run(item):
        try:
            return item[1](Env(base, item[0]))
        except Exception as e:      # 한 시나리오가 깨져도 나머지는 본다
            return e
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results.update(zip(SCENARIOS, pool.map(run, SCENARIOS.items())))


def tearDownModule():
    shutil.rmtree(base, ignore_errors=True)


class RepeatTest(unittest.TestCase):
    def check(self, name, state):
        r = results[name]
        if isinstance(r, Exception):
            raise r
        self.assertEqual((r["rc"], r["log"]["result"], r["committed"], r["log"]["repeat_errors"]), (0, "ok", True, state), r["log"])
        return r

    def test_weekly_night_appends_and_commits(self):
        r = self.check("ok", "ok")
        self.assertEqual(r["report"], f"# 리포트\n\n{HEAD}\n\n| 표 |\n")
        self.assertIn(REPORT, r["files"])

    def test_other_nights_do_not_run_it(self):
        self.assertEqual(self.check("weekday", "")["report"], "# 리포트\n")
        self.assertEqual(self.check("missing", "")["report"], "# 리포트\n")

    def test_no_report_file_is_not_invented(self):
        self.assertIsNone(self.check("no_report", "no-report")["report"])

    def test_failure_leaves_the_report_as_it_was(self):
        for name in ("fails", "empty", "hangs"):
            with self.subTest(name):
                self.assertEqual(self.check(name, "fail")["report"], "# 리포트\n")
        self.assertEqual(results["fails"]["log"]["repeat_errors_err"], "ValueError: 집계 고장")

    def test_timeout_kills_grandchildren(self):
        r = self.check("hangs", "fail")
        time.sleep(4)
        self.assertFalse(os.path.exists(os.path.join(r["home"], "survived")), "시간을 넘긴 집계의 자식이 살아 있다")


if __name__ == "__main__":
    unittest.main()
