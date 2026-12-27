"""Read Arabic words as letters and marks, whatever the spelling and encoding.

Helper module without a command line, used by _quran.py. A mark that the book
leaves out is accepted; a different letter or mark never is.
"""

import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quran_quotes import LETTER  # noqa: E402


class Token(NamedTuple):
    """One letter with its marks; an optional one may be absent in the other."""

    letter: str
    vowel: str
    shadda: bool
    optional: bool
    opens_word: bool


SUKUN = "0"
VOWELS = {
    "\u064b": "F",
    "\u08f0": "F",
    "\u0657": "F",
    "\u064c": "D",
    "\u08f1": "D",
    "\u065e": "D",
    "\u064d": "K",
    "\u08f2": "K",
    "\u0656": "K",
    "\u064e": "f",
    "\u064f": "d",
    "\u0650": "k",
    "\u0652": SUKUN,
    "\u06e1": SUKUN,
    "\u065c": "f",
}
SMALL_ALEF = "\u0670"
SMALL_LETTERS = {"\u06e5": "و", "\u06e6": "ي", "\u06e7": "ي"}
UNIFIED_LETTERS = {**dict.fromkeys("أإؤئء", "ء"), "ة": "ت", "\u06e8": "ن"}
SILENT_SIGNS = "\u06df\u06e0"
# These alone drop the alef in the standard spelling too. Anywhere else a missing
# alef is a missing letter: "مَلِكِ" is not "مَٰلِكِ".
UNWRITTEN_ALEF = re.compile(
    "^[وفبكلأ]*(?:ال)?(?:هذ[اه]|هكذا|هؤلاء|هأنتم|ذلك|أولئك|لكن|إله|رحمن|سموت"
    "|إبرهيم|إسمعيل|إسحق|هرون|سليمن|يأي)"
)
# Persian shapes that transcribers write for the Arabic letters.
ARABIC_SHAPES = str.maketrans("کی", "كي")
PLAIN_ALEF = str.maketrans("ٱآ", "اا")
VOWEL_SIGNS = "\u064b-\u0652\u0656\u0657\u065e\u0670\u06e1\u08f0-\u08f2"
SPELLINGS = [
    # Hamza carried by a stroke, or added to a silent seat.
    (re.compile(f"ـ([{VOWEL_SIGNS}\u06e2\u06ed]*)\u0654"), r"ء\1"),
    (re.compile(f"[اىوي]([{VOWEL_SIGNS}]*)[\u0654\u0655]"), r"ء\1"),
    # Marks written before the small letter that they belong to.
    (re.compile("ـ([\u064b-\u0652]+)\u06e7"), "\u06e7\\1"),
    (re.compile("أ\u0653"), "ء\u064eا"),
    # "ٱلصَّلَٰوةَ": the small alef typed before its seat, not after it.
    (re.compile("\u0670و(?=[ةت])"), "و\u0670"),
    # "وَيَبۡصُۜطُ" is read, and otherwise written, with س.
    (re.compile("ص([\u064b-\u0652\u06e1]*)\u06dc"), r"س\1"),
    # "واسأل" is written without its alef in the Uthmani script.
    (
        re.compile(
            "^([وف]\u064e?)[اٱ](?=س[\u0652\u06e1]?(?:[أئ]|ـ[\u064b-\u0652]*\u0654))"
        ),
        r"\1",
    ),
]
# The alef after a final waw, or after a hamza seated on one.
SILENT_LAST_ALEF = re.compile("(?:و[^ء-ي\u064b\u064e\u08f0]*|ؤ[^ء-ي]*)ا[^ء-ي]*$")
CONSONANT = re.compile("[بتثجحخدذرزسشصضطظعغفقكلمنه]")


def add_mark(token: list, mark: str, sukun_is_silence: bool) -> None:
    """Give a [letter, vowel, shadda, optional] token the mark that follows it."""
    if mark == "\u0651":
        token[2] = True
    elif mark in "\u06e2\u06ed":
        # A small meem turns the vowel before it into a nunation.
        token[1] = token[1].upper()
    elif mark in SILENT_SIGNS or (
        mark == "\u0652" and (token[0] == "ا" or sukun_is_silence)
    ):
        token[3] = True
    elif mark in VOWELS:
        token[1] = VOWELS[mark]


def add_small_alef(tokens: list, is_optional: bool) -> None:
    """Add a small alef, which replaces a seat that is not read."""
    if tokens and tokens[-1][0] in "وى" and not tokens[-1][1]:
        # "ٱلصَّلَوٰةَ" and "بَنَىٰهَا".
        tokens[-1][0] = "ا" if tokens[-1][0] == "و" else "ى"
    else:
        tokens.append([SMALL_ALEF, "", False, is_optional])


@lru_cache(maxsize=None)
def read_word(word: str, sukun_is_silence: bool) -> tuple:
    """Return the word as (letter, vowel, shadda, optional) tuples.

    The Complex writes U+0652 on silent letters only, unlike common texts.
    """
    word = unicodedata.normalize("NFC", word.translate(ARABIC_SHAPES))
    for pattern, replacement in SPELLINGS:
        word = pattern.sub(replacement, word)
    bare_word = re.sub("[^ء-غف-ي]", "", word.translate(PLAIN_ALEF))
    tokens = []
    for character in word:
        if character == "آ":
            # Either hamza and alef, or an alef with the sign of prolongation.
            tokens += [["ء", "", False, True], ["آ", "", False, False]]
        elif character == SMALL_ALEF:
            add_small_alef(tokens, bool(UNWRITTEN_ALEF.match(bare_word)))
        elif character in SMALL_LETTERS:
            tokens.append([SMALL_LETTERS[character], "", False, True])
        elif character in UNIFIED_LETTERS or LETTER.match(character):
            letter = UNIFIED_LETTERS.get(character, character)
            tokens.append([letter, "", False, False])
        elif tokens:
            add_mark(tokens[-1], character, sukun_is_silence)
    settle_spelling(tokens)
    if len(tokens) > 1 and (SILENT_LAST_ALEF.search(word) or ends_in_nunation(tokens)):
        tokens[-1][3] = True
    return tuple(map(tuple, tokens))


def ends_in_nunation(tokens: list) -> bool:
    """Tell whether an alef follows a nunated hamza, as in "خَطَـࣰٔا"."""
    return tokens[-1][0] == "ا" and tokens[-2][:2] == ["ء", "F"]


def settle_spelling(tokens: list) -> None:
    """Reconcile the standard and Uthmani spellings inside one word."""
    for index in range(len(tokens) - 1, 0, -1):
        previous, token = tokens[index - 1], tokens[index]
        letter, vowel = token[:2]
        # "رحيماً" and "لاَ": the mark belongs to the letter before the alef.
        if (letter == "ا" and vowel) or (letter == "ى" and vowel == "F"):
            previous[1] = previous[1] or vowel
            token[1] = ""
        # "الليل" is written with one lam in the Uthmani script.
        is_doubled = previous[0] == letter == "ل" and not previous[2]
        if is_doubled and previous[1] in ("", SUKUN):
            if index > 1 and tokens[index - 2][0] in "اٱ":
                token[2] = True
                del tokens[index - 1]


def read_words(words: list[str], sukun_is_silence: bool) -> list[tuple]:
    """Return the tokens of every word."""
    read = [list(read_word(word, sukun_is_silence)) for word in words]
    for tokens, following in zip(read, read[1:]):
        # "أن لا" and "ألا" are one phrase in two spellings.
        if len(tokens) > 1 and tokens[-2][0] == "ء" and tokens[-1][0] == "ن":
            is_bare = tokens[-1][1] in ("", SUKUN) and not tokens[-1][2]
            if is_bare and following and following[0][0] == "ل":
                del tokens[-1]
    return [
        tuple(Token(*token, index == 0) for index, token in enumerate(tokens))
        for tokens in read
    ]


def skeleton(tokens) -> str:
    """Return the consonants that every spelling writes."""
    letters = "".join(token.letter for token in tokens)
    return "".join(CONSONANT.findall(letters))


SAME_LETTERS = {
    "ى": "ىايآٱ",
    "ا": "اٱآىء" + SMALL_ALEF,
    "ٱ": "ٱا",
    "آ": "آاى" + SMALL_ALEF,
    SMALL_ALEF: "اآى" + SMALL_ALEF,
    "ي": "يى",
}


@lru_cache(maxsize=None)
def differs(written: Token, printed: Token, is_last: bool) -> bool:
    """Tell whether two letters or their marks contradict each other."""
    if printed.letter not in SAME_LETTERS.get(written.letter, written.letter):
        return True
    if written.shadda and not printed.shadda and not written.opens_word:
        return True
    if written.vowel in ("", printed.vowel) or printed.letter in "اٱآ" + SMALL_ALEF:
        return False
    # A pause drops the last vowel, and assimilation drops a written sukun.
    return not (written.vowel == SUKUN and (is_last or not printed.vowel))


def align(written, printed, skippable: int = 0) -> list[list[int]]:
    """Return the table of the fewest differences between all prefixes."""
    first_row = [0]
    for index, token in enumerate(printed):
        is_free = token.optional or index < skippable
        first_row.append(first_row[-1] + (not is_free))
    table = [first_row]
    last_index = len(written) - 1
    costs_of = {}
    for index, token in enumerate(written):
        above = table[-1]
        key = token, index == last_index
        if key not in costs_of:
            costs_of[key] = [differs(token, other, key[1]) for other in printed]
        costs = costs_of[key]
        skip_written = not may_be_absent(written, index)
        row = [above[0] + skip_written]
        for column, other in enumerate(printed):
            row.append(
                min(
                    above[column] + costs[column],
                    above[column + 1] + skip_written,
                    row[column] + (not other.optional),
                )
            )
        table.append(row)
    return table


def may_be_absent(written, index: int) -> bool:
    """Tell whether the Uthmani script may leave this written letter out."""
    token = written[index]
    if token.optional or token.letter == SMALL_ALEF:
        return True
    if token.letter not in "وي" or token.vowel or token.shadda or not index:
        return False
    # "يحيي" and "جاؤوا" repeat a letter that it writes once.
    previous = written[index - 1].letter
    return previous == token.letter or (token.letter == "و" and previous == "ء")


def trace(written, printed, skippable: int = 0) -> list[tuple]:
    """Return the steps of the best alignment, from first to last.

    Every step is (written index, printed index, is a difference); an index is
    None where the other text has no such letter.
    """
    table = align(written, printed, skippable)
    row, column = len(written), len(printed)
    steps = []
    while row or column:
        cost = table[row][column]
        if row and column:
            is_last = row == len(written)
            is_fault = differs(written[row - 1], printed[column - 1], is_last)
            if cost == table[row - 1][column - 1] + is_fault:
                row, column = row - 1, column - 1
                steps.append((row, column, is_fault))
                continue
        if row and cost == table[row - 1][column] + (
            not may_be_absent(written, row - 1)
        ):
            row -= 1
            steps.append((row, None, cost > table[row][column]))
        else:
            column -= 1
            steps.append((None, column, cost > table[row][column]))
    return steps[::-1]
