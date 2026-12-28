"""
Role: 소환 색인 빌더(scripts/build-triggers.py)의 회귀 테스트
Key Features: 임시 폴더의 작은 wiki 로 역색인(recall-lex.json)과 그 key·출처 프로젝트(pj)·단위 밖 인용 노트 복귀·
              supersedes/kind/meta 제외·range 규칙·재빌드 결정성·원자적 쓰기와 쓰기 실패·겹친 빌드·모듈 로드 경로를 검증
Dependencies: python3(stdlib unittest), scripts/recall_text.py
Notes:
  - 저장소의 빌더를 그대로 실행하면 실사용 색인을 덮는다. 임시 위키의 scripts/ 에 둔 사본만 돌린다.
  - RECALL_BUILDER 로 다른 판의 빌더를 지정할 수 있다 — 고치기 전 구현에서 무엇이 실패하는지 재는 용도.
  - 낱말 확인은 역색인 구조를 직접 읽는다. 겹침 점수(recall_text.match)로 재면 점수식이 바뀔 때 색인 테스트가 깨진다.
"""
import fcntl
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
BUILDER = os.environ.get("RECALL_BUILDER") or os.path.join(ROOT, "scripts", "build-triggers.py")
RECALL_TEXT = os.path.join(ROOT, "scripts", "recall_text.py")
sys.path.insert(0, os.path.dirname(RECALL_TEXT))
import recall_text

NOTE = """---
captured: {day}
domain: both
value: high
status: {status}
origin: manual
dedup_key: {key}
project: {project}
entities: [{entities}]
kind: {kind}
{extra}---

# {title}

{body}
"""
PAGE = """---
type: entity
domain: both
created: 2026-01-01
updated: 2026-01-01
---

# {title}

> {blurb}

{body}
"""


class Wiki:
    """임시 wiki 하나. note()·page() 로 채우고 build() 로 색인을 만든다."""

    def __init__(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="recall-index-"))
        for d in ("raw/inbox", "scripts", "wiki/_generated", "wiki/entities", "wiki/concepts",
                  "wiki/topics", "wiki/sources", "wiki/conflicts"):
            os.makedirs(os.path.join(self.root, d))
        # 빌더는 자기 윗폴더에 raw/inbox 가 있으면 그곳을 위키로 본다. 사본을 돌리므로 진짜 위키에 닿지 않는다
        for name in ("recall_text.py", "note_schema.py", "kit_paths.py", "oscompat.py"):
            shutil.copy(os.path.join(ROOT, "scripts", name), os.path.join(self.root, "scripts"))
        self.builder = os.path.join(self.root, "scripts", "build-triggers.py")
        shutil.copy(BUILDER, self.builder)
        self.gen = os.path.join(self.root, "wiki", "_generated")
        self.out = os.path.join(self.gen, "triggers.json")
        self.lex_out = os.path.join(self.gen, recall_text.LEX_NAME)

    def write(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def note(self, key, title, body="본문.", status="ingested", kind="platform", project="alpha",
             entities="", day="2026-01-01", extra=""):
        stem = f"{day}-{key}"
        self.write(f"raw/inbox/{stem}.md", NOTE.format(
            day=day, status=status, key=key, project=project, entities=entities, kind=kind,
            extra=extra, title=title, body=body))
        return stem

    def page(self, name, body, sub="entities", blurb="도구 요약"):
        self.write(f"wiki/{sub}/{name}.md", PAGE.format(title=name, blurb=blurb, body=body))

    def run(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-B", self.builder, *args], capture_output=True,
                              text=True, cwd=cwd or self.root, timeout=60)

    def build(self):
        r = self.run()
        if r.returncode:
            raise AssertionError(f"빌드 실패: {r.stderr[-800:]}")
        self.stdout = r.stdout
        with open(self.out, encoding="utf-8") as f:
            self.idx = json.load(f)
        self.lex = None
        if os.path.exists(self.lex_out):
            with open(self.lex_out, encoding="utf-8") as f:
                self.lex = json.load(f)
        return self.idx


class IndexCase(unittest.TestCase):
    def setUp(self):
        self.w = Wiki()
        self.addCleanup(shutil.rmtree, self.w.root, True)

    def paths(self):
        return [n["f"] for n in self.w.idx["notes"]]

    def find(self, text):
        """제목에 text 가 든 항목의 번호. 정확히 하나여야 한다."""
        got = [i for i, n in enumerate(self.w.idx["notes"]) if text in n["t"]]
        self.assertEqual(len(got), 1, f"'{text}' 항목이 {len(got)}건")
        return got[0]

    def words(self, i, field=None):
        """항목 i 에 걸린 낱말. field 0=강한 글, 1=약한 글, None=둘 다."""
        self.assertIsNotNone(self.w.lex, "역색인 파일이 없다")
        return {w for w, ids in self.w.lex["post"].items()
                if any(i in ids[f] for f in ((0, 1) if field is None else (field,)))}


class TestLexicon(IndexCase):
    def test_각_주장은_자기_근거의_낱말만_갖는다(self):
        a = self.w.note("a", "프루닝 누락으로 과금 폭증", project="alpha")
        b = self.w.note("b", "스트리밍 버퍼 때문에 삭제 거부", project="beta")
        self.w.page("tool", "## 핵심 사실\n\n"
                    f"- **파티션 조건을 빼먹으면 조회 비용이 몇 배로 커진다** — 월말청구서에서 드러났다 ([[{a}]])\n"
                    f"- **방금 넣은 행은 바로 지울 수 없으니 기다려야 한다** — 구십분대기 후 풀린다 ([[{b}]])\n")
        self.w.build()
        i, j = self.find("파티션 조건을"), self.find("방금 넣은 행은")
        self.assertLessEqual({"파티션", "프루닝", "과금"}, self.words(i, 0))
        self.assertLessEqual({"버퍼", "스트리밍"}, self.words(j, 0))
        self.assertIn("월말청구서", self.words(i, 1))
        self.assertIn("구십분대기", self.words(j, 1))
        self.assertFalse(self.words(i) & {"버퍼", "스트리밍", "구십분대기"})
        self.assertFalse(self.words(j) & {"프루닝", "과금", "월말청구서"})

    def test_엔티티_없는_인용도_낱말과_프로젝트를_준다(self):
        a = self.w.note("a", "루브릭 땜질은 과적합", entities="", project="alpha")
        self.w.page("rubric", f"- **작은 표본으로 기준을 고치면 안 된다** — 일치율만 오른다 ([[{a}]])\n",
                    sub="concepts")
        self.w.build()
        i = self.find("작은 표본으로")
        self.assertEqual(self.w.idx["notes"][i]["e"], [])
        self.assertLessEqual({"루브릭", "땜질", "과적합"}, self.words(i, 0))
        self.assertEqual(self.w.idx["notes"][i].get("pj"), ["alpha"])

    def test_여러_원본을_인용하면_모두_합치고_프로젝트는_중복_없이(self):
        a = self.w.note("a", "청크 경계가 깨진다", project="alpha")
        b = self.w.note("b", "인코더 지연이 쌓인다", project="beta")
        c = self.w.note("c", "세그먼트 누락", project="alpha")
        d = self.w.note("d", "워터마크 겹침", project="unknown")
        self.w.page("tool", f"- **영상을 이어 붙일 때 길이가 어긋난다** — 네 번 겪음 "
                            f"([[{a}]], [[{b}|둘째]], {c}.md, [[{d}]])\n")
        self.w.build()
        i = self.find("영상을 이어 붙일")
        self.assertLessEqual({"청크", "인코더", "세그먼트", "워터마크"}, self.words(i, 0))
        self.assertEqual(self.w.idx["notes"][i].get("pj"), ["alpha", "beta"])

    def test_프로젝트가_unknown_뿐이면_pj_를_달지_않는다(self):
        a = self.w.note("a", "청크 경계가 깨진다", project="unknown")
        self.w.page("tool", f"- **영상을 이어 붙일 때 길이가 어긋난다** — 근거 ([[{a}]])\n")
        self.w.build()
        self.assertNotIn("pj", self.w.idx["notes"][self.find("영상을 이어 붙일")])
        self.words(0)       # 역색인이 없는 옛 색인에서 거저 통과하지 않게

    def test_링크_표적과_노트_파일명은_낱말이_아니고_표시글은_낱말이다(self):
        a = self.w.note("zebra-filename-slug", "청크 경계가 깨진다")
        self.w.page("tool", f"- **영상을 이어 붙일 때 앞뒤 길이가 서로 어긋난다** — [[hidden-target|보이는표시글]] "
                            f"[[bare-target]] 참고, 원문 {a}.md ([[{a}]])\n")
        self.w.build()
        # 강한 글은 표시 제목 그대로다(짧은 주장에는 첫 문장이 붙어 파일명이 섞일 수 있다). 제거는 약한 글의 규칙이다
        got = self.words(self.find("영상을 이어 붙일"), 1)
        self.assertIn("보이는표시글", got)
        leaked = [w for w in got if re.search(r"zebra|slug|hidden|bare-target|2026-01-01", w)]
        self.assertEqual(leaked, [])

    def test_원본_노트는_제목이_강하고_본문이_약하다(self):
        self.w.note("p", "타임존 기본값이 다르다", status="pending", body="자정경계 집계가 하루 밀린다.")
        self.w.build()
        i = self.find("타임존 기본값")
        self.assertIn("타임존", self.words(i, 0))
        self.assertIn("자정경계", self.words(i, 1))
        self.assertNotIn("타임존", self.words(i, 1))

    def test_페이지_통째_항목은_약한_글이_없다(self):
        self.w.page("tool", "## 핵심 사실\n\n평문단락에만있는말 이다.\n", blurb="도구 한줄요약")
        self.w.build()
        i = self.find("도구 한줄요약")
        self.assertIn("한줄요약", self.words(i, 0))
        self.assertEqual(self.words(i, 1), set())

    def test_역색인_번호는_최종_정렬된_배열의_번호다(self):
        # 빌드 도중 순서(노트 → 페이지)와 최종 순서(high·최신순)가 다르도록 값을 섞는다
        self.w.note("old", "가장오래된노트 하나", status="pending", day="2025-01-01")
        self.w.note("new", "가장최근노트 하나", status="pending", day="2026-06-01")
        self.w.page("tool", "- **중간날짜주장 이 여기에 놓인다** — 근거 없음\n")
        idx = self.w.build()
        self.words(0)
        self.assertEqual(self.w.lex["n"], len(idx["notes"]))
        self.assertEqual(self.w.lex["key"], recall_text.index_key(idx["notes"]))
        for word in ("가장오래된노트", "가장최근노트", "중간날짜주장"):
            self.assertEqual(self.w.lex["post"][word][0], [self.find(word)])


class TestRange(IndexCase):
    def test_상위_소제목은_하위_주장_낱말을_물려받지_않는다(self):
        a = self.w.note("a", "하위출처낱말 이야기", project="beta")
        b = self.w.note("b", "상위출처낱말 이야기", project="alpha")
        self.w.page("tool", "## 배포할 때 알아 둘 상위 주장 묶음\n\n"
                            f"상위문단낱말 설명 ([[{b}]])\n\n"
                            f"- **하위 주장은 자기 근거만 가져야 한다** — 하위본문낱말 ([[{a}]])\n")
        self.w.build()
        up, low = self.find("상위 주장 묶음"), self.find("하위 주장은")
        self.assertLessEqual({"상위출처낱말", "상위문단낱말"}, self.words(up))
        self.assertFalse(self.words(up) & {"하위출처낱말", "하위본문낱말"})
        self.assertLessEqual({"하위출처낱말", "하위본문낱말"}, self.words(low))
        self.assertFalse(self.words(low) & {"상위출처낱말", "상위문단낱말"})
        self.assertEqual(self.w.idx["notes"][up]["pj"], ["alpha"])
        self.assertEqual(self.w.idx["notes"][low]["pj"], ["beta"])


class TestExclusion(IndexCase):
    def test_뒤집힌_노트의_글은_색인에_새지_않는다(self):
        old = self.w.note("old-claim", "뒤집힌제목하나", body="뒤집힌본문하나", project="gone")
        dead = self.w.note("dead-claim", "뒤집힌제목둘", body="뒤집힌본문둘", status="superseded",
                           project="gone")
        new = self.w.note("new-claim", "새제목 이 옳다", extra="supersedes: [old-claim]\n")
        # 단위 안 인용과 단위 밖 인용 둘 다 — 복귀 규칙이 뒤집힌 노트를 되살리면 안 된다
        self.w.page("tool", f"단위 밖 문단 ([[{old}]], [[{dead}]])\n\n"
                            f"- **지금은 새 주장이 맞는 것으로 본다** — 근거 ([[{new}]], [[{old}]], [[{dead}]])\n")
        idx = self.w.build()
        self.words(0)
        self.assertEqual([p for p in self.paths() if "old-claim" in p or "dead-claim" in p], [])
        self.assertEqual(re.findall(r"뒤집힌(?:제목|본문)\w*", json.dumps([idx, self.w.lex], ensure_ascii=False)), [])
        self.assertEqual(idx["notes"][self.find("지금은 새 주장이")]["pj"], ["alpha"])

    def test_harness_는_shadow_로_남는다(self):
        self.w.note("h", "항상 지킬 운영 규칙", kind="harness", status="pending")
        self.w.build()
        self.assertIs(self.w.idx["notes"][self.find("항상 지킬")].get("shadow"), True)

    def test_흡수된_harness_는_단위_밖_인용이어도_되살리지_않는다(self):
        h = self.w.note("h", "항상 지킬 운영 규칙", kind="harness")
        self.w.page("tool", f"문단 인용 ([[{h}]])\n")
        self.w.build()
        self.assertNotIn(f"raw/inbox/{h}.md", self.paths())

    def test_decision_과_domain_fact_는_단위_밖_인용이어도_색인하지_않는다(self):
        d = self.w.note("d", "일회성 결정 하나", kind="decision")
        f = self.w.note("f", "사내 사실 하나", kind="domain-fact")
        self.w.page("tool", f"문단에서만 인용 ([[{d}]], [[{f}]])\n")
        self.w.build()
        self.assertEqual([p for p in self.paths() if p.startswith("raw/")], [])


    def test_meta_는_엔티티로_잡지_않고_노트는_남긴다(self):
        # 도구 훅은 명령 속 낱말로 엔티티를 찾는다. meta 가 엔티티면 HTML `<meta …>` 가 든 명령마다 광고 노트가 붙는다
        a = self.w.note("a", "광고 라이브러리 수집 제약", entities="meta, facebook")
        self.w.page("tool", f"평문단 인용 ([[{a}]])\n")
        idx = self.w.build()
        self.assertEqual(idx["notes"][self.find("광고 라이브러리 수집")]["e"], ["facebook"])
        self.assertNotIn("meta", idx["by_entity"])
        self.assertNotIn("meta", idx["patterns"])


class TestReturn(IndexCase):
    def test_단위_밖에서만_인용된_노트는_원본_항목으로_돌아온다(self):
        a = self.w.note("a", "문단에만 녹은 교훈", body="복귀본문낱말", entities="bigquery", project="beta")
        b = self.w.note("b", "출처 목록에만 있는 교훈")
        c = self.w.note("c", "주장에 녹은 교훈")
        self.w.page("tool", f"## 핵심 사실\n\n평문단 인용 ([[{a}]])\n\n"
                            f"- **이 주장은 근거를 단위 안에 갖고 있다** — 근거 ([[{c}]])\n\n"
                            f"## 출처\n\n- [[{b}]]\n- [[{c}]]\n")
        idx = self.w.build()
        raw = [p for p in self.paths() if p.startswith("raw/")]
        self.assertEqual(sorted(raw), [f"raw/inbox/{a}.md", f"raw/inbox/{b}.md"])
        i = self.find("문단에만 녹은")
        n = idx["notes"][i]
        self.assertEqual((n["p"], n["e"], n["k"], n["d"]), ("beta", ["bigquery"], "platform", "2026-01-01"))
        self.assertNotIn("a", n)
        self.assertIn(i, idx["by_entity"]["bigquery"])
        self.assertIn("복귀본문낱말", self.words(i, 1))
        self.assertRegex(self.w.stdout, r"단위 밖 인용 복귀 2건")

    def test_다른_페이지의_주장이_인용하면_돌아오지_않는다(self):
        a = self.w.note("a", "두 곳에서 인용된 교훈")
        self.w.page("one", f"평문단 인용 ([[{a}]])\n")
        self.w.page("two", f"- **다른 페이지의 주장이 이 노트를 품는다** — 근거 ([[{a}]])\n")
        self.w.build()
        self.assertNotIn(f"raw/inbox/{a}.md", self.paths())

    def test_인용_없는_ingested_노트는_그대로_남는다(self):
        a = self.w.note("a", "아무도 인용하지 않은 교훈")
        self.w.page("tool", "본문뿐이다.\n")
        self.w.build()
        self.assertIn(f"raw/inbox/{a}.md", self.paths())


class TestBuild(IndexCase):
    def fill(self):
        a = self.w.note("a", "파티션 프루닝 누락", entities="bigquery")
        self.w.note("b", "크로마 서브샘플링 경고", entities="ffmpeg, bigquery", status="pending")
        self.w.page("bigquery", f"- **파티션 조건을 빼먹으면 비용이 커진다** — 근거 ([[{a}]])\n")

    def test_같은_입력이면_바이트까지_같다(self):
        self.fill()
        # 집합 순회 순서가 새면 해시 시드가 다른 실행에서 갈린다. 시드 고정값 둘로 확인한다
        got = []
        for seed in ("1", "2"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            r = subprocess.run([sys.executable, "-B", self.w.builder], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-800:])
            self.assertTrue(os.path.exists(self.w.lex_out), "역색인 파일이 없다")
            pair = []
            for path in (self.w.out, self.w.lex_out):
                with open(path, "rb") as f:
                    pair.append(f.read())
            got.append(pair)
        self.assertEqual(got[0], got[1])

    def test_역색인은_따로_쓰고_색인에는_넣지_않는다(self):
        self.fill()
        idx = self.w.build()
        self.words(0)
        self.assertNotIn("lex", idx)
        self.assertEqual(self.w.lex["v"], recall_text.LEX_VERSION)
        self.assertEqual(set(self.w.lex), {"v", "n", "post", "key"})
        self.assertRegex(self.w.stdout, rf"낱말 {len(self.w.lex['post'])}종 \| [\d.]+KB")

    def test_역색인은_out_과_같은_폴더에_쓰고_기본_위치는_건드리지_않는다(self):
        self.fill()
        elsewhere = os.path.join(self.w.root, "trial")
        r = self.w.run("--out", os.path.join(elsewhere, "triggers.json"))
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertEqual(sorted(os.listdir(elsewhere)), sorted(["triggers.json", recall_text.LEX_NAME, "symptoms.json"]))
        self.assertEqual(os.listdir(self.w.gen), [])

    def test_내부용_키가_산출물에_남지_않는다(self):
        self.fill()
        idx = self.w.build()
        self.words(0)
        self.assertEqual([k for n in idx["notes"] for k in n if k.startswith("_")], [])

    def test_다른_폴더에서_실행하거나_모듈로_불러와도_된다(self):
        self.fill()
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        r = self.w.run(cwd=elsewhere)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        # wiki-lint·ingest-plan·canonicalize 가 쓰는 방식. 불러오기만으로 색인을 쓰면 안 된다
        for name in os.listdir(self.w.gen):
            os.remove(os.path.join(self.w.gen, name))
        code = ("import importlib.util, sys\n"
                "s = importlib.util.spec_from_file_location('bt', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "u = m.extract_units(['- **파티션 조건을 빼먹으면 비용이 커진다** — 근거'])\n"
                "assert len(u) == 1 and m.is_volatile(['claude-code']) and m.canon('gh') == 'github'\n"
                "assert m.recall_text.LEX_VERSION\n")
        r = subprocess.run([sys.executable, "-B", "-c", code, self.w.builder], capture_output=True,
                           text=True, cwd=elsewhere)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertEqual(os.listdir(self.w.gen), [])


class TestWrite(IndexCase):
    """훅은 빌드 중에도 산출물을 읽는다. 언제 읽어도 온전한 옛 판이나 온전한 새 판이어야 한다."""

    def setUp(self):
        super().setUp()
        self.w.note("first", "처음부터 있던 노트", status="pending")
        self.w.build()
        self.before = self.contents()
        self.w.note("second", "나중에 들어온 노트", status="pending", day="2026-02-02")

    def contents(self):
        out = {}
        for name in os.listdir(self.w.gen):
            with open(os.path.join(self.w.gen, name), encoding="utf-8") as f:
                out[name] = f.read()
        return out

    def patched(self, patch):
        """빌더를 불러와 patch 코드를 적용한 뒤 main() 을 돌린다. 디스크 오류를 흉내 내는 용도."""
        code = ("import builtins, errno, importlib.util, os, sys\n"
                "s = importlib.util.spec_from_file_location('bt', sys.argv.pop(1))\n"
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "real_open, real_replace = builtins.open, os.replace\n" + patch + "\nm.main()\n")
        return subprocess.run([sys.executable, "-B", "-c", code, self.w.builder], capture_output=True, text=True)

    def test_읽는_중에_빌드해도_옛_판을_끝까지_읽는다(self):
        with open(self.w.out, encoding="utf-8") as a, open(self.w.lex_out, encoding="utf-8") as b:
            self.w.build()
            self.assertEqual(a.read(), self.before["triggers.json"])
            self.assertEqual(b.read(), self.before[recall_text.LEX_NAME])
        after = self.contents()
        self.assertEqual(set(after), set(self.before), "임시 파일이 남았다")
        self.assertNotEqual(after, self.before)

    def test_역색인을_먼저_바꾸고_색인을_나중에_바꾼다(self):
        r = self.patched("def rep(a, b):\n    print('바꿈', os.path.basename(b)); real_replace(a, b)\nos.replace = rep")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertEqual(re.findall(r"바꿈 (\S+)", r.stdout), ["symptoms.json", recall_text.LEX_NAME, "triggers.json"])

    def test_어느_파일을_쓰다_실패해도_모두_옛_판이고_임시_파일이_없다(self):
        for name in (recall_text.LEX_NAME, "triggers.json", "symptoms.json"):
            with self.subTest(name):
                # 절반만 쓰고 디스크가 찬 상황
                r = self.patched(
                    "class Full:\n"
                    "    def __init__(self, f): self.f = f\n"
                    "    def __enter__(self): return self\n"
                    "    def __exit__(self, *a): self.f.close()\n"
                    "    def write(self, t):\n"
                    "        self.f.write(t[:len(t) // 2]); raise OSError(errno.ENOSPC, '디스크 참')\n"
                    "def op(p, mode='r', *a, **k):\n"
                    "    f = real_open(p, mode, *a, **k)\n"
                    f"    return Full(f) if 'w' in mode and os.path.basename(str(p)).startswith({name!r}) else f\n"
                    "builtins.open = op")
                self.assertNotEqual(r.returncode, 0, "쓰기에 실패했는데 정상 종료했다")
                self.assertIn("디스크 참", r.stderr)
                self.assertEqual(self.contents(), self.before)

    def test_색인_교체에_실패하면_색인은_옛_판이고_key_가_어긋난다(self):
        r = self.patched("def rep(a, b):\n"
                         "    if b.endswith('triggers.json'): raise OSError(errno.EIO, '교체 실패')\n"
                         "    real_replace(a, b)\nos.replace = rep")
        self.assertNotEqual(r.returncode, 0)
        after = self.contents()
        self.assertEqual(set(after), set(self.before), "임시 파일이 남았다")
        self.assertEqual(after["triggers.json"], self.before["triggers.json"])
        # 훅이 짝이 아님을 알아채 대체 경로로 갈 수 있어야 한다
        self.assertNotEqual(json.loads(after[recall_text.LEX_NAME])["key"],
                            recall_text.index_key(json.loads(after["triggers.json"])["notes"]))

    def paired(self):
        """색인과 역색인이 같은 빌드의 것인가."""
        after = self.contents()
        return json.loads(after[recall_text.LEX_NAME])["key"] == recall_text.index_key(json.loads(after["triggers.json"])["notes"])

    def test_두_빌드가_겹쳐도_짝이_맞고_늦게_온_자료가_남는다(self):
        # 앞 빌드가 역색인만 바꾸고 멈춘 사이에 새 노트가 들어오고 뒤 빌드가 시작한다.
        # 앞 빌드는 뒤 빌드가 색인을 바꾸거나 3초가 지나면 이어 간다 — 잠금이 있으면 뒤 빌드가 못 끼어든다
        mark = os.path.join(self.w.root, "mark")
        code = ("import importlib.util, os, sys, time\n"
                "s = importlib.util.spec_from_file_location('bt', sys.argv.pop(1))\n"
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "real = os.replace\n"
                "def rep(a, b):\n"
                "    real(a, b)\n"
                f"    if b.endswith({recall_text.LEX_NAME!r}):\n"
                "        was = os.stat(m.OUT).st_ino\n"
                f"        open({mark!r}, 'w').close()\n"
                "        end = time.time() + 3\n"
                "        while time.time() < end and os.stat(m.OUT).st_ino == was: time.sleep(0.02)\n"
                "os.replace = rep\nm.main()\n")
        first = subprocess.Popen([sys.executable, "-B", "-c", code, self.w.builder], stdout=subprocess.DEVNULL)
        self.addCleanup(first.wait)
        end = time.time() + 30
        while not os.path.exists(mark) and time.time() < end:
            time.sleep(0.02)
        self.w.note("third", "두 빌드가 겹친 사이에 들어온 노트", status="pending", day="2026-03-03")
        r = self.w.run()
        self.assertEqual((r.returncode, first.wait()), (0, 0), r.stderr[-800:])
        self.assertTrue(self.paired(), "색인과 역색인이 다른 빌드의 것이다")
        self.assertIn("두 빌드가 겹친 사이에 들어온 노트", self.contents()["triggers.json"], "늦게 끝난 빌드가 옛 자료로 덮었다")

    def test_잠금이_안_풀려도_기다리다_끝까지_간다(self):
        fd = os.open(self.w.gen, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        r = self.patched("m.BUILD_LOCK_WAIT = 0.3")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertIn("잠금 없이", r.stdout)
        self.assertTrue(self.paired())

    def test_묵은_임시_파일만_치운다(self):
        old, live = self.w.out + ".tmp11111", self.w.lex_out + ".tmp22222"
        other = os.path.join(self.w.gen, "nightly-2026-01-01.md")
        for p in (old, live, other):
            with open(p, "w") as f:
                f.write("x")
        for p in (old, other):
            os.utime(p, (time.time() - 7200,) * 2)
        self.w.build()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(live), "동시에 도는 다른 빌드의 임시 파일을 지웠다")
        self.assertTrue(os.path.exists(other))


if __name__ == "__main__":
    unittest.main()
