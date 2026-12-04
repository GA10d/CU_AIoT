"""Turn the live stream of recognised signs into sentences, without an LLM.

The "language model" is the closed list of sentences in sentences.py. Every sign the server
recognises comes with its top-5 candidates; the decoder aligns the signs seen so far with
each sentence (a weighted edit distance, like a tiny speech-recognition decoder):

    match   sign i <-> sentence word j   cost -ln P_i(word), P from the sign's top-5
    insert  an extra sign (a slip, a sign not in the sentence)          cost INS
    delete  a sentence word that was not signed / not recognised        cost DEL

so a sentence can still be found when one word was recognised as its second or third
candidate, a stray sign slipped in, or (in long sentences) a word was skipped.

When a sentence is over:
  - right away, when the signs match a whole sentence and no longer sentence could still
    follow (LAMP ON -> done; MORNING waits, it may become MORNING SUN);
  - after a pause of `gap` seconds with the hands down (MORNING + pause -> "Good morning!");
  - when the next sign cannot continue the current sentence: the finished part is
    committed and the new sign starts the next sentence.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

INS = 2.5            # cost of an extra sign (about a 8% candidate)
DEL = 3.0            # cost of a sentence word that was not signed
FLOOR = 0.005        # probability of a word that is not among a sign's top-5
ACCEPT = 1.4         # mean cost per word to accept a sentence (~ mean probability 0.25)
ACCEPT_ONE = 0.7     # one-word sentences need a clear sign (probability >= 0.5), no extras
MAX_INS = 1


@dataclass
class Sign:
    word: str
    prob: float
    top: dict[str, float]      # candidate -> probability
    t: float                   # wall-clock time it was recognised

    @classmethod
    def from_result(cls, r: dict, t: float) -> "Sign":
        top = {c["word"]: float(c["prob"]) for c in r.get("top", []) if c.get("word")}
        if r.get("word") and r["word"] not in top:
            top[r["word"]] = float(r.get("prob", 0.0))
        return cls(r.get("word") or "", float(r.get("prob", 0.0)), top, t)

    def cost(self, word: str) -> float:
        return -math.log(max(self.top.get(word, 0.0), FLOOR))


@dataclass
class Fit:
    sentence: dict
    cost: float
    ins: int
    dels: int
    used: int                 # sentence words aligned so far (== len for a full match)

    @property
    def mean(self) -> float:
        return self.cost / max(self.used + self.ins, 1)


@dataclass
class Decision:
    sentence: dict | None     # None: the signs matched no sentence
    words: list[str]          # what was recognised (top-1 of each sign)
    reason: str               # complete / gap / next / flush
    cost: float | None = None
    mean: float | None = None
    signs: list[dict] = field(default_factory=list)

    def to_json(self) -> dict:
        s = self.sentence
        return {"matched": s is not None, "sentence_id": s and s["id"], "text": s and s["text"],
                "zh": s and s["zh"], "intent": s and s["intent"], "gloss": s and s["words"],
                "words": self.words, "reason": self.reason,
                "mean_cost": None if self.mean is None else round(self.mean, 3),
                "signs": self.signs}


def _align(signs: list[Sign], words: list[str]) -> list[list[tuple]]:
    """D[i][j] = (cost, ins, dels) of aligning the first i signs with the first j words."""
    n, m = len(signs), len(words)
    inf = (math.inf, 0, 0)
    D = [[inf] * (m + 1) for _ in range(n + 1)]
    D[0][0] = (0.0, 0, 0)
    for i in range(n + 1):
        for j in range(m + 1):
            best = D[i][j]
            if i and D[i - 1][j][0] + INS < best[0]:
                c, a, d = D[i - 1][j]
                best = (c + INS, a + 1, d)
            if j and D[i][j - 1][0] + DEL < best[0]:
                c, a, d = D[i][j - 1]
                best = (c + DEL, a, d + 1)
            if i and j:
                c, a, d = D[i - 1][j - 1]
                c += signs[i - 1].cost(words[j - 1])
                if c < best[0]:
                    best = (c, a, d)
            D[i][j] = best
    return D


def _ok(cost: float, ins: int, dels: int, used: int, final: bool = True) -> bool:
    """Good enough? `final`: a whole sentence (a one-word sentence needs one clear sign);
    otherwise the start of a sentence that may continue."""
    if used == 0 or ins > MAX_INS or dels > (used - 1) // 2:
        return False
    mean = cost / (used + ins)
    if final and used == 1:
        return mean <= ACCEPT_ONE and ins == 0
    return mean <= ACCEPT


class SentenceDecoder:
    def __init__(self, sentences: list[dict], gap: float = 2.5, max_signs: int = 8):
        self.sentences = sentences
        self.gap = gap
        self.max_signs = max_signs
        self.signs: list[Sign] = []

    # -- matching ------------------------------------------------------------------------
    def fits(self, signs: list[Sign]) -> tuple[list[Fit], list[Fit]]:
        """(sentences the signs match completely, sentences they are the start of)."""
        full, prefix = [], []
        if not signs:
            return full, prefix
        n = len(signs)
        for s in self.sentences:
            D = _align(signs, s["words"])
            m = len(s["words"])
            c, a, d = D[n][m]
            if _ok(c, a, d, m):
                full.append(Fit(s, c, a, d, m))
            best = None
            for j in range(1, m):           # a proper prefix: the rest may still come
                c, a, d = D[n][j]
                # the prefix must not end on skipped words (the rest of the sentence may come)
                if c < D[n][j - 1][0] + DEL - 1e-9 and _ok(c, a, d, j, final=False):
                    if best is None or c < best.cost:
                        best = Fit(s, c, a, d, j)
            if best:
                prefix.append(best)
        full.sort(key=lambda f: (f.mean, -len(f.sentence["words"])))
        return full, prefix

    def _decision(self, fit: Fit | None, signs: list[Sign], reason: str) -> Decision:
        return Decision(fit.sentence if fit else None, [s.word for s in signs], reason,
                        fit.cost if fit else None, fit.mean if fit else None,
                        [{"word": s.word, "prob": round(s.prob, 3)} for s in signs])

    # -- streaming -----------------------------------------------------------------------
    def add(self, result: dict, now: float) -> list[Decision]:
        """A sign was recognised. Returns the sentences this completes (usually none)."""
        if not result.get("word"):
            return []
        sign = Sign.from_result(result, now)
        out: list[Decision] = []
        trial = self.signs + [sign]
        full, prefix = self.fits(trial)
        if not full and not prefix:
            # the new sign cannot continue this sentence: finish it, start a new one
            leftover: list[Sign] = []
            if self.signs:
                done, _ = self.fits(self.signs)
                if done:
                    out.append(self._decision(done[0], self.signs, "next"))
                else:
                    leftover = self.signs
            self.signs = []
            full, prefix = self.fits([sign])
            if not full and not prefix:     # reported together as one unmatched attempt
                out.append(self._decision(None, leftover + [sign], "next"))
                return out
            if leftover:
                out.append(self._decision(None, leftover, "next"))
            trial = [sign]
        self.signs = trial[-self.max_signs:]
        if full:
            best = full[0]
            # a skipped word may still be signed (NIGHT NOT ... SEE), or a longer
            # sentence may follow (MORNING ... SUN): then wait for the pause
            longer = [p for p in prefix if p.sentence is not best.sentence
                      and len(p.sentence["words"]) > len(best.sentence["words"])
                      and p.cost <= best.cost + 0.5]          # explains the signs as well
            if best.dels == 0 and not longer:
                out.append(self._decision(best, self.signs, "complete"))
                self.signs = []
        return out

    def tick(self, now: float, active: bool = False) -> Decision | None:
        """Call regularly: ends the sentence after a pause with the hands down."""
        if self.signs and not active and now - self.signs[-1].t >= self.gap:
            return self.flush("gap")
        return None

    def flush(self, reason: str = "flush") -> Decision | None:
        if not self.signs:
            return None
        full, _ = self.fits(self.signs)
        d = self._decision(full[0] if full else None, self.signs, reason)
        self.signs = []
        return d

    @property
    def pending(self) -> list[str]:
        return [s.word for s in self.signs]

    def decode(self, words: list[str]) -> list[Decision]:
        """Typed words (tests, the /home/words endpoint): every word certain, then a pause."""
        out = []
        for w in words:
            out += self.add({"word": w, "prob": 1.0, "top": [{"word": w, "prob": 1.0}]}, 0.0)
        last = self.flush("flush")
        return out + ([last] if last else [])
