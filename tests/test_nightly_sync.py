"""
Role: 야간이 켠 실행에서만 원격과 주고받고, 켜면 빠짐없이 올리는지 확인하는 테스트
Key Features: git 을 가로채 pull·push 호출만 기록(실행하지 않음), 기본값·켠 경우·엉뚱한 값·커밋 없는 날·실패·dry-run
Dependencies: python3(stdlib unittest), test_pipeline.Env
Notes: 백업은 설정이 켠다. 기본이 끔이라야 저장소 사본의 예행이 진짜 백업에 올라가지 않는다. 로그의 pushed 만 보면 원격이 없는 임시 저장소에서는
       고치기 전에도 false 라 구분되지 않는다. 그래서 명령이 불렸는지를 본다.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pipeline import CLAIM, Env  # noqa: E402

REAL_GIT = shutil.which("git")
SHIM = f'''#!/bin/sh
case "$1" in pull|push) echo "$1" >> "$HOME/remote-calls"; [ "$1" != "$FAIL_GIT" ]; exit ;; esac
exec {REAL_GIT} "$@"
'''


class NightlySyncTest(unittest.TestCase):
    """원격 동기화는 WIKI_NIGHTLY_SYNC=1 일 때만."""
    def run_night(self, value, *args, fail="", quiet=False):
        with tempfile.TemporaryDirectory() as base:
            e = Env(base, "sync")
            e.tool("git", SHIM)
            if value is not None:
                e.env["WIKI_NIGHTLY_SYNC"] = value
            e.env["FAIL_GIT"] = fail
            e.plan(["wiki/entities/tool.md", "a", CLAIM.format("tool", "base")])
            p = os.path.join(e.home, "remote-calls")
            if quiet:       # 앞 실행이 다 커밋해 두어, LLM 을 부르지 않는 다음 날에는 커밋할 것이 없다
                e.nightly()
                os.path.exists(p) and os.remove(p)
                e.env.update(WIKI_NIGHTLY_FORCE="0", WIKI_NIGHTLY_WEEKDAY="2")
            rc, log = e.nightly(*args), e.last(".nightly.log")
            calls = open(p).read().split() if os.path.exists(p) else []
            return rc, log["result"], log.get("commit", "none") != "none", log.get("pushed", False), log.get("sync"), calls

    def test_default_and_other_values_never_touch_the_remote(self):
        for value in (None, "", "0", "true"):
            with self.subTest(value=value):
                self.assertEqual(self.run_night(value), (0, "ok", True, False, "off", []))

    def test_opt_in_pulls_then_pushes(self):
        self.assertEqual(self.run_night("1"), (0, "ok", True, True, "ok", ["pull", "push"]))

    def test_night_without_a_commit_still_pushes(self):
        self.assertEqual(self.run_night("1", quiet=True), (0, "ok-nochange", False, True, "ok", ["pull", "push"]))

    def test_failures_keep_the_local_work(self):
        self.assertEqual(self.run_night("1", fail="pull"), (0, "ok", True, False, "pull-failed", ["pull"]))
        self.assertEqual(self.run_night("1", fail="push"), (0, "ok", True, False, "push-failed", ["pull", "push"]))

    def test_dry_run_never_touches_the_remote(self):
        self.assertEqual(self.run_night("1", "--dry-run"), (0, "ok-nocommit", False, False, None, []))


if __name__ == "__main__":
    unittest.main()
