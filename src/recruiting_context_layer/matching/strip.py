"""Identity stripping: names, pronouns and photos never reach the embedding model.

``strip_identity`` is applied to every piece of text before it is embedded for matching (candidate
profiles and their evidence). It removes:

- the names it is given (full names and each name part, with possessives) and nicknames;
- gendered and third-person pronouns, and honorifics (Mr, Ms, Mrs, Mx, Dr);
- greeting and sign-off lines, which carry the sender's and recipient's names;
- photo references (image links, markdown images, "headshot", "profile photo", "[photo]");
- contact identifiers that embed names: email addresses, phone numbers, profile URLs.

It is rule based and deterministic. A misspelled variant of a name that was not passed in cannot be
caught by rules, so callers pass every name variant the identity step knows (the resolved person's
display name, legal name, nickname, and the firm staff names).
"""
from __future__ import annotations

import re
from collections.abc import Iterable

PRONOUNS = (
    "he", "him", "his", "himself", "she", "her", "hers", "herself", "they", "them", "their", "theirs",
    "themself", "themselves", "mr", "mrs", "ms", "miss", "mx", "dr",
)
_PRONOUN_RE = re.compile(r"\b(?:" + "|".join(PRONOUNS) + r")\b\.?", re.IGNORECASE)

_PHOTO_PATTERNS = [
    re.compile(r"!\[[^\]]*\]\([^)]*\)"),                                        # markdown image
    re.compile(r"<img\b[^>]*>", re.IGNORECASE),                                 # html image
    re.compile(r"https?://\S+\.(?:png|jpe?g|gif|webp|bmp|heic)(?:\?\S*)?", re.IGNORECASE),
    re.compile(r"\[(?:photo|picture|image|headshot|avatar)[^\]]*\]", re.IGNORECASE),
    re.compile(r"\b(?:profile|headshot|passport|id)\s+(?:photo|picture|image|pic)s?\b", re.IGNORECASE),
    re.compile(r"\b(?:headshot|selfie|photograph|photo|avatar)s?\b", re.IGNORECASE),
]
_IDENTIFIERS = [
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                                # email
    re.compile(r"https?://(?:www\.)?linkedin\.com/\S*", re.IGNORECASE),         # profile url
    re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d"),                                # phone number
]
_GREETING = re.compile(r"^[ \t]*(?:hi|hello|dear|hey)\b[^\n]*$", re.IGNORECASE | re.MULTILINE)
_SIGNOFF = re.compile(
    r"^[ \t]*(?:best|best regards|regards|kind regards|thanks|thank you|cheers|sincerely|talk soon)[,.!]?[ \t]*\n"
    r"[ \t]*[^\n]{0,60}$", re.IGNORECASE | re.MULTILINE)


def _name_patterns(names: Iterable[str]) -> list[re.Pattern[str]]:
    parts: set[str] = set()
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        parts.add(name)
        parts.update(p for p in re.split(r"[\s,]+", name) if len(p) >= 2)
    # longest first so "Zara Caldwell" goes before "Zara"
    return [re.compile(r"(?<![\w])" + re.escape(p) + r"(?:'s|’s)?(?![\w])", re.IGNORECASE)
            for p in sorted(parts, key=len, reverse=True)]


def strip_identity(text: str, names: Iterable[str] = ()) -> str:
    """Return ``text`` with names, pronouns, photo references and name-bearing identifiers removed."""
    out = text
    for pat in _PHOTO_PATTERNS[:4]:
        out = pat.sub(" ", out)
    for pat in _IDENTIFIERS:
        out = pat.sub(" ", out)
    out = _GREETING.sub("", out)
    out = _SIGNOFF.sub("", out)
    for pat in _name_patterns(names):
        out = pat.sub(" ", out)
    for pat in _PHOTO_PATTERNS[4:]:
        out = pat.sub(" ", out)
    out = _PRONOUN_RE.sub(" ", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" ?\n ?", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()
