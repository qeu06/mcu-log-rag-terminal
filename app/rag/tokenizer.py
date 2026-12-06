from __future__ import annotations

import re

_ASCII_IDENT_RE = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_for_fts(text: str) -> str:
    """
    Tokenize mixed Chinese/English/Register text into space-delimited FTS5 terms.

    Preserves full embedded identifiers (e.g. 'rcc_apb2enr', 'usart_sr_ore',
    '0x40021000'), emits underscore-split subtokens ('rcc', 'apb2enr', 'ore'),
    and generates CJK unigrams + bigrams so SQLite FTS5 matches Chinese phrases accurately.
    """
    tokens: list[str] = []
    for match in _ASCII_IDENT_RE.finditer(text):
        raw = match.group(0).lower()
        tokens.append(raw)
        if "_" in raw:
            parts = [p for p in raw.split("_") if p]
            if len(parts) > 1:
                tokens.extend(parts)

    for match in _CJK_RUN_RE.finditer(text):
        run = match.group(0)
        chars = list(run)
        tokens.extend(chars)
        for idx in range(len(chars) - 1):
            tokens.append(chars[idx] + chars[idx + 1])

    return " ".join(tokens)


def build_fts_match_query(query: str) -> str:
    """Build a safe OR-combined SQLite FTS5 MATCH expression from a user/fault query."""
    raw_terms = tokenize_for_fts(query).split()
    if not raw_terms:
        return ""
    seen: set[str] = set()
    unique_terms: list[str] = []
    # Prioritize longer ASCII identifiers and CJK bigrams first; avoid pure 1-char noise if rich terms exist
    non_single = [t for t in raw_terms if len(t) > 1 or t.isascii()]
    pool = non_single if non_single else raw_terms
    for term in pool:
        if term not in seen:
            seen.add(term)
            safe = term.replace('"', "")
            if safe:
                unique_terms.append(f'"{safe}"')
        if len(unique_terms) >= 32:
            break
    return " OR ".join(unique_terms)
