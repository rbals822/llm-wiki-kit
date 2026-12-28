"""
Role: 노트에 남기면 안 되는 글(비밀값·연락처·개인의 건강과 돈)을 가리는 규칙. 저장 훅과 밤 읽기가 함께 쓴다
Key Features: private_reason(남기면 안 되는 까닭), mask(가리기)
Dependencies: 표준 라이브러리만
Notes:
  - 모양으로만 가린다. 이름이나 회사 수치처럼 모양이 없는 것은 잡지 못한다.
"""
import re

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:sk|pk|rk)[-_](?:ant-|live_|test_|proj-)?[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"
    r"|\bxox[abprs]-[\w-]{10,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[\w-]{30,}|\bya29\.[\w-]{20,}|\bGOCSPX-[\w-]{10,}"
    r"|\beyJ[\w-]{10,}\.[\w-]{10,}(?:\.[\w-]+)?|\bBearer\s+[\w.~+/-]{20,}=*"
    r"|(?i:(?:api[_-]?key|access[_-]?key|token|secret|passw(?:or)?d|비밀번호|암호)[\"']?\s*[:=]\s*[\"']?)(?=[^\s\"',]*\d)[^\s\"',<>{}()$]{8,}"
    r"|(?<![\w/+-])(?=[A-Za-z0-9+/_]*\d)(?=[A-Za-z0-9+/_]*[a-z])(?=[A-Za-z0-9+/_]*[A-Z])[A-Za-z0-9+/_]{40,}={0,2}(?![\w/+-])")
CONTACT = re.compile(
    r"[\w.+-]+@(?!example\.|localhost)[\w-]+(?:\.[\w-]+)+"
    r"|(?<!\d)01[016789][-. ]?\d{3,4}[-. ]?\d{4}(?!\d)|(?<!\d)0\d{1,2}-\d{3,4}-\d{4}(?!\d)"
    r"|(?<!\d)\d{6}-[1-4]\d{6}(?!\d)|(?<!\d)\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{4}(?!\d)")
# 사람의 건강과 돈. "건강" 같은 낱말은 업무에도 나와서 개인 이야기에서만 쓰는 말로 좁힌다
PERSONAL = re.compile(r"연봉|급여|월급|상여금|퇴직금|인사 ?평가|고과|계좌 ?번호|통장|대출 ?잔액|생활비|혼인신고|병력|처방전|복용|진단서|우울증|임신|수술을? 받")


def private_reason(text):
    """저장하면 안 되는 까닭. 없으면 빈 글."""
    for name, pattern in (("secret", SECRET), ("contact", CONTACT), ("personal", PERSONAL)):
        if pattern.search(text):
            return name
    return ""


def mask(text):
    """대화를 넘기기 전에 비밀값과 연락처를 가린다. 가린 자리는 근거 대조에서도 어긋난다."""
    return CONTACT.sub("(가림)", SECRET.sub("(가림)", text))
