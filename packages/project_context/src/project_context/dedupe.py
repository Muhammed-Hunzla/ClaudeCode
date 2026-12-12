"""Normalised content keys and near-duplicate similarity for memory records (spec §5.1)."""

import hashlib
import re
import unicodedata

from .secret_guard import entropy

FUZZY_THRESHOLD = 0.9
FUZZY_MIN_CHARS = 6
FUZZY_MIN_ENTROPY = 2.5
_SPACE = re.compile(r"\s+")
_EDGE_PUNCTUATION = " \t\n.,;:!?'\"`()[]{}<>-_*#"


def normalise(text: str) -> str:
    """NFKC-fold, casefold, collapse whitespace and trim punctuation from both ends."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _SPACE.sub(" ", folded).strip(_EDGE_PUNCTUATION)


def content_key(kind: str, text: str, subject_key: str | None = None) -> str:
    """SHA-256 of kind, subject and normalised text: the store-wide duplicate key."""
    material = f"{kind}\n{subject_key or ''}\n{normalise(text)}"
    return hashlib.sha256(material.encode(errors="surrogatepass")).hexdigest()


def trigrams(text: str) -> frozenset[str]:
    value = normalise(text)
    return frozenset(value[i : i + 3] for i in range(max(len(value) - 2, 0)))


def similarity(a: str, b: str) -> float:
    """Character-3-gram Jaccard similarity of the normalised texts."""
    left, right = trigrams(a), trigrams(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
_DIGITS = re.compile(r"\d+")
# Conservative: any doubt keeps two near-identical texts apart (spec §5.1, Task 22 review C1).
NEGATIONS = frozenset({"not", "no", "never", "none", "nor", "cannot", "without"})
# Apostrophe-less spellings of the n't contractions, which the word pattern cannot see.
_BARE_CONTRACTIONS = frozenset(
    {
        "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "werent", "wont", "wouldnt",
        "shouldnt", "mustnt", "cant", "couldnt", "hasnt", "havent", "hadnt", "neednt",
    }
)  # fmt: skip
NEGATING_PREFIXES = ("un", "in", "im", "il", "ir", "dis", "non")
# A closed set of words that change what a fact means (Task 22 review N1). Any of them found
# in only one of two texts blocks a fuzzy merge. Matching is by prefix for the action stems
# (fails, failing, avoided, ...), by whole word for the rest.
NEGATIVE_ACTION_STEMS = (
    "fail", "avoid", "refus", "prohibit", "forbid", "disallow", "deny", "deni", "reject",
    "stop", "skip", "block", "prevent", "ban", "deprecat", "remov", "drop",
)  # fmt: skip
MEANING_WORDS = frozenset(
    {
        # Scope.
        "except", "excludes", "excluded", "exclude", "includes", "included", "include",
        "unless", "only", "without", "but",
        # Modals.
        "must", "may", "should", "can", "could", "might", "will", "would", "shall", "need",
        "needs", "required", "optional",
        # Frequency and quantity.
        "always", "never", "rarely", "sometimes", "often", "usually", "all", "some", "any",
        "every", "each", "none", "most", "few", "many", "both", "either", "neither",
        # Number words.
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen", "twenty", "hundred", "thousand", "million", "dozen",
        # Ordinals.
        "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
        "tenth", "last",
        # Comparisons ("at least" / "at most" differ in their second word).
        "more", "less", "fewer", "greater", "higher", "lower", "before", "after", "above",
        "below", "minimum", "maximum", "min", "max", "least",
    }
)  # fmt: skip


def _words(text: str) -> list[str]:
    return _WORD.findall(normalise(text))


def _negations(words: list[str]) -> frozenset[str]:
    return frozenset(
        word
        for word in words
        if word in NEGATIONS or word in _BARE_CONTRACTIONS or word.endswith(("n't", "n’t"))
    )


def _stems(word: str) -> set[str]:
    """The word and the word without a negating (or 'en', as in enabled/disabled) prefix."""
    stems = {word}
    for prefix in (*NEGATING_PREFIXES, "en"):
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            stems.add(word[len(prefix) :])
    return stems


def _prefix_flip(left: set[str], right: set[str]) -> bool:
    """Words found in only one text each that share a stem: valid/invalid, enabled/disabled."""
    only_right = [_stems(word) for word in right - left]
    return any(_stems(word) & stems for word in left - right for stems in only_right)


def _meaning_word(word: str) -> bool:
    return word in MEANING_WORDS or word.startswith(NEGATIVE_ACTION_STEMS)


def same_meaning_markers(a: str, b: str) -> bool:
    """True unless the texts differ in a word that can change what the fact means.

    Blocks on: different negation words or n't forms; an un/in/dis-negated word pair; or any
    meaning word (negative action, scope, modal, frequency, number word, ordinal, comparison)
    in the word-level symmetric difference. Words shared by both texts never block, so a
    reordered clause or an added neutral word still merges.
    """
    left, right = _words(a), _words(b)
    if _negations(left) != _negations(right):
        return False
    left_set, right_set = set(left), set(right)
    if any(_meaning_word(word) for word in left_set ^ right_set):
        return False
    return not _prefix_flip(left_set, right_set)


# The original name, kept for existing callers (knowledge._fuzzy_compatible).
same_polarity = same_meaning_markers


def same_numbers(a: str, b: str) -> bool:
    """True when both texts hold the same digit sequences, in the same order."""
    return _DIGITS.findall(normalise(a)) == _DIGITS.findall(normalise(b))


def fuzzy_eligible(text: str) -> bool:
    """Short (< 6 chars) or low-entropy text skips the fuzzy step; it would over-merge."""
    value = normalise(text)
    return len(value) >= FUZZY_MIN_CHARS and entropy(value) >= FUZZY_MIN_ENTROPY
