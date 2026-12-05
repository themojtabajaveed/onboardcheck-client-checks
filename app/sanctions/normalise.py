"""Name normalisation for screening.

Steps: reorder "SURNAME, Forenames", fold accents and case, drop punctuation,
drop leading titles and trailing honours (people) or trailing legal-form words
(organisations). The aim is that cosmetic differences never decide a match.
"""

import re
import unicodedata

# Letters NFKD does not split into base + accent.
_SPECIAL = str.maketrans(
    {
        "ß": "ss", "ẞ": "ss", "æ": "ae", "Æ": "ae", "ø": "o", "Ø": "o", "œ": "oe", "Œ": "oe",
        "đ": "d", "Đ": "d", "ð": "d", "Ð": "d", "þ": "th", "Þ": "th", "ł": "l", "Ł": "l",
        "ı": "i", "ħ": "h", "Ħ": "h",
    }
)  # fmt: skip

TITLES = {
    "mr", "mrs", "ms", "miss", "mx", "master", "dr", "doctor", "prof", "professor",
    "sir", "dame", "lord", "lady", "rev", "revd", "reverend", "hon", "honourable",
    "rt", "right", "the", "baron", "baroness", "viscount", "earl", "count", "countess",
    "sheikh", "shaikh", "general", "gen", "colonel", "col", "captain", "capt", "major",
}  # fmt: skip

HONOURS = {
    "obe", "mbe", "cbe", "kbe", "dbe", "cb", "kc", "qc", "frs", "phd", "jr", "jnr", "sr", "snr",
    "ii", "iii", "esq",
}  # fmt: skip

LEGAL_SUFFIXES = {
    "limited", "ltd", "plc", "llp", "lp", "llc", "inc", "incorporated", "corp", "corporation",
    "co", "company", "gmbh", "ag", "sa", "sarl", "srl", "spa", "bv", "nv", "oy", "ab", "as",
    "ooo", "oao", "zao", "ao", "pao", "pjsc", "ojsc", "cjsc", "jsc", "fze", "fzco", "fzc",
    "fzllc", "dmcc", "pte", "pty", "sdn", "bhd", "cic", "cio", "uk",
}  # fmt: skip

_DOTS = re.compile(r"(?<=\w)\.(?=\w)|(?<=\b\w)\.")
_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def fold(text: str) -> str:
    """Lower-case and strip accents: 'Józef Wrzątek' -> 'jozef wrzatek'."""
    text = text.translate(_SPECIAL)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.casefold()


def is_latin(text: str) -> bool:
    """True if every letter folds to ASCII (Cyrillic, Arabic etc. do not)."""
    return all(ord(ch) < 128 for ch in fold(text) if ch.isalpha())


def reorder_surname_first(name: str) -> str:
    """Companies House lists officers as 'SURNAME, Forenames'. Put forenames first."""
    if name.count(",") == 1:
        surname, forenames = (part.strip() for part in name.split(","))
        if surname and forenames:
            return f"{forenames} {surname}"
    return name


def normalise(name: str, is_individual: bool) -> str:
    if is_individual:
        name = reorder_surname_first(name)
    text = fold(name)
    text = text.replace("&", " and ")
    text = text.replace("'", "").replace("’", "").replace("`", "")
    text = _DOTS.sub("", text)  # P.L.C. -> plc, J.P. -> jp
    text = _NON_WORD.sub(" ", text).replace("_", " ")
    tokens = _SPACES.sub(" ", text).strip().split(" ")
    tokens = [t for t in tokens if t]
    if is_individual:
        while tokens and tokens[0] in TITLES:
            tokens.pop(0)
        while tokens and tokens[-1] in HONOURS:
            tokens.pop()
    else:
        while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
            tokens.pop()
        if len(tokens) > 1 and tokens[0] == "the":
            tokens.pop(0)
    return " ".join(tokens)
