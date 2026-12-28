"""
Role: 야간이 헤드리스 앞뒤의 위키를 견줘, 인용이나 주장이 흔적 없이 사라졌을 때만 되돌리는지 보는 테스트
Key Features: 인용 사라짐·인용 없는 주장 사라짐은 롤백과 색인 재빌드, History 로 옮긴 것은 통과, 비교 실패는 기록만
Dependencies: python3(stdlib unittest), test_pipeline.Env, test_nightly_limits(night)
Notes: 무엇을 사라진 것으로 보는지의 자세한 규칙은 test_canon_rules.py 가 본다. 여기는 야간에 연결된 것만 본다
"""
import concurrent.futures
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_nightly_limits import SUNDAY, WEDNESDAY, night, report  # noqa: E402
from test_pipeline import CLAIM, WORKERS, Env  # noqa: E402

PAGE_PATH = "wiki/entities/tool.md"
ONLY = CLAIM.format("only", "only")
BARE = "\n- **인용 없이 오래전부터 적혀 있던 완결된 주장 한 문장이다** — 근거를 적지 않았다\n"
HISTORY = "\n## History\n\n- 2026-01-02: 옛 주장 → 새 주장 ([[2026-01-01-only]])\n"
base, results = None, {}


def scenario(change, day=SUNDAY, guard=None):
    """change: 원래 페이지 글 → 헤드리스가 쓸 글. guard: 검사 스크립트를 바꿔치기할 글."""
    def run(e):
        e.note("only", status="ingested")
        e.write(PAGE_PATH, ONLY + BARE, "a")
        if guard is not None:
            e.write("scripts/claim-guard.py", guard)
        e.sh("python3", "scripts/build-triggers.py")
        e.git("add", "-A")
        e.git("commit", "-q", "-m", "준비")
        old = e.read(PAGE_PATH)
        e.plan([PAGE_PATH, "w", change(old)], report(e))
        r = night(e, day)
        r.update(old=old, page=e.read(PAGE_PATH), paired=e.paired())
        return r
    return run


NEW = CLAIM.format("tool", "base")
SCENARIOS = {
    "cite_lost": scenario(lambda t: t.replace(ONLY, "") + NEW),
    "bare_lost": scenario(lambda t: t.replace(BARE, "") + NEW),
    "history": scenario(lambda t: t.replace(ONLY, "").replace(BARE, "") + NEW + HISTORY),
    "added": scenario(lambda t: t + NEW),
    "quiet": scenario(lambda t: t.replace(ONLY, ""), day=WEDNESDAY),
    "broken": scenario(lambda t: t.replace(ONLY, "") + NEW, guard="raise ValueError('검사 고장')\n"),
    "dies_late": scenario(lambda t: t.replace(ONLY, "") + NEW,
                          guard="import sys\nif sys.argv[1] == 'save': open(sys.argv[2], 'w').write('{}')\nelse: raise ValueError('검사 고장')\n"),
}


def setUpModule():
    global base
    base = os.path.realpath(tempfile.mkdtemp(prefix="wiki-guard-"))

    def run(item):
        try:
            return item[1](Env(base, item[0]))
        except Exception as e:      # 한 시나리오가 깨져도 나머지는 본다
            return e
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results.update(zip(SCENARIOS, pool.map(run, SCENARIOS.items())))


def tearDownModule():
    shutil.rmtree(base, ignore_errors=True)


class GuardTest(unittest.TestCase):
    def get(self, name):
        if isinstance(results[name], Exception):
            raise results[name]
        return results[name]

    def test_lost_knowledge_rolls_the_night_back(self):
        for name, stage, lost in (("cite_lost", "citations-lost", "2026-01-01-only"), ("bare_lost", "claims-lost", "tool.md")):
            with self.subTest(name):
                r = self.get(name)
                log = r["log"]
                self.assertEqual((r["rc"], log["result"], log["stage"], log["rolled_back"], log["rebuilt"]), (1, "fail", stage, True, True), log)
                self.assertIn(lost, log["guard"])
                self.assertEqual((r["page"], r["committed"], r["paired"]), (r["old"], False, True))

    def test_moved_to_history_or_added_is_kept(self):
        for name in ("history", "added"):
            with self.subTest(name):
                r = self.get(name)
                self.assertEqual((r["rc"], r["log"]["result"], r["committed"]), (0, "ok", True), r["log"])
                self.assertIn('"claims_new": 1', r["log"]["guard"])

    def test_nights_without_the_model_do_not_compare(self):
        r = self.get("quiet")
        self.assertEqual((r["rc"], r["calls"], r["log"]["guard"], r["page"]), (0, 0, "", r["old"]), r["log"])

    def test_broken_guard_is_logged_and_does_not_roll_back(self):
        for name in ("broken", "dies_late"):
            with self.subTest(name):
                r = self.get(name)
                self.assertEqual((r["rc"], r["log"]["result"], r["log"]["guard"], r["committed"]), (0, "ok", "fail", True), r["log"])
                self.assertIn("검사 고장", r["log"]["guard_err"])


if __name__ == "__main__":
    unittest.main()
