"""Match quoted verses against the King Fahd Complex text (Hafs, version 3.0).

Helper module without a command line, used by verify_quran.py and
convert_to_docx.py.
"""

import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quran_letters import (  # noqa: E402
    CONSONANT,
    SMALL_ALEF,
    SUKUN,
    VOWEL_SIGNS,
    align,
    read_words,
    skeleton,
    trace,
)

QURAN_PATH = Path(__file__).resolve().parent.parent / "assets" / "hafs-v3.0.json"


class Match(NamedTuple):
    """The verdict on one passage.

    kind: "agrees", "ambiguous", "differs" or "absent".
    texts: what the Complex prints for every piece. When kind is "differs", it is
        the nearest form, or empty if several are equally near.
    place: the only place of the passage, or "" when it has several.
    differences: (written, printed) words, only when kind is "differs".
    distance: how many letters and marks differ.
    """

    kind: str
    texts: tuple = ()
    place: str = ""
    differences: tuple = ()
    distance: int = 0


PAUSE_SIGNS = "ۖۗۘۙۚۛۜ۩"
TRAILING_PAUSE = re.compile(f"[ {PAUSE_SIGNS}]+$")
# "أن لا" and "ألا" are one phrase, and the Complex writes each in its places.
PHRASE_SPELLINGS = (
    (re.compile("أ\u064e?ن[\u0652\u06e1]? +ل[\u064e\u0651]*ا"), "أَلَّا"),
    (re.compile("أ\u064e?ل[\u064e\u0651]*ا(?![ء-ي])"), "أَن لَّا"),
)
PREFIX_LETTERS = "وفبلكس"
# For finding the verse nearest to a quote that matches none.
FRAGMENT_LENGTH = 4
MAX_FRAGMENT_PLACES = 300
# What a word takes on from the next word, or gives up for it.
CONTEXT_SIGNS = re.compile(
    "^[ء-ي]\u0651|[\u08f0-\u08f2\u06e2\u06ed](?=[اى]?$)|\u0653(?=(?:ا\u0652)?$)"
    f"|[{PAUSE_SIGNS}۞]|{CONSONANT.pattern}$|ه[\u064f\u0650]$"
)
UTHMANI_SIGNS = "\u0670\u06e5\u06e6\u06e2\u06ed\u0653" + PAUSE_SIGNS
UTHMANI_TEXT = re.compile("[ٱ\u06e1\u06e5\u06e6\u06df]")


class Window(NamedTuple):
    """A run of words, and how many of its first letters the quote drops."""

    start: int
    end: int
    dropped: int


class Quran:
    """The words of the muṣḥaf, searchable by their consonants."""

    def __init__(self, path: Path = QURAN_PATH):
        self.ayahs = json.loads(path.read_text(encoding="utf-8"))["ayahs"]
        self.words, self.places = [], []
        for ayah in self.ayahs:
            held = ""
            for word in ayah["text"].split():
                if word == "۞":
                    held = "۞ "
                    continue
                self.words.append(held + word)
                self.places.append((ayah["surah"], ayah["ayah"]))
                held = ""
        self.text = " ".join(self.words)
        self.tokens = read_words(self.words, True)
        self.starts, self.ends = defaultdict(list), defaultdict(list)
        self.owners, skeletons = [], []
        for index, tokens in enumerate(self.tokens):
            consonants = skeleton(tokens)
            self.starts[len(self.owners)].append(index)
            self.owners += [index] * len(consonants)
            self.ends[len(self.owners)].append(index + 1)
            skeletons.append(consonants)
        self.consonants = "".join(skeletons)
        self.fragments = defaultdict(list)
        for position in range(len(self.consonants) - FRAGMENT_LENGTH + 1):
            fragment = self.consonants[slice(position, position + FRAGMENT_LENGTH)]
            self.fragments[fragment].append(position)

    def windows_of(self, consonants: str, word_count: int) -> set:
        """Return the runs of words that hold exactly these consonants."""
        windows = set()
        position = self.consonants.find(consonants)
        while position >= 0:
            starts = self.starts.get(position)
            for start in starts or self.owners[slice(position, position + 1)]:
                for dropped in self.droppable(start):
                    for end in self.ends.get(position + len(consonants), ()):
                        if 0 < end - start <= word_count + 2:
                            windows.add(Window(start, end, dropped))
            position = self.consonants.find(consonants, position + 1)
        return windows

    def droppable(self, word: int) -> range:
        """Return how many prefixes, such as "و" and "ب", may be left out."""
        letters = [token.letter for token in self.tokens[word][:3]]
        count = 0
        while count < len(letters) - 1 and letters[count] in PREFIX_LETTERS:
            # The "و" of "وَٰسِعُ" is a letter of the word, not a conjunction.
            if letters[count + 1] == SMALL_ALEF:
                break
            count += 1
        return range(count + 1)

    def windows_near(self, consonants: str, word_count: int) -> set:
        """Return the runs of words that share the most consonants."""
        votes = Counter()
        for offset in range(len(consonants) - FRAGMENT_LENGTH + 1):
            fragment = consonants[slice(offset, offset + FRAGMENT_LENGTH)]
            for position in self.fragments.get(fragment, ())[:MAX_FRAGMENT_PLACES]:
                votes[(position - offset) // 3] += 1
        windows = set()
        for shared, _ in votes.most_common(4):
            word = self.owners[max(shared * 3, 0)]
            for start in range(max(word - 1, 0), word + 3):
                for size in range(max(1, word_count - 2), word_count + 3):
                    if start + size <= len(self.words):
                        windows.add(Window(start, start + size, 0))
        return windows

    def tokens_of(self, start: int, end: int) -> tuple:
        """Return the tokens of a run of words as one sequence."""
        return tuple(token for word in self.tokens[start:end] for token in word)

    def print_text(self, window: Window) -> str:
        """Return a run of words as printed, less the dropped prefixes."""
        text = " ".join(self.words[slice(*window[:2])])
        if window.dropped:
            letter = f"[ء-ي][{VOWEL_SIGNS}]*"
            text = re.sub(f"^(?:۞ )?(?:{letter}){{{window.dropped}}}", "", text)
        return text

    def rank(self, windows: set, written: tuple) -> list:
        """Return (differences, dropped letters, text, window), best first."""
        ranked, scores = [], {}
        for window in sorted(windows):
            text = self.print_text(window)
            key = (text, window.dropped)
            if key not in scores:
                printed = self.tokens_of(window.start, window.end)
                scores[key] = align(written, printed, window.dropped)[-1][-1]
            ranked.append((scores[key], window.dropped, text, window))
        return sorted(ranked, key=lambda row: row[:2])

    @lru_cache(maxsize=None)
    def compare(self, pieces: tuple[str, ...]) -> Match:
        """Compare one passage, given as the pieces between its gaps."""
        match = self.compare_spelling(pieces)
        if match.kind in ("differs", "absent"):
            for pattern, respelled in PHRASE_SPELLINGS:
                variant = tuple(pattern.sub(respelled, piece) for piece in pieces)
                if variant != pieces:
                    other_match = self.compare_spelling(variant)
                    if other_match.kind == "agrees":
                        return other_match
        return match

    def compare_spelling(self, pieces: tuple[str, ...]) -> Match:
        """Compare one passage in the very spelling that it is written in."""
        quote = " ".join(pieces)
        words = quote.split()
        by_word = read_words(words, "\u06e1" in quote)
        written = tuple(token for word in by_word for token in word)
        consonants = skeleton(written)
        ranked = self.rank(self.windows_of(consonants, len(words)), written)
        if len(consonants) > FRAGMENT_LENGTH and (not ranked or ranked[0][0] > 2):
            near = self.windows_near(consonants, len(words))
            ranked = sorted(ranked + self.rank(near, written), key=lambda row: row[:2])
        if not ranked or ranked[0][0] > 2 + len(words) // 2:
            return Match("absent")
        best = [row for row in ranked if row[:2] == ranked[0][:2]]
        places = {self.places[row[3].start] for row in ranked if row[0] == best[0][0]}
        place = "{}:{}".format(*places.pop()) if len(places) == 1 else ""
        window = self.closest(quote, written, [window for *_, window in best])
        if best[0][0]:
            pairs = self.pair_differences(words, by_word, window or best[0][3])
            texts = ()
            if window and len(pieces) == 1:
                nearest = trim_pauses(self.print_text(window), quote)
                # Settled now, so that a second run finds nothing to change.
                settled = nearest != quote and self.compare((nearest,)).texts
                texts = settled or (nearest,)
            return Match("differs", texts, place, pairs, best[0][0])
        texts = window and self.divide(pieces, window)
        return Match("agrees", texts, place) if texts else Match("ambiguous")

    def closest(self, quote: str, written: tuple, windows: list) -> Window | None:
        """Choose the printed form nearest to the quote, or none on a tie.

        A word such as "لَكُمۡ" changes its marks with the word that follows it.
        """
        forms = {}
        for window in windows:
            forms.setdefault(trim_pauses(self.print_text(window), quote), window)
        if quote in forms or len(forms) == 1:
            return forms.get(quote) or next(iter(forms.values()))
        tokens = {
            text: self.tokens_of(window.start, window.end)[slice(window.dropped, None)]
            for text, window in forms.items()
        }
        quote_marks = count_marks(quote, written)
        # Marks that the quote never writes say nothing about its form.
        ignored = set("\u0651fdkFDK0") if not has_marks(written) else set()
        if not UTHMANI_TEXT.search(quote):
            ignored |= set(UTHMANI_SIGNS)
        distances = {}
        for text in forms:
            marks = count_marks(text, tokens[text])
            distances[text] = sum(
                abs(marks[mark] - quote_marks[mark])
                for mark in marks.keys() | quote_marks.keys()
                if mark not in ignored
            )
        nearest = min(distances.values())
        texts = [text for text in forms if distances[text] == nearest]
        if len({without_context(tokens[text]) for text in texts}) > 1:
            return None
        signs = {text: len(CONTEXT_SIGNS.findall(text)) for text in texts}
        plainest = [text for text in texts if signs[text] == min(signs.values())]
        return forms[plainest[0]] if len(plainest) == 1 else None

    def divide(self, pieces: tuple[str, ...], window: Window) -> tuple:
        """Return the printed text of every piece, or nothing if unsure."""
        texts = []
        start, dropped = window.start, window.dropped
        for index, piece in enumerate(pieces):
            is_final = index == len(pieces) - 1
            ends = [window.end] if is_final else range(start + 1, window.end)
            by_word = read_words(piece.split(), "\u06e1" in piece)
            written = tuple(token for word in by_word for token in word)
            for end in ends:
                part = Window(start, end, dropped)
                printed = self.tokens_of(start, end)
                same_letters = skeleton(written) == skeleton(printed[dropped:])
                if same_letters and not align(written, printed, dropped)[-1][-1]:
                    text = self.print_text(part)
                    texts.append(trim_pauses(text, piece) if is_final else text)
                    break
            else:
                return ()
            start, dropped = end, 0
        return tuple(texts)

    def pair_differences(self, words: list, by_word: list, window: Window) -> tuple:
        """Return the (written, printed) words that hold the differences."""
        printed_words = range(window.start, window.end)
        written_owners = [i for i, word in enumerate(by_word) for _ in word]
        printed_owners = [i for i in printed_words for _ in self.tokens[i]]
        written = tuple(token for word in by_word for token in word)
        printed = self.tokens_of(window.start, window.end)
        steps = [
            (
                None if row is None else written_owners[row],
                None if column is None else printed_owners[column],
                is_fault,
            )
            for row, column, is_fault in trace(written, printed, window.dropped)
        ]
        links = [step[:2] for step in steps if None not in step]
        # A letter without a counterpart belongs to the pair of its word.
        printed_for, written_for = dict(links), {right: left for left, right in links}
        pairs = {}
        for left, right, is_fault in steps:
            if not is_fault:
                continue
            if left is None:
                left = written_for.get(right)
            elif right is None:
                right = printed_for.get(left)
            written_word = "" if left is None else words[left]
            printed_word = "" if right is None else self.words[right]
            pairs[written_word, printed_word] = None
        return tuple(pairs)


def has_marks(tokens: tuple) -> bool:
    """Tell whether any letter carries a vowel, a sukun or a shadda."""
    return any(token.vowel or token.shadda for token in tokens)


def count_marks(text: str, tokens: tuple) -> Counter:
    """Count what may tell two printed forms of the same letters apart."""
    marks = Counter(token.vowel for token in tokens if token.vowel)
    marks["\u0651"] = sum(token.shadda for token in tokens)
    marks["ء"] = sum(token.letter == "ء" for token in tokens)
    signs = unicodedata.normalize("NFD", text)
    marks.update(sign for sign in signs if sign in UTHMANI_SIGNS)
    return marks


def trim_pauses(text: str, quote: str) -> str:
    """Drop the pause and division signs at the edges unless they are quoted."""
    if not TRAILING_PAUSE.search(quote):
        text = TRAILING_PAUSE.sub("", text)
    return text if quote.startswith("۞") else text.removeprefix("۞ ")


def without_context(tokens: tuple) -> tuple:
    """Return the tokens less what the neighbouring words change in them."""
    core = [token[:3] for token in tokens if not token.optional]
    letter, vowel, _ = core[0]
    core[0] = letter, vowel, False
    letter, vowel, shadda = core[-1]
    core[-1] = letter, "" if vowel == SUKUN else vowel, shadda
    return tuple(core)
