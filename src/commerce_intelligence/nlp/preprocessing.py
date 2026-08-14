"""Brazilian Portuguese text normalisation for the review corpus.

Three choices here are specific to Portuguese and to this corpus, and each is
deliberate:

1. **Accents are stripped.** Real Olist comments are written on phones with
   inconsistent accentuation - ``pessimo``/``péssimo`` and ``nao``/``não`` are
   the same word to the customer and must be the same feature. Folding them
   costs a small amount of information (``e``/``é``) and buys a large reduction
   in vocabulary fragmentation.

2. **Negation words are never treated as stopwords, and their scope is marked.**
   ``recomendo`` and ``nao recomendo`` are opposites. A bag-of-words model that
   drops ``nao`` cannot tell them apart. Marking the following tokens as
   ``NEG_<token>`` gives the linear model a feature that carries the polarity
   flip, which is the cheapest fix that actually works at this model class.

3. **Stopwords are a hand-curated list, not a package default.** The lists
   shipped with general-purpose libraries remove negations and intensifiers,
   which is wrong for sentiment.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

# Negation cues. `mas` (but) is included as a scope *terminator*, not a cue.
NEGATION_CUES: frozenset[str] = frozenset(
    {"nao", "nunca", "nem", "jamais", "nada", "ninguem", "nenhum", "nenhuma", "sem"}
)

# Punctuation and conjunctions that end a negation's scope.
NEGATION_TERMINATORS: frozenset[str] = frozenset(
    {"mas", "porem", "contudo", "entretanto", "todavia"}
)

# Curated Brazilian Portuguese stopwords. Negation cues, intensifiers
# (`muito`, `demais`, `bastante`) and comparatives are intentionally absent -
# they carry sentiment strength in review text.
PORTUGUESE_STOPWORDS: frozenset[str] = (
    frozenset(
        {
            "a",
            "ao",
            "aos",
            "aquela",
            "aquelas",
            "aquele",
            "aqueles",
            "aquilo",
            "as",
            "ate",
            "com",
            "como",
            "da",
            "das",
            "de",
            "dela",
            "delas",
            "dele",
            "deles",
            "depois",
            "do",
            "dos",
            "e",
            "ela",
            "elas",
            "ele",
            "eles",
            "em",
            "entre",
            "era",
            "eram",
            "essa",
            "essas",
            "esse",
            "esses",
            "esta",
            "estas",
            "este",
            "estes",
            "eu",
            "foi",
            "fomos",
            "for",
            "foram",
            "isso",
            "isto",
            "ja",
            "la",
            "lhe",
            "lhes",
            "me",
            "mesmo",
            "meu",
            "meus",
            "minha",
            "minhas",
            "na",
            "nas",
            "no",
            "nos",
            "nossa",
            "nossas",
            "nosso",
            "nossos",
            "num",
            "numa",
            "o",
            "os",
            "ou",
            "para",
            "pela",
            "pelas",
            "pelo",
            "pelos",
            "por",
            "qual",
            "quando",
            "que",
            "quem",
            "se",
            "sem",
            "ser",
            "seu",
            "seus",
            "so",
            "sua",
            "suas",
            "tambem",
            "te",
            "tem",
            "tenho",
            "ter",
            "teu",
            "teus",
            "tu",
            "tua",
            "tuas",
            "um",
            "uma",
            "voce",
            "voces",
            "vos",
        }
    )
    - NEGATION_CUES
)

_NON_LETTER_RE = re.compile(r"[^a-z\s]+")
_WHITESPACE_RE = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    """Fold accented Latin characters onto their base letters."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalise(text: str) -> str:
    """Lowercase, de-accent and strip everything that is not a letter."""
    folded = strip_accents(text.lower())
    return _WHITESPACE_RE.sub(" ", _NON_LETTER_RE.sub(" ", folded)).strip()


def tokenise(text: str) -> list[str]:
    """Normalise and split into tokens."""
    normalised = normalise(text)
    return normalised.split() if normalised else []


def mark_negation_scope(tokens: Iterable[str], window: int = 3) -> list[str]:
    """Prefix up to ``window`` tokens after a negation cue with ``NEG_``.

    Scope ends early at an adversative conjunction, which in Portuguese reliably
    starts a new clause: in "nao gostei mas chegou rapido", `chegou` and `rapido`
    are outside the negation.
    """
    marked: list[str] = []
    remaining = 0
    for token in tokens:
        if token in NEGATION_CUES:
            marked.append(token)
            remaining = window
            continue
        if token in NEGATION_TERMINATORS:
            remaining = 0
            marked.append(token)
            continue
        if remaining > 0:
            marked.append(f"NEG_{token}")
            remaining -= 1
        else:
            marked.append(token)
    return marked


def preprocess(
    text: str | None,
    *,
    remove_stopwords: bool = True,
    negation_window: int = 3,
) -> str:
    """Full preprocessing pipeline, returning a space-joined token string.

    ``None`` and blank input return an empty string rather than raising: roughly
    58% of real Olist reviews have no comment, and the caller decides whether to
    drop or keep them.
    """
    if text is None:
        return ""
    tokens = tokenise(text)
    if negation_window > 0:
        tokens = mark_negation_scope(tokens, window=negation_window)
    if remove_stopwords:
        tokens = [
            t
            for t in tokens
            if t.replace("NEG_", "") not in PORTUGUESE_STOPWORDS and len(t.replace("NEG_", "")) > 1
        ]
    return " ".join(tokens)
