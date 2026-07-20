"""L1 filter — fast, no LLM. Runs in the L1 worker before the L2 queue.

Rules from `filters.yaml` (hot-reloaded):
- blacklist term match  -> reject
- min word count (media-aware) -> reject if too short
- whitelist term match  -> pass with priority=high (front of L2 queue)
- otherwise              -> pass with priority=normal

Matching is STEM-based (Snowball Russian): both the config terms and the post
text are stemmed, so "реклама" catches "рекламу"/"рекламе" and "санкции"
catches "санкций" without listing every inflected form. Matching stems (not
substrings) also avoids infix false positives: "пекин" does not match inside
"запекинский" because their stems differ. Multi-word terms match as a
contiguous stem sequence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import snowballstemmer

from ..config import FiltersConfig
from ..models import Priority

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_stemmer = snowballstemmer.stemmer("russian")


@dataclass(frozen=True)
class L1Decision:
    passed: bool
    priority: Priority
    reason: str


def _stem_tokens(text: str) -> list[str]:
    return [_stemmer.stemWord(w) for w in _WORD_RE.findall(text.lower())]


class _TermMatcher:
    """Compiled term list. Single-word terms checked via a stem set;
    multi-word terms via contiguous stem-sequence search.
    """

    def __init__(self, terms: list[str]) -> None:
        self._singles: dict[str, str] = {}          # stem -> original term
        self._phrases: list[tuple[tuple[str, ...], str]] = []
        for term in terms:
            t = term.strip()
            if not t:
                continue
            stems = tuple(_stem_tokens(t))
            if len(stems) == 1:
                self._singles[stems[0]] = t
            elif len(stems) > 1:
                self._phrases.append((stems, t))

    def find(self, text_stems: list[str]) -> str | None:
        """Return the matched original term, or None."""
        stem_set = set(text_stems)
        for stem, term in self._singles.items():
            if stem in stem_set:
                return term
        for seq, term in self._phrases:
            if _contains_subseq(text_stems, seq):
                return term
        return None


def _contains_subseq(haystack: list[str], needle: tuple[str, ...]) -> bool:
    n = len(needle)
    if n == 0 or n > len(haystack):
        return False
    first = needle[0]
    for i in range(len(haystack) - n + 1):
        if haystack[i] == first and tuple(haystack[i : i + n]) == needle:
            return True
    return False


class L1Filter:
    """Recompiled on config reload; call `reload` from the config watcher."""

    def __init__(self, cfg: FiltersConfig) -> None:
        self.reload(cfg)

    def reload(self, cfg: FiltersConfig) -> None:
        self._cfg = cfg
        self._blacklist = _TermMatcher(cfg.blacklist)
        self._whitelist = _TermMatcher(cfg.whitelist)

    @staticmethod
    def _word_count(text: str) -> int:
        return len(_WORD_RE.findall(text))

    def evaluate(self, text: str, *, has_media: bool) -> L1Decision:
        text_stems = _stem_tokens(text)

        hit = self._blacklist.find(text_stems)
        if hit is not None:
            return L1Decision(False, Priority.NORMAL, f"blacklist:{hit}")

        min_words = (
            self._cfg.min_words_with_media if has_media else self._cfg.min_words
        )
        if len(text_stems) < min_words:
            return L1Decision(False, Priority.NORMAL, f"too_short:<{min_words}")

        hit = self._whitelist.find(text_stems)
        if hit is not None:
            return L1Decision(True, Priority.HIGH, f"whitelist:{hit}")

        return L1Decision(True, Priority.NORMAL, "default_pass")
