"""Dependency-free Korean and technical term tokenization for knowledge search."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_WORDS = re.compile(r"[가-힣]+|[a-z0-9]+(?:[_.:/-]+[a-z0-9]+)*")
_TECH_SEPARATORS = re.compile(r"[_.:/-]+")
_SAFE_QUERY_LEXEME = re.compile(r"[가-힣]+|[a-z0-9]+(?:[._/-]+[a-z0-9]+)*")
_SUFFIXES = (
    "으로부터",
    "에서는",
    "으로는",
    "에게서",
    "입니다",
    "습니다",
    "합니다",
    "하는",
    "되는",
    "했다",
    "한다",
    "에서",
    "으로",
    "부터",
    "까지",
    "처럼",
    "보다",
    "라고",
    "하고",
    "에게",
    "한테",
    "로서",
    "로써",
    "을",
    "를",
    "은",
    "는",
    "이",
    "가",
    "의",
    "에",
    "로",
    "와",
    "과",
    "도",
    "만",
)


@dataclass(frozen=True, slots=True)
class TokenizeConfig:
    min_stem_hangul_len: int = 1
    compound_ngram_min_len: int = 3
    max_query_terms: int = 24


@dataclass(frozen=True, slots=True)
class TokenizedDocument:
    normalized_text: str
    title_lexemes: tuple[str, ...]
    body_lexemes: tuple[str, ...]
    tag_lexemes: tuple[str, ...]
    weighted_fts_input: dict[Literal["A", "B", "C"], str]


@dataclass(frozen=True, slots=True)
class TokenizedQuery:
    primary_stems: tuple[str, ...]
    compound_bigrams: dict[str, tuple[str, ...]]
    all_lexemes: tuple[str, ...]
    tsquery_expr: str


@dataclass(frozen=True, slots=True)
class _Word:
    stem: str
    aliases: tuple[str, ...] = ()
    bigrams: tuple[str, ...] = ()


class KoreanAwareTokenizer:
    def __init__(self, config: TokenizeConfig = TokenizeConfig()) -> None:
        self.config = config

    def normalize(self, text: str) -> str:
        return " ".join(
            unicodedata.normalize("NFC", text).translate(_ASCII_LOWER).split()
        )

    def _stem(self, word: str) -> str:
        if len(word) <= 1:
            return word
        for suffix in _SUFFIXES:
            if word.endswith(suffix):
                stem = word[: -len(suffix)]
                if len(stem) >= max(1, self.config.min_stem_hangul_len):
                    return stem
                break
        return word

    def _words(self, normalized_text: str) -> Iterator[_Word]:
        for match in _WORDS.finditer(normalized_text):
            word = match.group()
            if "가" <= word[0] <= "힣":
                stem = self._stem(word)
                aliases = (word,) if len(word) == 2 and stem != word else ()
                bigrams = ()
                if len(stem) >= max(3, self.config.compound_ngram_min_len):
                    bigrams = tuple(
                        dict.fromkeys(
                            stem[index : index + 2] for index in range(len(stem) - 1)
                        )
                    )
                yield _Word(stem, aliases, bigrams)
            else:
                segments = _TECH_SEPARATORS.split(word)
                yield _Word(word, tuple(segments) if len(segments) > 1 else ())

    def tokenize(self, text: str) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                lexeme
                for word in self._words(self.normalize(text))
                for lexeme in (word.stem, *word.aliases, *word.bigrams)
            )
        )

    def tokenize_document(
        self, title: str, body: str, tags: Sequence[str] = ()
    ) -> TokenizedDocument:
        title_lexemes = self.tokenize(title)
        body_lexemes = self.tokenize(body)
        tag_lexemes = self.tokenize(" ".join(tags))
        return TokenizedDocument(
            normalized_text=self.normalize(" ".join((title, body, *tags))),
            title_lexemes=title_lexemes,
            body_lexemes=body_lexemes,
            tag_lexemes=tag_lexemes,
            weighted_fts_input={
                "A": " ".join(title_lexemes),
                "B": " ".join(tag_lexemes),
                "C": " ".join(body_lexemes),
            },
        )

    def parse_query(self, query: str) -> TokenizedQuery:
        words: dict[str, tuple[str, ...]] = {}
        for word in self._words(self.normalize(query)):
            words.setdefault(word.stem, word.bigrams)
            for alias in word.aliases:
                words.setdefault(alias, ())
            if len(words) >= self.config.max_query_terms:
                break

        primary_stems = tuple(words)[: max(0, self.config.max_query_terms)]
        compound_bigrams = {stem: words[stem] for stem in primary_stems if words[stem]}
        clauses = []
        all_lexemes: dict[str, None] = {}
        for stem in primary_stems:
            bigrams = compound_bigrams.get(stem, ())
            all_lexemes.update(dict.fromkeys((stem, *bigrams)))
            # A colon introduces a tsquery modifier, so search for the indexed
            # segments together when the original technical token contains one.
            if ":" in stem:
                segments = tuple(dict.fromkeys(_TECH_SEPARATORS.split(stem)))
                all_lexemes.update(dict.fromkeys(segments))
                clauses.append(f"({' & '.join(segments)})")
            elif _SAFE_QUERY_LEXEME.fullmatch(stem):
                clause = f"({stem} | ({' & '.join(bigrams)}))" if bigrams else stem
                clauses.append(clause)

        return TokenizedQuery(
            primary_stems, compound_bigrams, tuple(all_lexemes), " | ".join(clauses)
        )

    def build_simple_tsquery(self, query: str) -> str:
        return self.parse_query(query).tsquery_expr

    def score_in_memory(self, query: TokenizedQuery, doc: TokenizedDocument) -> float:
        """Score unique query terms by coverage, with title and tags weighted higher."""
        fields = (
            (set(doc.title_lexemes), 3.0),
            (set(doc.tag_lexemes), 2.0),
            (set(doc.body_lexemes), 1.0),
        )
        score = 0.0
        for stem in query.primary_stems:
            bigrams = query.compound_bigrams.get(stem, ())
            segments = _TECH_SEPARATORS.split(stem) if ":" in stem else bigrams
            for lexemes, weight in fields:
                if stem in lexemes or (segments and lexemes.issuperset(segments)):
                    score += weight
        return score
