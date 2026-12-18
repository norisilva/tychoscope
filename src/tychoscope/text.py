"""Text from an observed repository, made fit to show.

Such text is data: a reason, a path or a message is shown, never followed.
Before it reaches a report it loses what could hide or disguise it.
"""

from __future__ import annotations

import unicodedata

CUT_MARK = "..."

# Unicode categories that never show as text: controls, format characters
# such as the ones that reverse the direction of text, private use and
# surrogates.
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs"})


def as_data(text: str, limit: int) -> str:
    """Return ``text`` fit to show: visible characters, single spaces, cut to ``limit``."""
    visible = "".join(
        " " if character.isspace() else character
        for character in text
        if character.isspace() or unicodedata.category(character) not in HIDDEN_CATEGORIES
    )
    single = " ".join(visible.split())
    if len(single) <= limit:
        return single
    return single[: limit - len(CUT_MARK)].rstrip() + CUT_MARK


def to_ascii(text: str) -> str:
    """Drop accents, and replace what has no plain letter with '?'."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(character for character in decomposed if not unicodedata.combining(character))
    return plain.encode("ascii", errors="replace").decode("ascii")
