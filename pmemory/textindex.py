from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable


_EN_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for", "from",
    "had", "has", "have", "he", "her", "his", "how", "i", "in", "is", "it", "its", "me",
    "my", "of", "on", "or", "our", "she", "that", "the", "their", "them", "there", "they",
    "this", "to", "was", "we", "were", "what", "when", "where", "which", "who", "why",
    "will", "with", "you", "your",
}

_QUESTION_BIGRAMS = {
    "什么", "怎么", "如何", "是否", "哪些", "哪个", "这个", "那个", "可以", "能否", "请问",
    "一下", "我们", "我的", "你的", "的是", "是不", "不是", "有无", "多少", "几时", "为什",
}


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def _segments(text: str) -> list[tuple[str, str]]:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    result: list[tuple[str, str]] = []
    kind: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        nonlocal kind, buffer
        if buffer:
            result.append((kind or "word", "".join(buffer)))
            buffer = []
        kind = None

    for char in normalized:
        if _is_cjk(char):
            current = "cjk"
        elif char.isalnum():
            current = "word"
        else:
            flush()
            continue
        if kind is not None and kind != current:
            flush()
        kind = current
        buffer.append(char)
    flush()
    return result


def index_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for kind, segment in _segments(text):
        if kind == "cjk":
            tokens.extend(segment)
            tokens.extend(segment[index : index + 2] for index in range(len(segment) - 1))
        else:
            tokens.append(segment)
    return list(dict.fromkeys(tokens))


def flatten_text(value: Any) -> Iterable[str]:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        if value.strip():
            yield value
        return
    if isinstance(value, (int, float)):
        yield str(value)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.strip():
                yield key
            yield from flatten_text(item)
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            yield from flatten_text(item)


def build_index_text(*parts: Any) -> str:
    tokens: list[str] = []
    for part in parts:
        for text in flatten_text(part):
            tokens.extend(index_tokens(text))
    return " ".join(dict.fromkeys(tokens))


def query_units(query: str) -> list[tuple[str, str]]:
    units: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kind, segment in _segments(query):
        candidates: list[str] = []
        if kind == "cjk":
            if len(segment) == 1:
                candidates.append(segment)
            else:
                candidates.extend(segment[index : index + 2] for index in range(len(segment) - 1))
        elif segment not in _EN_STOPWORDS and len(segment) >= 1:
            candidates.append(segment)
        for candidate in candidates:
            if candidate not in seen:
                seen.add(candidate)
                units.append((kind, candidate))
    return units


def fts_all_terms(query: str) -> tuple[str | None, list[tuple[str, str]]]:
    clauses: list[str] = []
    units: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kind, segment in _segments(query):
        if kind == "cjk":
            local = [segment] if len(segment) == 1 else [segment[index : index + 2] for index in range(len(segment) - 1)]
            for token in local:
                if token not in seen:
                    seen.add(token)
                    units.append((kind, token))
                    clauses.append(token)
        elif segment not in _EN_STOPWORDS and segment not in seen:
            seen.add(segment)
            units.append((kind, segment))
            clauses.append(f"{segment}*" if len(segment) >= 2 else segment)
    if not clauses:
        return None, []
    expression = "(" + " AND ".join(clauses) + ")" if len(clauses) > 1 else clauses[0]
    return expression, units


def fts_any_term(query: str) -> tuple[str | None, list[tuple[str, str]]]:
    all_units = query_units(query)
    informative = [
        (kind, token)
        for kind, token in all_units
        if not (kind == "cjk" and token in _QUESTION_BIGRAMS and len(all_units) > 2)
    ]
    selected = informative or all_units
    clauses: list[str] = []
    for kind, token in selected[:48]:
        clauses.append(f"{token}*" if kind == "word" and len(token) >= 2 else token)
    if not clauses:
        return None, []
    expression = "(" + " OR ".join(dict.fromkeys(clauses)) + ")"
    return expression, selected


def normalize_value(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def normalize_tag(tag: str) -> str:
    return re.sub(r"\s+", "-", unicodedata.normalize("NFKC", tag).strip().casefold())


def excerpt(text: str, limit: int = 240) -> str:
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def canonical_json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
