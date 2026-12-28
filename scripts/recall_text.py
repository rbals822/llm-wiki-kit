"""
Role: 소환 색인 빌더(build-triggers.py)와 훅들이 같이 쓰는 규칙 — 낱말·역색인·겹침 계산, 증상 문구가 오류로 나온 자리인지 판정
Key Features: 한국어 조사·어미 정리(stems), 역색인 생성(build_lexicon), 희소도 가중 겹침(match), 문구 일치(symptom_match),
  되풀이돼서 빼 둔 문구(muted)
Dependencies: 표준 라이브러리만
Notes:
  - 두 곳에 규칙을 복제하면 한쪽만 고쳤을 때 겹침이 조용히 0 이 된다. 그래서 규칙은 여기 한 벌만 둔다.
  - 훅은 매 프롬프트마다 돈다. 항목 2천여 건을 그때 토큰화하면 수백 ms 라, 빌더가 역색인을 만들어 두고
    훅은 질문 낱말만 찾는다.
  - 역색인에는 낱말만 있고 문장은 없다. 주입되는 글은 지금처럼 제목과 경로뿐이다.
  - 역색인은 색인(triggers.json)과 다른 파일(recall-lex.json)에 둔다. 항목 번호가 들어 있어 노트 하나만 앞에 끼어도
    거의 전부 바뀌고, 커밋되는 파일에 두면 저장소가 판마다 수백 KB 씩 는다. 두 파일의 짝은 index_key 로 확인한다.
  - 증상 문구 쪽(파일 끝)은 실행 직후 훅(symptom_output.py)·실패 훅(symptom_failure.py)·재생 시험
    (symptom-replay.py)이 같이 쓴다. 훅은 문구가 출력에 있을 때만 이 파일을 불러온다.
  - 규칙을 바꾸면 LEX_VERSION 을 올리고 색인을 다시 빌드한다. 판이 다른 역색인은 훅이 쓰지 않는다.
"""
import bisect
import hashlib
import json
import math
import re
import unicodedata

LEX_VERSION = 2
LEX_NAME = "recall-lex.json"    # 색인과 같은 폴더에 둔다
WEAK = 0.4          # 본문 낱말의 무게. 제목·출처 제목(1.0)보다 낮다 — 본문에는 곁가지 낱말이 많다
NEAR = 0.5          # 접두 관계("기준"-"기준표")로만 맞은 낱말의 무게
NEAR_TAIL = 2       # 접두 관계로 볼 꼬리 길이. 더 길면 다른 낱말일 가능성이 크다

# 겹쳐도 관련성 신호가 아닌 낱말. 희소도 가중이 대부분을 낮추지만, 색인에서 우연히 드문 기능어는 못 거른다
STOP = {
    "사용", "경우", "문제", "방지", "확인", "필요", "발생", "원인", "대신", "이유",
    "가능", "실패", "적용", "설정", "결과", "동작", "처리", "기준", "방식", "상태",
    "the", "and", "for", "with", "not", "use", "via", "이거", "저거", "그거", "해줘",
    "으로", "에서", "에게", "보다", "부터", "까지", "하는", "하고", "하면", "하지", "해야",
    "한다", "했다", "된다", "되는", "있는", "없는", "있다", "없다", "않는", "않는다", "않고",
    "다른", "같은", "아니라", "아니다", "아니", "보는", "위해", "때문", "그리고", "하지만",
    "모든", "이후", "이전", "직접", "실제", "정도", "대한", "통해", "따라", "그대로", "먼저",
    "다시", "항상", "전부", "모두", "이미", "아직", "바로", "만큼", "이상", "이하", "각각",
    # 부탁하는 말과 영어 기능어. 노트에는 드물어서 희소도가 오히려 높게 매겨진다 — "보여줘" 하나가 7점 가까이 됐다
    "보여줘", "알려줘", "바꿔줘", "고쳐줘", "만들어줘", "찾아줘", "봐줘", "넣어줘", "빼줘", "써줘", "줘", "주세요",
    "해주세요", "싶어", "어떻게", "무엇", "뭐야", "그럼", "이제", "지금", "그냥", "조금",
    "in", "is", "it", "to", "of", "on", "at", "by", "or", "an", "as", "be", "if", "so", "we", "you", "do", "no",
    "are", "was", "were", "been", "has", "have", "had", "will", "can", "that", "this", "these", "those", "there",
    "from", "into", "but", "when", "then", "than", "what", "which", "who", "how", "why", "all", "any", "only",
    "its", "your", "our", "their", "they", "should", "would", "could", "does", "did", "also", "just", "please",
}
# 낱말 끝에서 떼는 조사와 '하다·되다' 활용. 질문과 색인 양쪽에 똑같이 적용하므로 조금 과하게 떼어도 짝은 맞는다
TAILS = sorted((
    "으로부터 에서부터 에서는 에서도 으로는 이라는 이라고 라는 라고 에서 으로 에게 까지 부터 처럼 보다 이나 마다 조차 "
    "밖에 이랑 하고 하는 하면 하게 하기 하려 해서 했더니 했는데 했어 했다 한다 하다 합니다 해줘 해야 하자 할지 할까 "
    "되는 되면 되게 됐는데 됐어 됐다 된다 되어 돼서 인데 인지 이고 이면 "
    "은 는 이 가 을 를 에 의 로 와 과 도 만 들 한 할 된 될 해 돼 고").split(), key=len, reverse=True)
HANGUL = re.compile(r"[가-힣]")
# 하이픈으로 이은 영문 이름. 뒤에 붙은 한글(조사)은 이름이 아니라서 따로 잡는다
ASCII_COMPOUND = re.compile(r"([0-9a-z.]+(?:-[0-9a-z.]+)+)[가-힣]*")


def stem(word):
    """조사·어미를 최대 두 겹 뗀다("작업실에서는" → "작업실"). 두 글자 미만으로는 줄이지 않는다."""
    if not HANGUL.search(word):
        return word
    for _ in range(2):
        tail = next((t for t in TAILS if word.endswith(t) and len(word) - len(t) >= 2), None)
        if tail is None:
            break
        word = word[:-len(tail)]
    return word


def stems(text):
    """글 → 낱말 집합. 하이픈으로 이은 영문(`--dry-run`)은 쪼개지 않는다 — 흔한 조각 둘이 근거 둘로 세어진다.

    조사가 붙어도(`ego-browser로`) 같다. 쪼개면 제품 이름의 조각이 이름과 다른 낱말로 세어져 이름만 말한 질문에도 주입된다.
    """
    out = set()
    # 맥에서 복사한 글은 자모가 풀려 있을 수 있다. 합치지 않으면 한글이 통째로 안 잡힌다
    for chunk in re.split(r"[^0-9a-z가-힣.\-]+", unicodedata.normalize("NFC", text).lower()):
        chunk = chunk.strip("-.")
        name = ASCII_COMPOUND.fullmatch(chunk)
        for w in [name.group(1)] if name else chunk.split("-"):
            w = w.strip(".")
            if len(w) >= 2 and w not in STOP:
                w = stem(w)
                if w not in STOP:
                    out.add(w)
    return out


def index_key(notes):
    """항목들의 정체와 순서를 대표하는 지문. 역색인의 번호가 이 배열의 번호인지 훅이 확인하는 데 쓴다."""
    ids = "\n".join(n["f"] + "#" + (n.get("a") or "") for n in notes)
    return hashlib.sha1(ids.encode("utf-8")).hexdigest()


def build_lexicon(docs):
    """[(강한 글, 약한 글)] → 역색인 {"v", "n", "post": {낱말: [강한 항목 번호들, 약한 항목 번호들]}}.

    강한 글은 제목과 인용한 원본 노트 제목, 약한 글은 그 주장 범위의 본문이다. 양쪽에 다 있으면 강한 쪽만 적는다.
    """
    post = {}
    for i, (strong, weak) in enumerate(docs):
        s = stems(strong)
        for w in s:
            post.setdefault(w, [[], []])[0].append(i)
        for w in stems(weak) - s:
            post.setdefault(w, [[], []])[1].append(i)
    return {"v": LEX_VERSION, "n": len(docs), "post": dict(sorted(post.items()))}


def _near(word, vocab):
    """vocab(정렬됨)에서 word 와 접두 관계인 낱말들. 짧은 쪽이 한글 2자·영문 4자 이상일 때만."""
    least = 2 if HANGUL.search(word) else 4
    out = []
    if len(word) >= least:
        k = bisect.bisect_right(vocab, word)
        while k < len(vocab) and vocab[k].startswith(word):
            if len(vocab[k]) - len(word) <= NEAR_TAIL:
                out.append(vocab[k])
            k += 1
    for n in range(max(least, len(word) - NEAR_TAIL), len(word)):
        k = bisect.bisect_left(vocab, word[:n])
        if k < len(vocab) and vocab[k] == word[:n]:
            out.append(word[:n])
    return out


def match(lex, text):
    """질문 → ({항목 번호: {질문 낱말: (희소도, 무게)}}, 질문 낱말 수).

    무게는 1.0(강한 글 정확) · WEAK(본문 정확) · 그 값의 NEAR 배(접두 관계). 한 질문 낱말은 항목마다 가장 좋은
    짝 하나로만 센다 — 안 그러면 "기준"·"기준표"·"기준선"이 다 있는 항목이 낱말 하나로 세 번 점수를 얻는다.
    """
    post, n = lex["post"], lex["n"]
    vocab = list(post)          # build_lexicon 이 정렬해 둔 순서
    words = stems(text)
    hits = {}
    for q in words:
        pairs = [(q, 1.0)] if q in post else []
        pairs += [(w, NEAR) for w in _near(q, vocab) if w not in words]
        # 희소도는 질문 낱말 기준. 색인에 없는 낱말이면 접두로 맞은 낱말 가운데 가장 흔한 것을 쓴다(과대평가 방지)
        df = [len(post[w][0]) + len(post[w][1]) for w, _ in (pairs[:1] if q in post else pairs)]
        if not df:
            continue
        idf = math.log(1 + n / (1 + max(df)))
        for w, k in pairs:
            for ids, field in zip(post[w], (1.0, WEAK)):
                for i in ids:
                    got = hits.setdefault(i, {})
                    if q not in got or got[q][1] < k * field:
                        got[q] = (idf, k * field)
    return hits, len(words)


# ── 증상 문구 일치 ──────────────────────────────────────────────────────────
# 도구 출력에 문구가 있다는 것만으로는 오류가 난 것인지 오류를 적어 둔 글을 읽은 것인지 모른다. 30일 기록에서
# `no matches found` 를 뺀 문구는 대부분이 위키·주석·대화 기록을 읽은 출력이었다. 그래서 **문구가 놓인 줄의
# 모양**으로 가른다. 명령 이름(cat·grep)으로는 가르지 않는다 — zsh 글롭 오류가 가장 많이 나는 명령이 바로 grep 이다.
SYMPTOM_HEAD = 6000     # 출력의 앞에서 보는 글자 수. 앞뒤 6천 자씩이면 30일 zsh 오류 1,361건 중 1,341건이 들어온다
SYMPTOM_TAIL = 6000
PREFIX_MAX = 160        # 오류 줄에서 문구 앞에 올 수 있는 글자 수. 더 길면 한 줄짜리 자료(JSON·대화 기록)다
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# 셸이 직접 낸 오류의 머리. 이 꼴이면 무엇을 읽는 명령이었든 셸의 오류다
SHELL_ERR = re.compile(r"(?:\(eval\)|zsh|bash|sh|/bin/(?:ba|z)?sh)(?::(?: line)? ?\d+)?: ")
# 글을 읽은 자리의 머리: 마크다운 글머리·인용·표·제목, 주석, diff, 줄 번호(`12:`·`12\t`), 센 수(`uniq -c` 의 `  12 `)
QUOTE_HEAD = re.compile(r"\s*(?:[-*+>|#]|//|/\*|<!--|\d+[:\t-](?!\d)|\d+ )")
# 소스 코드의 머리. `throw`·`raise` 는 넣지 않는다 — 스택을 찍을 때 그 줄이 오류의 일부로 같이 나온다
CODE_HEAD = re.compile(r"\s*(?:except|return|const|let|var|import|def|elif|assert|class|export|function|catch)\b")
# 스택을 함께 찍은 출력인가(파이썬·Node)
STACK = re.compile(r"Traceback \(most recent call last\)|\n\s+at .+:\d+:\d+")
# grep·rg 가 붙이는 `파일:줄:` 또는 `파일:` 머리. 컴파일러 오류(`a.py:12: error`)와 꼴이 같아 검색 명령일 때만 본다
GREP_HEAD = re.compile(r"\s*[^\s:]*[./][^\s:]*[:-](?:\d+[:-])?")
GREP_CMD = re.compile(r"(?:^|[\s|;&(`])(?:grep|egrep|rg|ag|ack)\s")
# JSON 응답에서 오류를 담는 칸(`"lastError"` 처럼 앞말이 붙어도 된다). 이 칸의 값이면 따옴표 안이라도 오류로 본다.
# 칸 이름에 따옴표가 없으면 응답이 아니라 자바스크립트 소스라서 뺀다
JSON_ERR = re.compile(r"""["'][A-Za-z_]*(?:err|error|errors|message|msg|reason|detail|details|stderr|title|description)["']\s*:\s*["'][^"']*$""", re.I)
# 예외 이름으로 시작하는 줄. 직접 만든 도구는 이 뒤에 한국어 설명을 붙인다(`ChromeError: 탭 안 오류: TypeError: …`)
EXC_HEAD = re.compile(r"\s*[\w.]*(?:Error|Exception): ")
# 대화 기록을 읽는 명령. 지난 출력이 줄 모양 그대로 다시 나와 모양으로는 못 가른다 → 셸이 직접 낸 오류만 믿는다.
# 위키 경로는 넣지 않는다: 위키 글은 아래의 모양 규칙으로 이미 걸러지고, 넣으면 그 폴더에서 난 진짜 오류를 놓친다
RECORD_SRC = re.compile(r"\.claude/projects(?!/[^/\s]+/memory/)|\.jsonl\b|\.recall\.log")
# 파일을 뒤지는 검색 명령과 그 검색어. 앞이 `|` 인 grep 은 다른 명령의 출력을 거르는 것이라(진짜 오류가 지나간다) 넣지 않는다
SEARCH = re.compile(r"""(?:^|[;&(\n])\s*(?:grep|egrep|rg|ag|ack)\s+(?:-\S+\s+)*("[^"]*"|'[^']*'|\S+)""")


def symptom_window(text):
    """출력에서 볼 부분만. 뒤쪽은 줄 중간에서 잘리므로 첫 줄바꿈까지 버린다 — 안 그러면 잘린 자리가 줄 첫머리로 보인다."""
    if len(text) <= SYMPTOM_HEAD + SYMPTOM_TAIL:
        return text
    tail = text[-SYMPTOM_TAIL:]
    return text[:SYMPTOM_HEAD] + "\n" + tail[tail.find("\n") + 1:]


def typed(cmd, phrase):
    """명령이 문구를 스스로 적었는가(`echo "문구"`) 또는 문구의 일부를 검색어로 썼는가. 그러면 출력의 문구는 오류가 아니라 그 글이다."""
    if phrase in cmd:
        return True
    low = phrase.lower()
    # 네 글자가 안 되는 검색어는 아무 문구에나 들어맞는다
    return any(len(w) >= 4 and w.lower() in low for m in SEARCH.finditer(cmd) for w in re.split(r"\\?\|", m.group(1).strip("\"'")))


def is_error_line(cmd, text, phrase):
    """phrase 가 오류로 찍혔는가. 인용·주석·소스·검색 결과·기록을 읽은 것, 명령이 스스로 적은 것이면 False.

    첫 자리로 정한다. 기록을 통째로 찍은 출력에는 뒤에 오류 모양 그대로인 줄이 섞이는데, 그 앞에 인용 표시가 먼저 나온다.
    예외는 스택이다 — 던진 소스 줄(`raise X("문구")`)이 먼저 찍히고 진짜 오류 줄(`X: 문구`)은 끝에 온다.
    """
    i = text.find(phrase)
    if i < 0:
        return False
    if _error_at(cmd, text, phrase, i):
        return True
    k = text.rfind(phrase)
    return (k > i and not RECORD_SRC.search(cmd) and not typed(cmd, phrase) and bool(EXC_HEAD.fullmatch(text[text.rfind("\n", 0, k) + 1:k]))
            and bool(STACK.search(text)))


def _error_at(cmd, text, phrase, i):
    """text 의 i 번째 글자에서 시작하는 phrase 가 오류 줄 모양의 자리에 있는가."""
    a = text.rfind("\n", 0, i) + 1
    pre = ANSI.sub("", text[a:i][-PREFIX_MAX - 1:]).lstrip("\r")
    mine = typed(cmd, phrase)
    if SHELL_ERR.fullmatch(pre):
        if not mine:
            return True
        # 문구를 적은 명령에서도 셸은 진짜 오류를 낼 수 있다(`grep "no matches" *.없음`). 그때는 문구 뒤의 말만 명령에 있고 줄 전체는 없다
        line = ANSI.sub("", text[a:].split("\n", 1)[0]).strip()
        rest = line[line.find(phrase) + len(phrase):].strip(": ")
        return bool(rest) and rest in cmd and line not in cmd
    if mine or len(pre) > PREFIX_MAX or RECORD_SRC.search(cmd):
        return False
    # ` | ` 는 표나 집계를 찍은 줄이다(`84 104 | GraphQL: …`)
    if " | " in pre or QUOTE_HEAD.match(pre) or CODE_HEAD.match(pre) or (GREP_CMD.search(cmd) and GREP_HEAD.match(pre)):
        return False
    # 한국어 문장 속의 외국어 오류 문구는 설명하는 글이다. 문구 자체가 한국어면 이 구분이 안 되므로 보지 않는다
    if not HANGUL.search(phrase):
        if HANGUL.search(pre) and not EXC_HEAD.match(pre):
            return False
        if re.match(r"[^\s가-힣]{0,2}\s?[가-힣]", text[i + len(phrase):i + len(phrase) + 4]):
            return False
    if JSON_ERR.search(pre):
        return True
    # 따옴표 안이면 코드의 문자열이거나 글 속 인용이다. 홑따옴표는 줄임말(can't)과 섞여 바로 앞일 때만 본다
    return not pre.endswith(tuple("`'\"「『“‘")) and pre.count('"') % 2 == 0 and pre.count("`") % 2 == 0


def symptom_match(items, cmd, text):
    """증상 목록과 출력 → 오류로 나온 항목들. 긴 문구가 먼저다(더 구체적이다). text 는 symptom_window 를 거친 글."""
    hit = [it for it in items if it["s"] in text and is_error_line(cmd, text, it["s"])]
    return sorted(hit, key=lambda it: -len(it["s"]))


def symptom_note(item):
    """띄울 글. 실행 직후 훅과 실패 훅이 같은 말을 하도록 여기 한 벌만 둔다."""
    return ("[LLM Wiki — 방금 출력에 나온 오류 문구가 적힌 과거 기록. 원인 판단 전에 확인]\n"
            f"- {item['t']}\n  └ {item['p']} (문구: {item['s']})")


def muted(path):
    """되풀이돼서 알리지 않는 문구들(symptom-mute.py 산출). 파일이 없거나 깨졌으면 아무것도 빼지 않는다."""
    try:
        with open(path, encoding="utf-8") as f:
            return {it["s"] for it in json.load(f)["items"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()
