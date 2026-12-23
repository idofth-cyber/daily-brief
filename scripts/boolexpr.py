"""검색 조건식 (AND / OR / NOT / 괄호 / "구문") 파서.

문법 (대문자 연산자):
  현대건설 AND 수주            둘 다 포함 (AND는 생략 가능: `현대건설 수주`)
  현대건설 OR GS건설           하나라도 포함
  NOT 원전  또는  -원전        제외
  (재건축 OR 재개발) AND 조합   괄호로 묶기
  "부동산 PF"                  띄어쓰기 포함 구문 그대로
우선순위: NOT > AND > OR

용도
  - 검색 조건: 논리합 표준형(DNF)으로 펼쳐 구글뉴스 검색어 여러 개로 바꿈 (각각 검색 후 합침)
  - 제목 조건: 기사 제목에 직접 적용해 거름
"""
from __future__ import annotations

import re

MAX_QUERIES = 20
_TOKEN = re.compile(r'\s*(?:(\()|(\))|"([^"]*)"|(-?)([^\s()"]+))')


class ExprError(ValueError):
    pass


def tokenize(src: str) -> list[tuple[str, str]]:
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise ExprError(f"읽을 수 없는 부분: {src[pos:pos + 10]}")
        pos = m.end()
        lp, rp, quoted, dash, word = m.groups()
        if lp:
            toks.append(("(", "("))
        elif rp:
            toks.append((")", ")"))
        elif quoted is not None:
            if quoted.strip():
                toks.append(("TERM", quoted.strip()))
        else:
            if word in ("AND", "OR", "NOT") and not dash:
                toks.append((word, word))
            else:
                if dash:
                    toks.append(("NOT", "NOT"))
                toks.append(("TERM", word))
    return toks


def parse(src: str):
    """식 → 트리: ('term', s) | ('not', n) | ('and', [..]) | ('or', [..])"""
    toks = tokenize(src)
    if not toks:
        raise ExprError("조건이 비어 있습니다")
    pos = 0

    def peek():
        return toks[pos][0] if pos < len(toks) else None

    def take(kind):
        nonlocal pos
        if peek() != kind:
            got = toks[pos][1] if pos < len(toks) else "식의 끝"
            raise ExprError("괄호 ')'가 닫히지 않았습니다" if kind == ")" else f"'{kind}'가 필요한데 '{got}'가 있습니다")
        pos += 1
        return toks[pos - 1][1]

    def p_or():
        parts = [p_and()]
        while peek() == "OR":
            take("OR")
            parts.append(p_and())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def p_and():
        parts = [p_not()]
        while peek() in ("AND", "NOT", "TERM", "("):
            if peek() == "AND":
                take("AND")
            parts.append(p_not())
        return parts[0] if len(parts) == 1 else ("and", parts)

    def p_not():
        if peek() == "NOT":
            take("NOT")
            return ("not", p_not())
        return p_atom()

    def p_atom():
        k = peek()
        if k == "(":
            take("(")
            node = p_or()
            take(")")
            return node
        if k == "TERM":
            return ("term", take("TERM"))
        raise ExprError(f"'{toks[pos][1] if pos < len(toks) else '끝'}' 앞에 검색어가 필요합니다")

    tree = p_or()
    if pos != len(toks):
        raise ExprError(f"괄호가 맞지 않거나 남는 부분이 있습니다: {toks[pos][1]}")
    return tree


_PUNCT = re.compile(r"[^0-9a-zA-Z가-힣\s]")


def normalize(text: str) -> str:
    """따옴표('’"“…)·쉼표·괄호 등 문장부호를 공백으로 바꾸고 공백을 하나로 정리"""
    return " ".join(_PUNCT.sub(" ", text).lower().split())


def evaluate(tree, text: str) -> bool:
    t = " " + normalize(text) + " "
    tight = t.replace(" ", "")

    def ev(n):
        k = n[0]
        if k == "term":
            term = normalize(n[1])
            # 띄어쓰기가 달라도 잡히도록 공백 없앤 형태도 비교 ("상 수상" ↔ "상수상", "OO상' 수상")
            return bool(term) and (term in t or term.replace(" ", "") in tight)
        if k == "not":
            return not ev(n[1])
        if k == "and":
            return all(ev(c) for c in n[1])
        return any(ev(c) for c in n[1])

    return ev(tree)


def to_dnf(tree) -> list[list[tuple[str, bool]]]:
    """[[(검색어, 부정여부), ...], ...]  = OR( AND(리터럴...) )"""

    def nnf(n, neg=False):
        k = n[0]
        if k == "term":
            return ("lit", n[1], neg)
        if k == "not":
            return nnf(n[1], not neg)
        kids = [nnf(c, neg) for c in n[1]]
        flip = {"and": "or", "or": "and"}[k] if neg else k
        return (flip, kids)

    def dnf(n):
        if n[0] == "lit":
            return [[(n[1], n[2])]]
        if n[0] == "or":
            out = []
            for c in n[1]:
                out += dnf(c)
            return out
        out = [[]]
        for c in n[1]:
            out = [a + b for a in out for b in dnf(c)]
            if len(out) > MAX_QUERIES * 4:
                raise ExprError("조건 조합이 너무 많습니다. 괄호 안 OR를 줄여 주세요")
        return out

    clauses, seen = [], set()
    for cl in dnf(nnf(tree)):
        uniq = tuple(dict.fromkeys(cl))
        if uniq not in seen:
            seen.add(uniq)
            clauses.append(list(uniq))
    return clauses


def _q(term: str) -> str:
    return f'"{term}"' if re.search(r"\s", term) else term


def to_google_queries(src: str) -> list[str]:
    clauses = to_dnf(parse(src))
    out = []
    for cl in clauses:
        pos = [_q(t) for t, n in cl if not n]
        if not pos:
            raise ExprError("NOT만 있는 묶음은 검색할 수 없습니다 (포함할 검색어가 하나 이상 필요)")
        out.append(" ".join(pos + [f"-{_q(t)}" for t, n in cl if n]))
    if len(out) > MAX_QUERIES:
        raise ExprError(f"검색어가 {len(out)}개로 펼쳐집니다 (최대 {MAX_QUERIES})")
    return out


def positive_groups(src: str) -> list[list[str]]:
    """제목 매칭 가산점용: 각 묶음의 포함 검색어 목록"""
    return [[t.lower() for t, n in cl if not n] for cl in to_dnf(parse(src))]


if __name__ == "__main__":
    import sys
    for e in sys.argv[1:]:
        print(e, "→", to_google_queries(e))
