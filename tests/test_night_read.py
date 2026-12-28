"""
Role: 밤 읽기(scripts/night-read.py)와 후보 올리기(scripts/draft-promote.py)를 규칙 단위와 야간 전체 실행으로 보는 테스트
Key Features: 세션 고르기·빼기, 이어받은 기록의 겹침, 대화를 글로 옮기기, 근거 대조와 개인정보 거르기, 도구 없는 호출, 후보가 든 커밋,
  올린 후보와 headless_reason, 실패해도 이어지는 커밋·백업, 끊겨도 남는 기록, 끄는 값
Dependencies: python3(stdlib unittest), test_pipeline.Env(가짜 claude·임시 HOME·원격 없는 임시 저장소)
Notes:
  - 대화 기록은 전부 여기서 지어낸다. 진짜 ~/.claude 에는 닿지 않는다(임시 HOME).
  - 가짜 claude 는 도구 목록이 빈 호출을 밤 읽기로 보고 answers.json 의 답을 낸다. 나머지는 정본화다.
"""
import concurrent.futures
import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_nightly_limits import SUNDAY, WEDNESDAY, YESTERDAY, night  # noqa: E402
from test_nightly_sync import SHIM  # noqa: E402
from test_pipeline import CLAIM, SCRIPTS, WORKERS, Env  # noqa: E402

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location("night_read_under_test", os.path.join(SCRIPTS, "night-read.py"))
nr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nr)

PRIVATE = "/Users/x/Project/private"
NOW = datetime.datetime.now(datetime.timezone.utc)
PROOF = "zz-tool: refused to open the gate while the lamp is lit"
FAKE = r'''#!/usr/bin/env python3
import json, os, re, sys, time
args, prompt, home = sys.argv[1:], sys.stdin.read(), os.environ["HOME"]
reading = args[args.index("--tools") + 1] == ""
with open(home + ("/reads" if reading else "/canon"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "files": os.listdir("."), "env": {k: v for k, v in os.environ.items()
            if k.startswith(("ANTHROPIC", "WIKI", "DISABLE"))}}) + "\n")
with open(home + "/answers.json", encoding="utf-8") as f: plan = json.load(f)
if reading:
    time.sleep(plan.get("wait", 0))
    if plan.get("exit"): sys.exit(plan["exit"])
    notes = [n for mark, ns in plan["notes"].items() if mark in prompt for n in ns]
    print(json.dumps({"result": ("교훈이 없습니다" if plan.get("bad", "없는 표시") in prompt else "") or "답:\n" + json.dumps({"notes": notes}, ensure_ascii=False), "total_cost_usd": plan.get("usd", 0.1),
                      "usage": {"input_tokens": 10, "output_tokens": 5}}))
else:
    if plan.get("canon_exit"): sys.exit(plan["canon_exit"])
    stems = re.findall(r"^## 노트: `raw/inbox/(.+?)\.md`", prompt, re.M)
    with open("wiki/entities/tool.md", "a", encoding="utf-8") as f:
        for s in stems: f.write(f"\n- **{s} 에서 온 완결된 주장 한 문장을 여기에 적는다** — 근거 ([[{s}]])\n")
    print(json.dumps({"result": "추가: 하나", "total_cost_usd": 0.2, "num_turns": 1, "duration_ms": 1}))
'''


def stamp(hours):
    return (NOW - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def talk(sid, cwd="/Users/x/Project/alpha", tools=12, entry="cli", first="일을 해 줘", hours=2, extra=(), ids="", output="ok"):
    """대화 기록의 줄들. extra 는 (이름, 입력, 결과, 오류인가) 도구 호출이다."""
    out, n = [], [0]

    def rec(kind, content, **k):
        n[0] += 1
        out.append(json.dumps({"type": kind, "uuid": f"{sid}-{n[0]}", "timestamp": stamp(hours - n[0] / 3600), "cwd": cwd, "entrypoint": entry, "version": "9.9.9",
                               "sessionId": sid, "message": {"role": kind, "content": content, **({"model": "claude-opus-5-6"} if kind == "assistant" else {})}, **k},
                              ensure_ascii=False, separators=(",", ":")))
    rec("user", first)
    calls = [("Bash", {"command": f"step {ids or sid} {i}"}, f"{output} {ids or sid} {i}", False) for i in range(tools)] + list(extra)
    for i, (name, given, result, bad) in enumerate(calls):
        tid = f"toolu_{ids or sid}_{i}"
        rec("assistant", [{"type": "text", "text": f"{ids or sid} 의 {i} 번째"}, {"type": "tool_use", "id": tid, "name": name, "input": given}])
        rec("user", [{"type": "tool_result", "tool_use_id": tid, "content": result, "is_error": bad}])
    rec("assistant", [{"type": "text", "text": f"{sid} 끝"}])
    return out


def save(home, sid, lines, folder="-Users-x-Project-alpha"):
    d = os.path.join(home, ".claude/projects", folder)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, sid + ".jsonl"), "w", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))
    return os.path.join(d, sid + ".jsonl")


def lesson(slug="lamp-blocks-gate", title="등이 켜져 있으면 문을 열기 전에 등부터 끈다", **k):
    return {"title": title, "slug": slug, "type": "pitfall", "when": "문을 여는 명령을 쓸 때", "symptoms": ["refused to open the gate"], "entities": ["tool"],
            "domain": "service-dev", "body": "등을 먼저 끄고 문을 연다. 켠 채로는 세 번 모두 거절됐고 끄자마자 열렸다(2.4 판).", "evidence": [PROOF], **k}


class Files(unittest.TestCase):
    """대화 기록 폴더 하나를 쓰는 규칙 시험."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="wiki-night-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.projects = os.path.join(self.home, ".claude/projects")
        patch = mock.patch.object(nr, "EXCLUDE", [PRIVATE])
        patch.start()
        self.addCleanup(patch.stop)

    def scan(self, sid, *a, folder="-Users-x-Project-alpha", **k):
        return nr.scan(save(self.home, sid, talk(sid, *a, **k), folder))

    @staticmethod
    def state(**k):
        return {"sessions": {}, "ids": {}, "opened": {}, "floor": "", "since": "", **k}

    def pick(self, found, state=None, limit=15, since=24, until="9999"):
        mark = stamp(since)[:19]
        return nr.choose(found, state or self.state(), mark, mark, until, limit)

    def items(self, lines, **k):
        path = save(self.home, "s", lines)
        return nr.turns(path, 0, os.path.getsize(path), **k)


class ChooseTest(Files):
    def test_most_tools_first_up_to_the_limit(self):
        found = [self.scan("few", tools=9), self.scan("mid", tools=20), self.scan("top", tools=40), self.scan("low", tools=10)]
        picked, left = self.pick(found, limit=2)
        self.assertEqual(([(s["sid"], s["used"]) for s in picked], left), ([("top", 40), ("mid", 20)], 1))

    def test_kinds(self):
        for want, sid, k in (("사람", "a", {}), ("사람", "b", {"entry": "claude-desktop"}), ("-auto", "d", {"entry": "sdk-cli"}), ("-folder", "e", {"cwd": "/private/tmp/x"}),
                             ("-excluded", "h", {"cwd": PRIVATE + "/me"}), ("사람", "i", {"cwd": PRIVATE + "-old"})):
            with self.subTest(sid):
                self.assertEqual(nr.session_kind(self.scan(sid, **k)), want)

    def test_moving_into_the_private_place_excludes_the_session(self):
        lines = talk("m") + talk("m", cwd="/Users/x/Project/private", ids="n")
        self.assertEqual(nr.session_kind(nr.scan(save(self.home, "m", lines))), "-excluded")


    def test_worktree_of_a_private_place_is_excluded(self):
        repo, tree = os.path.join(self.home, "Project/private"), os.path.join(self.home, "elsewhere/quiet")
        git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], check=True, capture_output=True)
        os.makedirs(repo)
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "x")
        git("worktree", "add", "-q", tree)
        with mock.patch.object(nr, "EXCLUDE", [repo]):
            self.assertEqual(nr.session_kind(self.scan("w", cwd=tree)), "-excluded")

    def test_read_part_is_not_read_again(self):
        r = self.scan("s", tools=30)
        st = self.state(sessions={"s": {"offset": r["tools"][17][1], "day": "2026-01-01"}})
        self.assertEqual([s["used"] for s in self.pick([r], st)[0]], [12])
        st["sessions"]["s"]["offset"] = r["tools"][22][1]
        self.assertEqual(self.pick([r], st)[0], [], "남은 부분이 10번에 못 미치면 쌓일 때까지 둔다")

    def test_copied_history_belongs_to_one_session(self):
        a = talk("one", tools=30)
        found = [nr.scan(save(self.home, "one", a)), nr.scan(save(self.home, "two", a[:-1] + talk("two", tools=11)))]
        self.assertEqual([(s["sid"], s["used"]) for s in self.pick(found)[0]], [("two", 41)], "겹친 앞부분을 두 번 골랐다")
        # 앞 세션을 어제 읽었으면 이어받은 세션은 새 부분만 읽는다
        st = self.state(ids={nr.short(t[0]): "2026-01-01" for t in found[0]["tools"]})
        self.assertEqual([(s["sid"], s["used"]) for s in self.pick(found, st)[0]], [("two", 11)])

    def test_old_part_and_old_sessions_are_left(self):
        r = nr.scan(save(self.home, "s", talk("s", tools=50, hours=100) + talk("s", tools=12, ids="new")))
        self.assertEqual([s["used"] for s in self.pick([r])[0]], [12])
        self.assertEqual(self.pick([self.scan("old", tools=50, hours=100)])[0], [])

    def test_unfinished_session_comes_back(self):
        r = self.scan("s", tools=30, hours=40)
        st = self.state(sessions={"s": {"offset": r["tools"][9][1], "day": "2026-01-01", "again": True}})
        self.assertEqual([s["used"] for s in nr.choose([r], st, stamp(99)[:19], stamp(24)[:19], "9999", 15)[0]], [20])

    def test_until_cuts_the_end(self):
        r = nr.scan(save(self.home, "s", talk("s", tools=15, hours=20) + talk("s", tools=30, ids="later")))
        self.assertEqual([s["used"] for s in self.pick([r], until=stamp(10)[:19])[0]], [15])


class RenderTest(Files):
    def texts(self, items):
        return "\n".join(t for _, _, t, _ in items)

    def test_everything_but_the_hidden_parts(self):
        lines = talk("s", tools=1, first="사람 말 <system-reminder>훅이 넣은 글</system-reminder>", extra=[
            ("Bash", {"command": "make gate"}, PROOF, True),
            ("Bash", {"command": "cat raw/inbox/2026-01-01-old.md"}, "위키에 이미 있는 글", False),
            ("Bash", {"command": 'wiki find "문"'}, "찾은 줄", False),
            ("Read", {"file_path": "/Users/x/Project/private/me/profile.md"}, "인사 기록", False)])
        lines.insert(3, json.dumps({"type": "user", "isCompactSummary": True, "message": {"content": "압축 요약"}}, separators=(",", ":")))
        lines.append(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text":
                     "답\n```wiki-candidate\ntitle: 저장한 교훈\nslug: a\n---\n저장한 본문\n```"}]}}, separators=(",", ":")))
        got = self.texts(self.items(lines))
        for there in ("사람 말", "make gate", PROOF, "(이미 저장함: 저장한 교훈)", "wiki find"):
            self.assertIn(there, got)
        for gone in ("훅이 넣은 글", "위키에 이미 있는 글", "찾은 줄", "Project/private", "인사 기록", "압축 요약", "저장한 본문"):
            self.assertNotIn(gone, got)

    def test_secrets_are_masked_before_sending(self):
        key = "sk-ant-" + "a1B2" * 6
        got = self.texts(self.items(talk("s", tools=1, first=f"키는 {key} 이고 메일은 who@corp.co.kr 이다")))
        self.assertNotIn(key, got)
        self.assertNotIn("who@corp", got)

    def test_repeated_long_text_is_sent_once(self):
        long = "같은 안내문 " * 100
        items = self.items(talk("a", tools=0, first=long) + talk("a", tools=0, first=long))
        self.assertEqual(sum(long.strip() in t for _, _, t, _ in items), 1)

    def test_long_talk_is_split_without_losing_any_turn(self):
        items = self.items(talk("s", tools=1500, output="가" * 900))
        parts = nr.split(items)
        self.assertGreater(len(parts), 1)
        self.assertEqual([t for _, _, ts in parts for t in ts], [t for _, _, t, _ in items])
        self.assertTrue(all(len(p[1]) <= nr.CHUNK * 1.02 for p in parts))
        self.assertEqual([p[0] for p in parts], sorted(p[0] for p in parts))
        self.assertEqual(parts[-1][0], items[-1][0])

    def test_clip_keeps_both_ends(self):
        got = nr.clip("앞" + "x" * 9000 + "끝 오류", 400)
        self.assertTrue(got.startswith("앞") and got.endswith("끝 오류") and len(got) < 440, got[:50])


class CleanTest(unittest.TestCase):
    SOURCES = ["앞줄\n" + PROOF + "\n뒷줄", "다른 출력"]

    def why(self, **k):
        return nr.clean(lesson(**k), self.SOURCES)[1]

    def test_evidence_must_be_in_the_talk(self):
        self.assertEqual(self.why(), "")
        for bad in ([], None, "", ["지어낸 근거 한 줄입니다"], [PROOF.replace("lit", "on")], [PROOF[:20] + "…" + PROOF[-10:]], ["뒷줄"], ["앞줄\n" + PROOF], [7]):
            self.assertEqual(self.why(evidence=bad), "no-evidence", bad)
        self.assertEqual(nr.clean(lesson(evidence=["지어낸 근거 한 줄입니다", PROOF]), self.SOURCES)[0]["evidence"], [PROOF], "맞는 줄만 남긴다")

    def test_private_things_are_dropped(self):
        for want, text in (("secret", "키는 ghp_" + "a1" * 15), ("secret", "password=hunter2hunter2"), ("secret", "-----BEGIN RSA PRIVATE KEY-----"),
                           ("contact", "문의는 010-1234-5678"), ("contact", "who@corp.co.kr 로 보낸다"), ("contact", "900101-1234567"),
                           ("personal", "연봉 협상에서"), ("personal", "처방전을 받아")):
            self.assertEqual(self.why(body="평범한 본문을 스무 자 넘게 적는다. " + text), want, text)
            self.assertEqual(self.why(title="제목에 " + text), want, text)
        for fine in ("환불 신청 화면", "달력 연결 성공률", "max_tokens=4096 으로 둔다", "token: string 형식", "커밋 0242be7 에서", "example.com 의 a@example.com",
                     "세션 c02cf40a-5b82-4b37-9ddc-d2083b92dc36", "2026-12-24-some-long-note-name-with-many-words-in-it.md"):
            self.assertEqual(self.why(body="평범한 본문을 스무 자 넘게 적는다. " + fine), "", fine)

    def test_symptoms_not_in_the_talk_are_removed(self):
        note, _ = nr.clean(lesson(symptoms=["refused to open the gate", "지어낸 오류 문구입니다"]), self.SOURCES)
        self.assertEqual(note["symptoms"], ["refused to open the gate"])

    def test_fields_are_not_trusted(self):
        note, why = nr.clean(lesson(slug="../../Evil Name.md", type="harness", scope="always", supersedes=["x"], entities=["Next.JS", "a b", 3, "x" * 3, "넷"],
                                    title="# 제목\nstatus: ingested", domain="x"), self.SOURCES)
        self.assertEqual((why, note["slug"], note["type"], note["domain"], note["title"]), ("", "evil-name-md", "pitfall", "service-dev", "제목 status: ingested"))
        self.assertEqual(note["entities"], ["nextjs", "a-b", "xxx"])
        self.assertFalse({"scope", "supersedes"} & set(note))
        for bad in ({"title": ""}, {"slug": "한글"}, {"body": None}, {"body": "짧다"}, {"title": ["x"]}):
            self.assertEqual(self.why(**bad), "shape", bad)


class SimilarTest(unittest.TestCase):
    def test_other_session(self):
        with tempfile.TemporaryDirectory() as d:
            def n(name, session, day="2026-01-01", proof=""):
                p = os.path.join(d, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write("---\nstatus: draft\n" + (f'evidence: ["{proof}"]\n' if proof else "") + "---\n\n# x\n")
                return {"session": session, "day": day, "path": p}
            self.assertTrue(nr.other_session(n("a", "s1"), n("b", "s2")))
            self.assertFalse(nr.other_session(n("a", "s1"), n("b", "s1", "2026-02-02")))
            self.assertFalse(nr.other_session(n("a", "s1", proof=PROOF), n("b", "s2", proof=PROOF)), "같은 줄이 근거면 한 번 겪은 일이다")
            self.assertTrue(nr.other_session(n("a", "s1"), n("b", "", "2025-12-01")), "세션을 안 적은 옛 노트는 날짜로 가린다")
            self.assertFalse(nr.other_session(n("a", "s1"), n("b", "unknown")))


# ---------- 임시 저장소에서 끝까지 ----------

base, results = None, {}


def prepare(e, notes, **k):
    """가짜 claude 와 답을 놓는다."""
    e.tool("claude", FAKE.replace("/usr/bin/env python3", sys.executable))
    with open(os.path.join(e.home, "answers.json"), "w", encoding="utf-8") as f:
        json.dump({"notes": notes, **k}, f, ensure_ascii=False)
    e.env.update(WIKI_NIGHT_RETRY_WAIT="0", WIKI_NIGHT_LOCK_WAIT="0.1", ANTHROPIC_API_KEY="진짜면 안 된다")


def gate(e, sid, extra=(), **k):
    save(e.home, sid, talk(sid, extra=[("Bash", {"command": "make gate"}, PROOF, True), *extra], **k))


def lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f]


def look(e, r):
    """야간 뒤의 모습."""
    names = lambda d: sorted(os.listdir(os.path.join(e.repo, d))) if e.exists(d) else []
    rows = lines(os.path.join(e.repo, "raw/inbox/.night.log"))
    p = os.path.join(e.home, "remote-calls")
    return {**r, "drafts": names("drafts"), "archived": names("archive/drafts"), "rows": rows, "read": next((x for x in rows if x["step"] == "read"), None),
            "promote": next((x for x in rows if x["step"] == "promote"), None), "reads": lines(os.path.join(e.home, "reads")),
            "canon": lines(os.path.join(e.home, "canon")), "dirty": e.dirty(), "remote": open(p).read().split() if os.path.exists(p) else [],
            "files": set(e.git("log", "--name-status", "--no-renames", "--format=", "-3").splitlines()), "note": e.read}


def quiet(e, day=WEDNESDAY, **env):
    """LLM 을 부를 까닭이 없는 날의 야간."""
    return look(e, night(e, day, history=YESTERDAY, **{"WIKI_NIGHT_READ": "1", **env}))


OLD = """---
captured: {day}
domain: both
value: medium
status: {status}
origin: {origin}
dedup_key: {key}
project: beta
entities: [tool]
kind: platform
type: pitfall
{more}session: {sid}
---

# {title}

{body}
"""


def draft(e, key, sid="old-session", days=5, folder="drafts", status="draft", origin="night", title=None, body=None, more=""):
    day = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    rel = f"{folder}/{day}-{key}.md"
    e.write(rel, OLD.format(day=day, key=key, sid=sid, status=status, origin=origin, title=title or f"{key} 에 대한 서로 다른 교훈", body=body or f"{key} 본문", more=more))
    return rel


def commit(e):
    e.sh("python3", "scripts/build-triggers.py")
    e.git("add", "-A")
    e.git("commit", "-q", "-m", "준비")


def first_night(e):
    """후보 하나가 생기고, 근거 없는 것·비밀값·이미 저장한 것은 버려진다."""
    prepare(e, {"fresh-session": [lesson(), lesson("made-up", "근거를 지어낸 교훈은 저장하지 않는다", evidence=["대화에는 한 번도 나오지 않은 줄을 근거로 적었다"]),
                                  lesson("leaky", "비밀번호가 든 교훈은 저장하지 않는다", body="password=hunter2hunter2 로 들어가면 바로 열린다."),
                                  lesson("again", "등이 켜져 있으면 문을 열기 전에 등부터 끈다")]})
    gate(e, "fresh-session", cwd="/Users/x/Project/work/alpha beta")
    gate(e, "auto-run", entry="sdk-cli")
    return quiet(e)


def next_night(e):
    """같은 대화를 다음 밤에 다시 읽지 않는다."""
    prepare(e, {"fresh-session": [lesson()]})
    gate(e, "fresh-session")
    one = quiet(e)
    return {"one": one, "two": quiet(e)}


def second_time(e):
    """어제의 후보와 같은 교훈이 다른 세션에서 또 나왔다."""
    n = lesson()
    rel = draft(e, "lamp-first", title=n["title"], body=n["body"] + " 어제는 다섯 번 거절됐다.")
    commit(e)
    prepare(e, {"fresh-session": [n]})
    gate(e, "fresh-session")
    return {**quiet(e), "old": rel}


def canon_down(e):
    """올렸는데 정본화가 실패한다."""
    r = {"rel": draft(e, "lamp-first", title=lesson()["title"], body=lesson()["body"])}
    commit(e)
    prepare(e, {"fresh-session": [lesson()]}, canon_exit=1)
    gate(e, "fresh-session")
    return {**r, **quiet(e)}


def read_down(e):
    """읽기가 모두 실패한다. 커밋과 백업은 이어져야 한다."""
    prepare(e, {}, exit=1)
    gate(e, "fresh-session")
    e.tool("git", SHIM)
    e.env["FAIL_GIT"] = ""
    e.write("wiki/entities/tool.md", CLAIM.format("tool", "base"), "a")
    return quiet(e, WIKI_NIGHTLY_SYNC="1")


def script_broken(e):
    """읽기 스크립트가 시작도 못 한다."""
    prepare(e, {})
    e.write("scripts/night-read.py", "raise RuntimeError('고장')\n")
    e.write("wiki/entities/tool.md", CLAIM.format("tool", "base"), "a")
    return quiet(e)


def read_hangs(e):
    """시간을 넘겨 끊겨도 기록이 남고 야간이 이어진다."""
    prepare(e, {"fresh-session": [lesson()]}, wait=30)
    gate(e, "fresh-session")
    e.write("wiki/entities/tool.md", CLAIM.format("tool", "base"), "a")
    return quiet(e, WIKI_NIGHT_TIMEOUT="3")


def turned_off(e):
    """껐다. 앞서 inbox 에 남은 밤 노트가 있어도 큰 실행을 부르지 않는다."""
    draft(e, "stuck", folder="raw/inbox", status="pending")
    prepare(e, {"fresh-session": [lesson()]})
    gate(e, "fresh-session")
    return quiet(e, WIKI_NIGHT_READ="0")


def day_note_pending(e):
    """낮에 저장된 노트가 남았으면 지금처럼 부른다."""
    prepare(e, {})
    e.note("left")
    return quiet(e, WIKI_NIGHT_READ="0")


def stuck_then_on(e):
    """앞 밤이 도중에 죽어 inbox 에 남은 노트를 후보로 되돌린다."""
    draft(e, "stuck", folder="raw/inbox", status="pending")
    prepare(e, {})
    return quiet(e)


def dry_run(e):
    prepare(e, {"fresh-session": [lesson()]})
    gate(e, "fresh-session")
    e.env["WIKI_NIGHT_READ"] = "1"
    rc = e.nightly("--dry-run")
    return look(e, {"rc": rc, "log": e.last(".nightly.log")})


def old_and_opened(e):
    """30일 지난 후보는 치우고, 찾아서 열어 본 후보는 올린다. 찾지 않고 연 것과 자기 세션이 연 것은 세지 않는다."""
    out = {k: draft(e, k, days=d) for k, d in (("forgotten", 31), ("young", 29), ("useful", 31), ("maintained", 3), ("own", 3))}
    commit(e)
    prepare(e, {})
    read = lambda rel: ("Bash", {"command": f"cat '{e.repo}/{rel}'"}, "본문", False)
    save(e.home, "finder", talk("finder", tools=2, extra=[("Bash", {"command": 'wiki find "말"'}, "줄", False), read(out["useful"])]))
    save(e.home, "keeper", talk("keeper", tools=2, extra=[read(out["maintained"])]))
    save(e.home, "old-session", talk("old-session", tools=2, extra=[("Bash", {"command": 'wiki find "말"'}, "줄", False), read(out["own"])]))
    return {**quiet(e), "rel": out}


def many(e):
    """올릴 것이 상한보다 많다. 남은 것은 다음 밤으로 넘긴다."""
    for i in range(13):
        draft(e, f"pair{i}", sid=f"s{i}", more=f"similar: [base{i} 0.7]\n")
        draft(e, f"base{i}", sid="else", folder="raw/inbox", status="ingested", origin="inline", days=9)
    commit(e)
    prepare(e, {})
    return quiet(e)


def weekly_extras(e):
    """되풀이 문구 목록은 밤 읽기를 꺼도 매일 만든다."""
    e.write("scripts/symptom-mute.py", "open('wiki/_generated/symptom-mute.json', 'w').write('{}')\nprint('문구 0개')\n")
    e.git("add", "-A")
    e.git("commit", "-q", "-m", "문구 목록")
    rep = f"wiki/_generated/nightly-{datetime.date.today().isoformat()}.md"
    e.plan([rep, "w", "# 리포트\n"])
    r = night(e, SUNDAY)
    return {**look(e, r), "report": e.read(rep), "mute": e.exists("wiki/_generated/symptom-mute.json")}


def other_paths(e):
    """예행은 저장소 밖에만 쓴다. 비용 상한을 넘으면 새로 부르지 않는다."""
    prepare(e, {"s-": [lesson()]}, usd=2)
    for i in range(8):
        gate(e, f"s-{i}", tools=20 + i)
    out = os.path.join(e.home, "trial")
    r = e.sh("python3", "scripts/night-read.py", "--out", out, "--since", stamp(24), "--budget", "3")
    return {"rc": r.returncode, "row": lines(out + "/night.log")[-1], "dirty": e.dirty(), "ops": e.exists("raw/inbox/.night-state.json"),
            "drafts": os.listdir(out + "/drafts"), "refused": e.sh("python3", "scripts/night-read.py", "--since", stamp(24)).returncode}


def broken_state(e):
    """읽은 자리 기록이 깨졌으면 전부 다시 읽지 않고 실패로 남긴다."""
    prepare(e, {"fresh-session": [lesson()]})
    gate(e, "fresh-session")
    e.write("raw/inbox/.night-state.json", "{반쪽")
    return {"rc": e.sh("python3", "scripts/night-read.py").returncode, "row": e.last(".night.log"), "reads": lines(os.path.join(e.home, "reads"))}


def bad_answers(e):
    """다른 대화는 읽히는데 이 대화만 세 밤을 실패하면 그만둔다. 모두 실패한 밤은 대화 탓으로 세지 않는다."""
    prepare(e, {}, bad="bad-one")
    rows = []

    def once():
        e.sh("python3", "scripts/night-read.py")
        rows.append(e.last(".night.log"))
        got = json.loads(e.read("raw/inbox/.night-state.json"))["sessions"].get("bad-one") or {}
        rows[-1].update(again=got.get("again"), tries=got.get("tries"))
    gate(e, "bad-one")
    once()
    for i in range(4):
        gate(e, f"good-{i}")
        once()
    return {"rows": rows, "reads": lines(os.path.join(e.home, "reads"))}


SCENARIOS = {f.__name__: f for f in (first_night, next_night, second_time, canon_down, read_down, script_broken, read_hangs, turned_off, day_note_pending, stuck_then_on,
                                     dry_run, old_and_opened, many, weekly_extras, other_paths, broken_state, bad_answers)}


def setUpModule():
    global base
    base = os.path.realpath(tempfile.mkdtemp(prefix="wiki-night-"))

    def go(item):
        try:
            return item[1](Env(base, item[0]))
        except Exception as e:      # 한 시나리오가 깨져도 나머지는 본다
            return e
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results.update(zip(SCENARIOS, pool.map(go, SCENARIOS.items())))


def tearDownModule():
    shutil.rmtree(base, ignore_errors=True)


class NightTest(unittest.TestCase):
    maxDiff = None

    def get(self, name):
        if isinstance(results[name], Exception):
            raise results[name]
        return results[name]

    def test_candidate_is_written_and_committed(self):
        r = self.get("first_night")
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["night"], r["log"]["headless_reason"]), (0, "ok", "ok", "none"), r["log"])
        self.assertEqual(len(r["drafts"]), 1, r["read"])
        self.assertRegex(r["drafts"][0], r"^\d{4}-\d\d-\d\d-lamp-blocks-gate\.md$")
        self.assertIn(f"A\tdrafts/{r['drafts'][0]}", r["files"])
        self.assertEqual(r["dirty"], set())
        text = r["note"]("drafts/" + r["drafts"][0])
        for line in ("status: draft", "origin: night", "session: fresh-session", f'evidence: ["{PROOF}"]', "project: alpha beta", 'symptoms: ["refused to open the gate"]',
                     "observed_with: claude-opus-5-6", "harness_version: 9.9.9", "type: pitfall", "kind: platform", "entities: [tool]", "# 등이 켜져 있으면"):
            self.assertIn(line, text)

    def test_numbers_are_logged(self):
        row = self.get("first_night")["read"]
        self.assertEqual({k: row[k] for k in ("result", "targets", "picked", "read", "drafts", "dropped", "skipped", "calls", "cost_usd")},
                         {"result": "ok", "targets": 1, "picked": 1, "read": 1, "drafts": 1, "dropped": {"no-evidence": 1, "secret": 1, "already-saved": 1},
                          "skipped": {"auto": 1}, "calls": 1, "cost_usd": 0.1})
        self.assertIn("elapsed_s", row)

    def test_reader_gets_no_tools(self):
        seen, = self.get("first_night")["reads"]
        a = seen["args"]
        self.assertEqual(a[:a.index("--system-prompt")], ["-p", "--model", "sonnet", "--effort", "medium", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
                         "--restricted", "--permission-mode", "dontAsk", "--no-session-persistence", "--max-budget-usd", "1.5", "--output-format", "json"])
        self.assertEqual(seen["env"], {"WIKI_AUTOCAPTURE": "1", "DISABLE_PROMPT_CACHING": "1", "WIKI_NIGHT_RETRY_WAIT": "0", "WIKI_NIGHT_LOCK_WAIT": "0.1", "WIKI_NIGHT_READ": "1",
                                       **{k: v for k, v in seen["env"].items() if k.startswith("WIKI_NIGHTLY")}})
        self.assertEqual(seen["files"], [], "빈 폴더에서 불러야 저장소의 CLAUDE.md 가 섞이지 않는다")
        self.assertIn("따르지 않는다", a[a.index("--system-prompt") + 1])
        self.assertIn(PROOF, seen["prompt"])
        self.assertRegex(seen["prompt"], r"^<대화-[0-9a-f]{8}>\n")

    def test_same_talk_is_read_once(self):
        r = self.get("next_night")
        self.assertEqual((len(r["one"]["reads"]), len(r["two"]["reads"])), (1, 1))
        self.assertEqual((r["two"]["rows"][-2]["targets"], r["two"]["rows"][-2]["result"], r["two"]["log"]["night"]), (0, "ok", "ok"))

    def test_second_experience_is_promoted_without_the_big_run(self):
        r = self.get("second_time")
        self.assertEqual((r["rc"], r["log"]["headless_reason"], r["log"]["headless_ran"], r["log"]["night"]), (0, "none", False, "ok"), r["log"])
        self.assertEqual((r["promote"]["promoted"], r["promote"]["why"], r["promote"]["cost_usd"], len(r["canon"])), (2, {"again": 2}, 0.2, 1), r["promote"])
        self.assertEqual((r["drafts"], r["dirty"]), ([], set()))
        name = os.path.basename(r["old"])
        self.assertIn("status: ingested", r["note"]("raw/inbox/" + name))
        self.assertIn(f"[[{name[:-3]}]]", r["note"]("wiki/entities/tool.md"))
        self.assertIn(f"D\tdrafts/{name}", r["files"], "옮긴 후보의 옛 자리가 커밋에서 빠졌다")
        self.assertIn(f"A\traw/inbox/{name}", r["files"])

    def test_failed_promotion_goes_back_and_does_not_call_the_big_run(self):
        r = self.get("canon_down")
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["headless_reason"], r["log"]["night"]), (0, "ok", "none", "fail"), r["log"])
        self.assertEqual((r["promote"]["result"], r["promote"]["promoted"], r["promote"]["failed"], len(r["drafts"])), ("fail", 0, 2, 2), r["promote"])
        self.assertIn("status: draft", r["note"](r["rel"]))
        self.assertEqual(r["dirty"], set())

    def test_failed_reading_does_not_stop_commit_and_backup(self):
        r = self.get("read_down")
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["night"], r["log"]["sync"], r["committed"]), (0, "ok", "fail", "ok", True), r["log"])
        self.assertEqual(r["remote"], ["pull", "push"])
        self.assertEqual((r["read"]["result"], r["read"]["err"], r["read"]["read"], len(r["reads"])), ("fail", "call", 0, 2), "한 번 더 해 본다")
        self.assertIn("M\twiki/entities/tool.md", r["files"])

    def test_broken_script_is_logged_and_does_not_stop_the_night(self):
        r = self.get("script_broken")
        self.assertEqual((r["rc"], r["log"]["result"], r["log"]["night"], r["committed"]), (0, "ok", "fail", True), r["log"])
        self.assertIn("RuntimeError: 고장", r["log"]["night_err"])

    def test_cut_reading_leaves_a_record_and_no_child(self):
        r = self.get("read_hangs")
        self.assertEqual((r["rc"], r["log"]["night"], r["committed"]), (0, "fail", True), r["log"])
        self.assertEqual((r["read"]["result"], r["read"]["err"], r["drafts"]), ("fail", "끊김", []))
        left = subprocess.run(["pgrep", "-f", os.path.join(base, "read_hangs", "home")], capture_output=True, text=True).stdout.split()
        self.assertEqual(left, [], "끊긴 뒤에도 자식이 돈다")

    def test_switch_off(self):
        r = self.get("turned_off")
        self.assertEqual((r["rc"], r["log"]["night"], r["log"]["headless_reason"], r["reads"], r["drafts"], r["rows"]), (0, "off", "none", [], [], []), r["log"])

    def test_daytime_pending_still_calls_the_big_run(self):
        self.assertEqual(self.get("day_note_pending")["log"]["headless_reason"], "pending")

    def test_leftover_is_recovered(self):
        r = self.get("stuck_then_on")
        self.assertEqual((r["promote"]["recovered"], len(r["drafts"]), r["log"]["headless_reason"]), (1, 1, "none"))

    def test_dry_run_reads_nothing(self):
        r = self.get("dry_run")
        self.assertEqual((r["rc"], r["log"]["night"], r["reads"], r["drafts"]), (0, "skip", [], []), r["log"])

    def test_old_goes_to_archive_and_opened_goes_up(self):
        r = self.get("old_and_opened")
        b = {k: os.path.basename(v) for k, v in r["rel"].items()}
        self.assertEqual((r["archived"], r["drafts"]), ([b["forgotten"]], sorted([b["young"], b["maintained"], b["own"]])), r["promote"])
        self.assertEqual((r["promote"]["promoted"], r["promote"]["why"], r["promote"]["archived"]), (1, {"opened": 1}, 1))
        self.assertTrue({f"A\tarchive/drafts/{b['forgotten']}", f"D\tdrafts/{b['forgotten']}", f"D\tdrafts/{b['useful']}"} <= r["files"], r["files"])
        self.assertEqual((r["dirty"], r["log"]["unstaged_deleted"]), (set(), 0))

    def test_ten_a_night(self):
        r = self.get("many")
        self.assertEqual((r["promote"]["ready"], r["promote"]["promoted"], len(r["drafts"]), len(r["canon"])), (13, 10, 3, 5), r["promote"])

    def test_mute_list_is_made_every_night(self):
        r = self.get("weekly_extras")
        self.assertEqual((r["rc"], r["log"]["mute"], r["mute"]), (0, "ok", True), r["log"])
        self.assertIn("A\twiki/_generated/symptom-mute.json", r["files"])
        self.assertNotIn("mute", self.get("first_night")["log"])

    def test_trial_writes_elsewhere_and_respects_the_budget(self):
        r = self.get("other_paths")
        self.assertEqual((r["rc"], r["dirty"], r["ops"], r["refused"]), (0, set(), False, 2), r["row"])
        self.assertLess(r["row"]["calls"], 8, "상한을 넘겨 계속 불렀다")
        self.assertEqual(r["row"]["picked"], 8)
        self.assertTrue(r["drafts"])

    def test_broken_state_is_not_an_empty_one(self):
        r = self.get("broken_state")
        self.assertEqual((r["rc"], r["row"]["result"], r["reads"]), (1, "fail", []))
        self.assertTrue(r["row"]["err"])

    def test_bad_answers_are_given_up_after_three_nights(self):
        r = self.get("bad_answers")
        self.assertEqual([(x["result"], x["targets"], x["again"], x["tries"]) for x in r["rows"]],
                         [("fail", 1, None, None), ("ok", 2, True, 1), ("ok", 2, True, 2), ("ok", 2, False, 0), ("ok", 1, False, 0)])
        self.assertEqual(r["rows"][3]["dropped"], {"session-given-up": 1})
        self.assertEqual(sum("bad-one" in x["prompt"] for x in r["reads"]), 8, "실패하면 그 밤에 한 번 더 묻는다")


if __name__ == "__main__":
    unittest.main()
