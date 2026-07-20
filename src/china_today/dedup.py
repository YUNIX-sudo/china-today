"""Deduplication: exact hash for copy-paste, SimHash for near-copies.

- `content_hash`: SHA-256 of normalized text. Catches verbatim reposts.
- `simhash`: 64-bit SimHash over CHARACTER 4-gram shingles. Catches
  near-duplicate copies of the same post across channels — the usual case is
  identical text plus an added emoji, "Источник:" line, or a couple of edited
  words. Char n-grams are far more robust to such small edits than word
  shingles (measured: near-copy ~9-11 bits, genuine rewrite ~22, unrelated
  ~32, so a threshold near 12 separates cleanly).

  NOTE: this does NOT catch true semantic paraphrases (same news, fully
  reworded) — those land as far apart as unrelated text. Real paraphrase
  dedup needs sentence embeddings (roadmap step 5, optional).

The DB layer stores both; the near-duplicate check scans a recent time window
and compares Hamming distance <= HAMMING_THRESHOLD.
"""

from __future__ import annotations

import hashlib
import re

HAMMING_THRESHOLD = 12  # <=12 differing bits of 64 => near-duplicate copy
_HASH_BITS = 64
_SHINGLE_K = 4          # character n-gram size
_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace.

    Deliberately aggressive so trivial formatting differences (emoji,
    trailing links, casing) do not defeat the exact hash.
    """
    text = text.lower()
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def _shingles(text: str, k: int = _SHINGLE_K) -> list[str]:
    """Character k-gram shingles over normalized text."""
    norm = normalize(text)
    if len(norm) < k:
        return [norm] if norm else []
    return [norm[i : i + k] for i in range(len(norm) - k + 1)]


def simhash(text: str) -> int:
    """64-bit SimHash over character 4-gram shingles. Empty text -> 0."""
    shingles = _shingles(text)
    if not shingles:
        return 0
    vector = [0] * _HASH_BITS
    for shingle in shingles:
        h = int.from_bytes(
            hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest(),
            "big",
        )
        for bit in range(_HASH_BITS):
            if h >> bit & 1:
                vector[bit] += 1
            else:
                vector[bit] -= 1
    result = 0
    for bit in range(_HASH_BITS):
        if vector[bit] > 0:
            result |= 1 << bit
    return result


def to_signed64(value: int) -> int:
    """Map an unsigned 64-bit SimHash to signed range for Postgres BIGINT."""
    value &= (1 << _HASH_BITS) - 1
    return value - (1 << _HASH_BITS) if value >= 1 << (_HASH_BITS - 1) else value


def from_signed64(value: int) -> int:
    """Inverse of `to_signed64` — back to unsigned for Hamming comparisons."""
    return value + (1 << _HASH_BITS) if value < 0 else value


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & ((1 << _HASH_BITS) - 1)).bit_count()


def is_near_duplicate(a: int, b: int, threshold: int = HAMMING_THRESHOLD) -> bool:
    return hamming(a, b) <= threshold
