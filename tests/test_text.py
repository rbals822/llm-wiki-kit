"""
Role: 색인 빌더와 프롬프트 훅이 같이 쓰는 낱말 모듈(scripts/recall_text.py)의 회귀 테스트
Key Features: 조사·어미 정리, 불용어, 복합 영문, NFD 한글, 역색인 필드, 접두 짝과 꼬리 길이, 본문 무게, 희소도,
              질문 낱말을 항목마다 한 번만 셈, index_key 의 순서·정체 민감도
Dependencies: python3(stdlib unittest), scripts/recall_text.py
Notes:
  - 상수 값을 그대로 베껴 적지 않고 그 값이 지키려는 관계(본문 둘 < 제목 하나 등)를 본다. 값을 조금 옮기는 튜닝은
    통과하고 관계가 뒤집히면 걸리게 하기 위해서다. 꼬리 길이만은 경계 자체가 규칙이라 양쪽을 다 본다.
"""
import math
import os
import sys
import unicodedata
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import recall_text as rt


def score(docs, text):
    """[(강한 글, 약한 글)] 에서 질문의 항목별 점수(희소도 × 무게의 합)."""
    hits, _ = rt.match(rt.build_lexicon(docs), text)
    return {i: sum(idf * k for idf, k in m.values()) for i, m in hits.items()}


def weight(doc, text, word=None):
    """항목 하나짜리 역색인에서 질문 낱말의 무게. 안 맞으면 0."""
    hits, _ = rt.match(rt.build_lexicon([doc]), text)
    return hits.get(0, {}).get(word or text, (0, 0))[1]


class TestStems(unittest.TestCase):
    def test_조사가_달라도_같은_낱말이다(self):
        for form in ("파티션", "파티션은", "파티션을", "파티션에서", "파티션으로", "파티션까지", "파티션처럼"):
            self.assertEqual(rt.stems(form), {"파티션"}, form)

    def test_어미가_달라도_같은_낱말이다(self):
        for form in ("삭제", "삭제하면", "삭제했는데", "삭제합니다", "삭제되면", "삭제됐어"):
            self.assertEqual(rt.stems(form), {"삭제"}, form)

    def test_조사는_두_겹까지_떼고_두_글자_밑으로는_줄이지_않는다(self):
        self.assertEqual(rt.stem("작업실까지는"), "작업실")
        self.assertEqual(rt.stem("회의"), "회의")
        self.assertEqual(rt.stem("나이"), "나이")

    def test_영문에는_조사_규칙을_쓰지_않고_영문_뒤_조사는_뗀다(self):
        self.assertEqual(rt.stem("bigquery"), "bigquery")
        self.assertEqual(rt.stems("BigQuery에서"), {"bigquery"})

    def test_불용어와_한_글자는_빠진다(self):
        self.assertEqual(rt.stems("이 문제 확인 방식 the with 보여줘 어떻게 a"), set())

    def test_조사를_떼고_나서_불용어가_되는_낱말도_빠진다(self):
        self.assertEqual(rt.stems("문제가 원인은 상태를"), set())

    def test_조사처럼_끝나는_불용어는_떼기_전에_빠진다(self):
        # 먼저 떼면 "그대로" 가 "그대" 라는 엉뚱한 낱말로 남는다
        self.assertEqual(rt.stems("그대로"), set())

    def test_불용어는_색인_쪽에서도_빠진다(self):
        self.assertEqual(set(rt.build_lexicon([("문제 파티션", "확인 버퍼")])["post"]), {"파티션", "버퍼"})

    def test_하이픈으로_이은_영문은_한_낱말이고_한글은_쪼갠다(self):
        self.assertEqual(rt.stems("--dry-run 옵션"), {"dry-run", "옵션"})
        self.assertEqual(rt.stems("배포-스크립트"), {"배포", "스크립트"})

    def test_하이픈_영문_이름은_조사가_붙어도_쪼개지_않는다(self):
        for text in ("ego-browser로", "ego-browser에서는", "ego-browser"):
            self.assertEqual(rt.stems(text), {"ego-browser"}, text)

    def test_자모가_풀린_한글도_같은_낱말이다(self):
        text = "파티션을 삭제했는데 버퍼"
        nfd = unicodedata.normalize("NFD", text)
        self.assertNotEqual(nfd, text)
        self.assertEqual(rt.stems(nfd), {"파티션", "삭제", "버퍼"})
        self.assertTrue(score([("파티션 삭제", "")], nfd))
        self.assertTrue(score([(nfd, "")], "파티션"))


class TestLexicon(unittest.TestCase):
    def test_강한_글과_약한_글을_나눠_적고_겹치면_강한_쪽만_적는다(self):
        lex = rt.build_lexicon([("파티션", "파티션 버퍼"), ("버퍼", "")])
        self.assertEqual(lex["post"], {"버퍼": [[1], [0]], "파티션": [[0], []]})
        self.assertEqual((lex["v"], lex["n"]), (rt.LEX_VERSION, 2))

    def test_낱말은_정렬돼_있다(self):
        # 접두 짝은 이분 탐색으로 찾는다. 순서가 깨지면 겹침이 조용히 사라진다
        words = list(rt.build_lexicon([("하늘 가방 zebra apple 나무", "")])["post"])
        self.assertEqual(words, sorted(words))


class TestMatch(unittest.TestCase):
    def test_접두_짝은_어느_쪽이_길어도_맞고_정확_일치보다_가볍다(self):
        exact = weight(("스키마", ""), "스키마")
        for doc, q in (("스키마표", "스키마"), ("스키마", "스키마표")):
            self.assertGreater(weight((doc, ""), q), 0, (doc, q))
            self.assertLess(weight((doc, ""), q), exact, (doc, q))

    def test_꼬리가_두_글자를_넘으면_다른_낱말로_본다(self):
        for doc, q in (("스키마", "스키마가나"), ("스키마가나", "스키마")):
            self.assertGreater(weight((doc, ""), q, q), 0, (doc, q))
        for doc, q in (("스키마가나다", "스키마"), ("스키마", "스키마가나다")):
            self.assertEqual(weight((doc, ""), q, q), 0, (doc, q))

    def test_짧은_영문은_접두로_맞추지_않는다(self):
        self.assertEqual(weight(("gitea", ""), "git"), 0)
        self.assertEqual(weight(("git", ""), "gitea"), 0)
        self.assertGreater(weight(("tokens", ""), "token"), 0)

    def test_가운데나_끝만_같은_낱말은_맞지_않는다(self):
        self.assertEqual(score([("재스키마", "")], "스키마"), {})

    def test_본문은_제목보다_가볍고_본문_둘이_제목_하나를_못_이긴다(self):
        # 다른 낱말은 희소도가 같게 맞춘다 — 무게만 비교하려고
        got = score([("파티션", ""), ("", "버퍼 청크")], "파티션 버퍼 청크")
        self.assertGreater(got[0], got[1])
        self.assertGreater(got[1], 0)

    def test_드문_낱말이_흔한_낱말보다_무겁다(self):
        docs = [("파티션 공통", "")] + [("공통", "")] * 9
        got = score(docs, "파티션"), score(docs, "공통")
        self.assertGreater(got[0][0], got[1][0])

    def test_희소도에는_본문에_나온_횟수도_센다(self):
        rare, common = [("파티션", "")] + [("", "청크")] * 9, [("파티션", "")] + [("", "파티션")] * 9
        self.assertGreater(score(rare, "파티션")[0], score(common, "파티션")[0])

    def test_색인에_없는_질문_낱말은_접두_짝_중_가장_흔한_것으로_희소도를_매긴다(self):
        docs = [("스키마표", "")] + [("스키마선", "")] * 9
        hits, _ = rt.match(rt.build_lexicon(docs), "스키마")
        self.assertAlmostEqual(hits[0]["스키마"][0], math.log(1 + 10 / (1 + 9)))

    def test_질문_낱말_하나는_항목마다_가장_좋은_짝으로_한_번만_센다(self):
        docs = [("스키마표 스키마 스키마선", "스키마판"), ("스키마", "")]
        got = score(docs, "스키마")
        self.assertAlmostEqual(got[0], got[1])
        # 정확한 짝이 약한 글에만, 접두 짝이 강한 글에 있어도 더하지 않고 나은 쪽 하나만 쓴다
        self.assertAlmostEqual(weight(("스키마표", "스키마"), "스키마"),
                               max(weight(("스키마표", ""), "스키마"), weight(("", "스키마"), "스키마")))

    def test_질문에_같은_낱말이_여러_번_나와도_한_번이다(self):
        docs = [("파티션", "")]
        self.assertEqual(score(docs, "파티션 파티션을 파티션에서"), score(docs, "파티션"))

    def test_질문_낱말_수는_불용어를_뺀_종류_수다(self):
        _, n = rt.match(rt.build_lexicon([("파티션", "")]), "파티션 파티션을 버퍼 문제 확인")
        self.assertEqual(n, 2)

    def test_겹치지_않으면_비어_있다(self):
        self.assertEqual(score([("파티션", "버퍼")], "날씨 산책"), {})
        self.assertEqual(score([], "파티션"), {})


class TestIndexKey(unittest.TestCase):
    A, B = {"f": "raw/a.md", "t": "하나"}, {"f": "wiki/b.md", "a": "주장", "t": "둘"}

    def test_순서가_바뀌면_달라진다(self):
        self.assertNotEqual(rt.index_key([self.A, self.B]), rt.index_key([self.B, self.A]))

    def test_항목이_늘거나_경로나_앵커가_바뀌면_달라진다(self):
        base = rt.index_key([self.A, self.B])
        for other in ([self.A], [self.A, self.B, self.B], [dict(self.A, f="raw/c.md"), self.B],
                      [self.A, dict(self.B, a="다른 주장")], [self.A, {"f": "wiki/b.md"}]):
            self.assertNotEqual(rt.index_key(other), base, other)

    def test_번호와_무관한_값이_바뀌어도_같다(self):
        # 읽힘률·제목 표시는 번호를 옮기지 않는다. 여기에 민감하면 멀쩡한 역색인을 버린다
        self.assertEqual(rt.index_key([self.A, self.B]),
                         rt.index_key([dict(self.A, r=[3, 1]), dict(self.B, t="고친 제목")]))

    def test_앵커_없음과_빈_앵커는_같다(self):
        self.assertEqual(rt.index_key([self.A]), rt.index_key([dict(self.A, a="")]))


if __name__ == "__main__":
    unittest.main()
