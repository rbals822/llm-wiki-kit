"""
Role: 위키 검색 도구(scripts/wiki-search.py)를 작은 가짜 위키로 끝까지 돌려 보는 테스트
Key Features: 자동 색인에서 빠진 노트 찾기, superseded 제외, 모순 표시, 노트→주장 올림, 새 칸 유무, 약한 결과, 후보(drafts/), 노트만 찾기,
              15줄과 길이, 기록과 기록 실패, 저장해 둔 낱말의 갱신, 심링크로 부르는 `wiki find`
Dependencies: python3(stdlib unittest)
Notes: 스크립트는 자기 위치로 위키를 찾는다. 임시 폴더에 scripts/ 사본을 두고 다른 폴더에서 부른다. 임시 폴더(TMPDIR)도 따로 줘 실제 저장분과 섞이지 않게 한다
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE = "---\ncaptured: 2026-01-02\nstatus: {status}\ndedup_key: {key}\nkind: {kind}\nentities: [{ent}]\n{extra}---\n\n# {title}\n\n{body}\n"
FILLER = ("사과 배송 창고 재고", "음악 재생 목록 정렬", "지도 좌표 변환 오차", "달력 공휴일 표기", "사진 회전 메타데이터", "결제 영수증 인쇄", "날씨 예보 갱신", "번역 용어집 관리")


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="wiki search-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        for d in ("scripts", "raw/inbox", "wiki/entities", "wiki/concepts", "wiki/conflicts", "tmp"):
            os.makedirs(os.path.join(self.dir, d))
        for f in ("wiki-search.py", "recall_text.py", "build-triggers.py", "note_schema.py", "kit_paths.py", "oscompat.py", "wiki_cli.py", "py.sh"):
            shutil.copy(os.path.join(ROOT, "scripts", f), self.dir + "/scripts/")
        shutil.copytree(os.path.join(ROOT, "bin"), self.dir + "/bin")
        # 희소도는 항목 수로 정해진다. 무관한 노트가 있어야 드문 낱말이 드물어진다
        for i in range(400):
            self.note(f"filler-{i}", f"{FILLER[i % 8]} {i}번째 이야기", "본문")

    def write(self, rel, text):
        with open(os.path.join(self.dir, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def note(self, key, title, body="", kind="platform", status="ingested", ent="", extra="", folder="raw/inbox"):
        self.write(f"{folder}/2026-01-02-{key}.md", NOTE.format(key=key, title=title, body=body, kind=kind, status=status, ent=ent, extra=extra))

    def page(self, rel, body, extra=""):
        self.write(rel, f"---\ntype: entity\nupdated: 2026-01-03\n{extra}---\n\n# 이름\n\n> 요약\n\n{body}\n")

    def run_it(self, *args, sid="abcdef12-3456"):
        r = subprocess.run([sys.executable, self.dir + "/scripts/wiki-search.py", *args], cwd="/", capture_output=True, text=True, encoding="utf-8",
                           env={"PATH": os.environ["PATH"], "HOME": self.dir, "TMPDIR": self.dir + "/tmp", "CLAUDE_CODE_SESSION_ID": sid, "LANG": "ko_KR.UTF-8"})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def log_lines(self):
        with open(self.dir + "/raw/inbox/.search.log", encoding="utf-8") as f:
            return f.read().splitlines()

    def paths(self, *args):
        return [h["path"] for h in json.loads(self.run_it("--json", *args))]

    def test_a_new_wiki_with_three_notes_answers(self):
        """노트가 몇 건뿐이면 어떤 낱말도 드물지 않아 모두 "없음" 이 됐다. 막 설치한 사람은 전부 이 상태다."""
        for f in os.listdir(self.dir + "/raw/inbox"):
            os.remove(self.dir + "/raw/inbox/" + f)
        self.note("sed", "맥과 리눅스에서 함께 쓰는 스크립트의 sed 는 접미사를 붙여 쓴다", "맥 기본 sed 는 접미사가 꼭 필요하다", ent="sed")
        self.note("tar", "묶음의 해시를 비교하려면 수정 시각을 고정한다", "내용이 같아도 시각이 다르면 해시가 달라진다", ent="tar")
        self.note("csv", "엑셀에서 연 표의 한글이 깨지면 표식을 붙여 저장한다", "엑셀은 표식이 없으면 다른 글자표로 읽는다", ent="excel")
        out = self.run_it("버전 문자열 바꾸기", "sed 로 파일 고치기", "맥과 리눅스에서 다르게 동작")
        self.assertIn("1. 맥과 리눅스에서", out)
        self.assertEqual(self.paths("배포 묶음이 같은지", "해시 비교")[0], "raw/inbox/2026-01-02-tar.md")
        self.assertIn("위키에 없음", self.run_it("로고 색 고르기", "브랜드 대비 계산"))

    def test_notes_the_hook_never_shows_are_found(self):
        for kind in ("harness", "decision", "domain-fact"):
            self.note(kind, f"낙타 {kind} 등대 규칙", kind=kind)
            self.assertIn(f"raw/inbox/2026-01-02-{kind}.md", self.paths(f"{kind} 낙타 등대"))
        self.assertIn("[결정] 낙타 decision", self.run_it("decision 낙타 등대"))

    def test_superseded_is_left_out(self):
        self.note("old", "낙타 등대 옛 처방")
        self.note("marked", "낙타 등대 표시된 처방", status="superseded")
        self.note("new", "낙타 등대 새 처방", extra="supersedes: [old]\n")
        self.assertEqual(self.paths("낙타 등대 처방"), ["raw/inbox/2026-01-02-new.md"])

    def test_disputes_are_marked(self):
        self.note("c", "낙타 등대 다툼", status="contested")
        self.note("s", "고래 풍차 근거")
        self.write("wiki/conflicts/x.md", "---\nstatus: open\nsources: [s]\n---\n\n# 여우 돛단배 모순\n\n본문\n")
        self.write("wiki/conflicts/y.md", "---\nstatus: resolved\nsources: []\n---\n\n# 수달 열기구 모순\n\n본문\n")
        for q in ("낙타 등대 다툼", "고래 풍차 근거", "여우 돛단배 모순"):
            self.assertIn("1. [모순 미해결] ", self.run_it(q))
        self.assertIn("위키에 없음", self.run_it("수달 열기구"))

    def test_note_is_shown_as_the_claim_that_cites_it(self):
        self.note("base", "원본 제목은 다르게 적혔다", "낙타 등대 풍차 고래")
        self.page("wiki/entities/tool.md", "- **정리된 주장은 이렇게 한 문장으로 적는다** — 이유 ([[2026-01-02-base]])")
        self.assertEqual(self.paths("낙타 등대 풍차 고래")[0], "wiki/entities/tool.md#정리된-주장은-이렇게-한-문장으로-적는다")

    def test_new_fields(self):
        self.note("n", "제목은 해결한 뒤의 말이다", "할 일: 돛을 접는다",
                  extra='type: decision\nwhen: 낙타 등대를 세울 때\nsymptoms: ["flux capacitor, jammed"]\n')
        out = self.run_it("낙타 등대")
        self.assertIn("1. [결정] 제목은 해결한 뒤의 말이다 (2026-01) raw/inbox/2026-01-02-n.md", out)
        self.assertNotIn("돛을 접는다", out)
        self.assertEqual(self.paths("앞말 flux capacitor, jammed 뒷말"), ["raw/inbox/2026-01-02-n.md"])

    def test_claim_fields_and_subpage(self):
        self.page("wiki/entities/braze-liquid.md", "- **조건이면 이렇게 하라는 주장 한 문장** — 이유\n  - 언제: 낙타 등대를 세울 때\n"
                  "  - 증상: `no camels found`, ``a `b` jammed``\n  - 안 맞는 경우: 겨울", extra="entity: braze\n")
        self.assertTrue(self.paths("no camels found"))
        self.assertTrue(self.paths("a `b` jammed"))
        self.assertTrue(self.paths("브레이즈 낙타 등대"))

    def test_weak_and_empty_say_so(self):
        out = self.run_it("존재하지않는낱말 아무것도없음", "없는말둘")
        self.assertIn("위키에 없음. 찾은 말: 존재하지않는낱말 아무것도없음 / 없는말둘", out)
        self.assertIn("말을 바꿔 한 번 더", out)
        self.assertIn("결과=0 강함=0 후보=0 | - |", self.log_lines()[0])
        self.note("one", "낙타 이야기만 있다", "등대")
        out = self.run_it("낙타 등대 발레 화산")
        self.assertIn("확실히 맞는 것은 없다", out)
        self.assertIn("1. [약함] 낙타", out)

    def test_drafts_come_later_and_are_marked(self):
        os.mkdir(self.dir + "/drafts")
        self.note("sure", "낙타 등대 이야기", "풍차")
        self.note("maybe", "낙타 등대 풍차 고래", status="draft", folder="drafts", extra="supersedes: [sure]\n")
        self.assertEqual(self.paths("낙타 등대 풍차 고래"), ["raw/inbox/2026-01-02-sure.md", "drafts/2026-01-02-maybe.md"])
        out = self.run_it("낙타 등대 풍차 고래")
        self.assertIn("2. [후보] 낙타 등대 풍차 고래 (2026-01) drafts/2026-01-02-maybe.md", out)
        self.assertIn("말=1 결과=2 강함=1 후보=1", self.log_lines()[-1])
        # 후보만 맞으면 확인된 글로는 못 찾은 것이다
        self.note("alone", "수달 열기구 펭귄", status="draft", folder="drafts")
        self.assertIn("확실히 맞는 것은 없다", self.run_it("수달 열기구 펭귄"))
        self.assertIn("결과=1 강함=0 후보=1", self.log_lines()[-1])

    def test_one_switch_leaves_pages_out(self):
        self.note("base", "낙타 등대 풍차 근거")
        self.page("wiki/entities/tool.md", "- **낙타 등대 풍차를 정리한 주장 한 문장** — 이유 ([[2026-01-02-base]])")
        self.write("wiki/conflicts/x.md", "---\nstatus: open\nsources: [base]\n---\n\n# 낙타 등대 풍차 모순\n\n본문\n")
        self.assertTrue(any(p.startswith("wiki/entities/") for p in self.paths("낙타 등대 풍차")))
        with open(self.dir + "/scripts/wiki-search.py", encoding="utf-8") as f:
            code = f.read()
        self.assertEqual(code.count("\nREAD_PAGES = True"), 1)
        self.write("scripts/wiki-search.py", code.replace("\nREAD_PAGES = True", "\nREAD_PAGES = False"))
        self.assertEqual(self.paths("낙타 등대 풍차"), ["raw/inbox/2026-01-02-base.md"])
        self.assertIn("1. [모순 미해결] ", self.run_it("낙타 등대 풍차"))

    def wiki(self, *args):
        """다른 폴더에 만든 심링크로 부른다."""
        link = self.dir + "/tmp/wiki"
        if not os.path.lexists(link):
            os.symlink(self.dir + "/bin/wiki", link)
        return subprocess.run([link, *args], cwd="/", capture_output=True, text=True, encoding="utf-8",
                              env={"PATH": os.environ["PATH"], "HOME": self.dir, "TMPDIR": self.dir + "/tmp", "CLAUDE_CODE_SESSION_ID": "abcdef12-3456", "LANG": "ko_KR.UTF-8"})

    def test_command_through_a_link(self):
        self.note("a", "--dry-run 낙타 등대 풍차")
        r = self.wiki("find", "--dry-run 낙타 등대", "풍차")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("raw/inbox/2026-01-02-a.md", r.stdout)
        self.assertIn("검색 | sid=abcdef12 | 말=2 결과=1 ", self.log_lines()[0])
        for args in ((), ("find",), ("save", "x")):
            r = self.wiki(*args)
            self.assertEqual((r.returncode, r.stdout), (2, ""))
            self.assertIn("wiki", r.stderr)
        self.assertEqual(self.wiki("find", "--help").returncode, 0)
        self.assertEqual(len(self.log_lines()), 1)

    def test_several_queries_each_keep_their_best(self):
        self.note("a", "낙타 등대 풍차 하나")
        self.note("b", "고래 여우 돛단배 둘")
        self.assertEqual(set(self.paths("낙타 등대 풍차", "고래 여우 돛단배")), {"raw/inbox/2026-01-02-a.md", "raw/inbox/2026-01-02-b.md"})

    def test_output_stays_short_and_paths_whole(self):
        for i in range(18):
            self.note(f"long-{i}-" + "x" * 60, f"낙타 등대 풍차 {i} " + "긴 제목 " * 60, "긴 설명 " * 60)
        out = self.run_it("낙타 등대 풍차")
        self.assertLessEqual(len(out), 2600)
        self.assertEqual(sum(x.endswith(".md") for x in out.splitlines()), 15)
        self.assertEqual(out.count("x" * 60 + ".md"), 15)

    def test_log(self):
        self.note("a", "낙타 등대 풍차 하나")
        self.run_it("낙타 등대 풍차", "me@corp.example | sk-live-abcdef0123456789abcd " + "가" * 300)
        self.run_it("낙타", "--no-log")
        lines = self.log_lines()
        self.assertEqual(len(lines), 1)
        cells = lines[0].split(" | ")
        self.assertRegex(cells[0], r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] 검색$")
        self.assertEqual(cells[1:4], ["sid=abcdef12", "말=2 결과=1 강함=1 후보=0", "raw/inbox/2026-01-02-a.md"])
        self.assertLessEqual(len(cells[4]), 200)
        self.assertNotIn("corp.example", lines[0])
        self.assertNotIn("abcdef0123", lines[0])

    def test_log_failure_does_not_stop_the_search(self):
        self.note("a", "낙타 등대 풍차 하나")
        os.mkdir(self.dir + "/raw/inbox/.search.log")
        self.assertIn("2026-01-02-a.md", self.run_it("낙타 등대 풍차"))

    def test_saved_words_follow_the_files(self):
        self.note("a", "낙타 등대 풍차 하나")
        self.assertEqual(len(self.paths("낙타 등대 풍차")), 1)
        self.note("a", "고래 여우 돛단배 바뀐 글이다")
        self.note("b", "수달 열기구 펭귄")
        self.assertEqual((self.paths("낙타 등대 풍차"), self.paths("고래 여우 돛단배"), self.paths("수달 열기구 펭귄")),
                         ([], ["raw/inbox/2026-01-02-a.md"], ["raw/inbox/2026-01-02-b.md"]))
        os.remove(self.dir + "/raw/inbox/2026-01-02-b.md")
        self.assertEqual(self.paths("수달 열기구 펭귄"), [])
        for f in os.listdir(self.dir + "/tmp"):
            self.write("tmp/" + f, "{깨짐")
        self.assertEqual(len(self.paths("고래 여우 돛단배")), 1)


if __name__ == "__main__":
    unittest.main()
