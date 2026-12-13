"""Conservative filler-word and interrupted-stutter cleanup for live and final text."""

from __future__ import annotations

import re

_FILLER_WORDS = r"(?:uh+|um+|uhm+|erm+|ehm+|hmm+|hm+|mm+)"

# Parenthetical filler wrapped in commas: "we should, um, check" -> "we should check"
_PAREN_FILLER_RE = re.compile(
    rf",\s*({_FILLER_WORDS})\s*,",
    re.IGNORECASE,
)

# Standalone vocal hesitation fillers (English + Czech)
_FILLER_RE = re.compile(
    rf"(?:(?<=^)|(?<=[\s(\[\u2014–]))({_FILLER_WORDS})(?:[,.;:…]+)?(?=$|[\s)\].,;:!?])",
    re.IGNORECASE,
)

# Interrupted false-start word fragments ending in a trailing hyphen (e.g. "w- would", "tr- transcription").
# Never matches real compound words ("push-to-talk") or suspended hyphens before conjunctions
# ("pre- and post-processing", "Dvou- a tříleté").
_STUTTER_FRAGMENT_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\[]))[A-Za-zÀ-ž]{1,5}-(?=(?:$|\s)(?!\s*(?:and|or|to|a|i|nebo|či|až)\b))",
    re.IGNORECASE,
)

_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")
_DUP_COMMA_RE = re.compile(r",\s*,+")
_LEADING_PUNCT_RE = re.compile(r"^\s*[,;:]+\s*")
_SENTENCE_START_PUNCT_RE = re.compile(r"([.!?]\s+)[,;:]+\s*")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


def _is_all_caps_acronym(token: str) -> bool:
    return len(token) >= 2 and token.isupper()


def _replace_paren_filler(match: re.Match[str]) -> str:
    if _is_all_caps_acronym(match.group(1)):
        return match.group(0)
    return " "


def _replace_filler(match: re.Match[str]) -> str:
    if _is_all_caps_acronym(match.group(1)):
        return match.group(0)
    return ""


def clean_transcript(text: str, *, enabled: bool = True) -> str:
    """Remove hesitation fillers and cut-off stutter fragments while preserving real prose."""
    if not enabled or not text:
        return text.strip() if text else ""

    orig_starts_upper = bool(text.lstrip()) and text.lstrip()[0].isupper()
    cleaned = _PAREN_FILLER_RE.sub(_replace_paren_filler, text)
    cleaned = _FILLER_RE.sub(_replace_filler, cleaned)
    cleaned = _STUTTER_FRAGMENT_RE.sub("", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _DUP_COMMA_RE.sub(",", cleaned)
    cleaned = _SENTENCE_START_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _LEADING_PUNCT_RE.sub("", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()

    # Restore sentence-initial capitalization if a leading filler like "Uh, maybe" was stripped.
    if orig_starts_upper and cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned
