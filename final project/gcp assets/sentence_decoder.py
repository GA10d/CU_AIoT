"""Turn the live stream of recognised signs into sentences, without an LLM.

Two rule-based layers:

1. Sentence templates (sentences.py): the sentences that DO something (lamp on / off,
   time, place, weather) plus common phrases. Every sign comes with its top-5 candidates;
   the decoder aligns the signs seen so far with each template (a weighted edit distance,
   like a tiny speech-recognition decoder):

       match   sign i <-> template word j   cost -ln P_i(word), P from the sign's top-5
       insert  an extra sign                cost 1 + 4 P(top-1): only an unsure sign is
                                            cheap to skip; a clear sign was meant
       delete  a template word not signed   cost DEL

   so a template is still found when a word was recognised as its 2nd or 3rd candidate, a
   doubtful sign slipped in, or (in long templates) a word was skipped.

   Two refinements for live signing:
   - near-identical signs pool their probability (SLEEP / SLEEPY / NAP): the model often
     splits one sign between them (sleep 37%, sleepy 29%, nap 18%), and the sentence
     means the same either way;
   - noise signs (top-1 below NOISE_P: the hands passing through the frame between signs)
     are skipped almost for free and do not count as extra signs. A sentence made only of
     noise is dropped without a "not understood" screen.

2. Free sentences: anything else. A Viterbi search over each sign's top-5 picks the most
   likely word sequence, scoring -ln P(candidate) plus a word-order plausibility from the
   lexicon's categories (lexicon.py: VERB -> its kind of object, BODY -> OWIE, ...), and
   translate.py turns the chosen gloss into English (YESTERDAY PIZZA -> Yesterday I ate pizza.).

When a sentence is over:
  - right away, when the signs match a whole multi-word action / question template and no
    longer template could still follow (LAMP ON -> done; MORNING waits for MORNING SUN);
  - after a pause of `gap` seconds with the hands down (everything else), or of
    `prefix_gap` seconds when the signs so far are only the start of an action sentence
    and complete no sentence by themselves (LAMP ... PLEASE: people rest between signs);
  - when the next sign cannot continue a finished action template (NOW TIME | LAMP CLOSE);
  - when an action template is signed right after a free sentence (DOG HUNGRY | LAMP ON);
  - after `max_signs` signs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from lexicon import LEX
from translate import translate

INS_BASE = 1.0       # cost of an extra sign: INS_BASE + INS_SLOPE * P(its top-1)
INS_SLOPE = 4.0      #   (a 0.35 sign: 2.4; a clear 0.9 sign: 4.6, i.e. it was meant)
DEL = 3.0            # cost of a sentence word that was not signed
FLOOR = 0.005        # probability of a word that is not among a sign's top-5
ACCEPT = 1.4         # mean cost per word to accept a sentence (~ mean probability 0.25)
ACCEPT_ONE = 0.7     # one-word sentences need a clear sign (probability >= 0.5), no extras
MAX_INS = 1
NOISE_P = 0.05       # a sign whose top-1 is below this is noise
NOISE_INS = 0.05     # cost of skipping a noise sign (almost free)

# signs the model confuses that mean the same in our sentences: matching one template word,
# a sign counts the probability of the whole group
POOLS = [{"sleep", "sleepy", "nap"}]
POOL_OF = {w: frozenset(g) for g in POOLS for w in g}


@dataclass
class Sign:
    word: str
    prob: float
    top: dict[str, float]      # candidate -> probability
    t: float                   # wall-clock time it was recognised

    @classmethod
    def from_result(cls, r: dict, t: float) -> "Sign":
        top: dict[str, float] = {}
        for c in r.get("top", []):
            if c.get("word"):
                top[c["word"]] = max(top.get(c["word"], 0.0), float(c.get("prob", 0.0)))
        if r.get("word") and r["word"] not in top:
            top[r["word"]] = float(r.get("prob", 0.0))
        return cls(r.get("word") or "", float(r.get("prob", 0.0)), top, t)

    def cost(self, word: str) -> float:
        p = sum(self.top.get(w, 0.0) for w in POOL_OF.get(word, (word,)))
        return -math.log(max(min(p, 1.0), FLOOR))

    @property
    def noise(self) -> bool:
        return self.prob < NOISE_P

    @property
    def ins(self) -> float:
        if self.noise:
            return NOISE_INS
        return INS_BASE + INS_SLOPE * min(max(self.prob, 0.0), 1.0)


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
    sentence: dict | None     # the template, or None for a free sentence / no sentence
    words: list[str]          # what was recognised (top-1 of each sign)
    reason: str               # complete / gap / next / max / flush
    cost: float | None = None
    mean: float | None = None
    signs: list[dict] = field(default_factory=list)
    text: str | None = None   # the English sentence (None: nothing understood)
    gloss: list[str] = field(default_factory=list)   # the words the sentence was made from

    @property
    def intent(self) -> str | None:
        return self.sentence["intent"] if self.sentence else None

    @property
    def source(self) -> str | None:
        return None if self.text is None else "template" if self.sentence else "grammar"

    def to_json(self) -> dict:
        s = self.sentence
        return {"matched": self.text is not None, "source": self.source, "text": self.text,
                "intent": self.intent, "sentence_id": s and s["id"], "gloss": self.gloss,
                "words": self.words, "reason": self.reason,
                "mean_cost": None if self.mean is None else round(self.mean, 3),
                "signs": self.signs}


# --- word-order plausibility for free sentences (cost added per word pair; <0 = typical) -----

OBJECT_OF = {"drink": {"DRINK"}, "read": {"MEDIA"}, "ride": {"VEHICLE", "ANIMAL"},
             "go": {"PLACE", "OBJECT"}, "listen": {"MEDIA"}, "give": {"PERSON", "PRON", "ANIMAL"},
             "callonphone": {"PERSON"}, "stay": {"PLACE"}, "open": {"OBJECT", "MEDIA"},
             "close": {"OBJECT", "MEDIA"}, "clean": {"PLACE", "OBJECT", "BODY"},
             "like": {"FOOD", "DRINK", "ANIMAL", "TOY", "PERSON", "MEDIA"},
             "hate": {"FOOD", "DRINK", "ANIMAL", "TOY", "ACTIVITY"}, "see": {"PERSON", "ANIMAL", "WEATHER"},
             "look": {"PERSON", "ANIMAL", "WEATHER", "OBJECT"}, "taste": {"FOOD", "DRINK"}}
NOUNISH = {"PERSON", "ANIMAL", "FOOD", "DRINK", "TOY", "MEDIA", "VEHICLE", "CLOTHES", "BODY",
           "PLACE", "ACTIVITY", "OBJECT", "WEATHER"}


def plausibility(prev: str | None, word: str | None) -> float:
    """How natural `word` is right after `prev` (None = sentence start / end)."""
    if prev is None and word is None:
        return 0.0
    if word is None:                                  # sentence end
        c = LEX[prev].cat
        return {"PREP": 1.5, "CONJ": 2.0, "QUANT": 1.0, "MODAL": 0.3}.get(c, 0.0) \
            if prev not in ("finish", "up", "down") else 0.0
    w = LEX[word]
    if prev is None:                                  # sentence start
        return {"CONJ": 1.0, "PREP": 1.0}.get(w.cat, 0.0) if word not in ("if", "because") else 0.0
    if prev == word:
        return 2.0
    p = LEX[prev]
    if p.cat == w.cat and p.cat in ("QWORD", "NEG", "MODAL", "CONJ", "PREP", "PRON", "QUANT", "DEM"):
        return 1.5
    if w.cat == "INTERJ" and word not in ("please", "thankyou"):
        return 0.8                                    # greetings come first
    if p.cat == "VERB" and w.cat in NOUNISH | {"PRON"}:
        want = OBJECT_OF.get(prev)
        return -0.5 if want and w.cat in want else 0.6 if want else 0.0
    if p.cat == "BODY" and word == "owie":
        return -0.7
    if p.cat in ("COLOR", "QUANT", "PREP") and w.cat in NOUNISH:
        return -0.3
    if p.cat == "PREP" and w.cat in ("VERB", "ADJ", "PREP", "CONJ"):
        return 1.0
    if p.cat in ("ADJ", "COLOR") and w.cat in ("ADJ", "COLOR"):
        return 0.4
    return 0.0


MIN_CAND = 0.02     # candidates below this are not considered for free sentences


def best_words(signs: list[Sign]) -> tuple[list[str], float, int]:
    """Viterbi over the signs' candidates: (words, total cost, signs skipped).
    Each sign is one of its top-5 words or skipped (cost sign.ins)."""
    # state: last word (None at the start) -> (cost, words, skipped)
    states: dict = {None: (0.0, [], 0)}
    for sg in signs:
        cands = {w: p for w, p in sg.top.items() if w in LEX and (p >= MIN_CAND or w == sg.word)}
        nxt: dict = {}
        for last, (c, ws, sk) in states.items():
            k = (c + sg.ins, ws, sk + (not sg.noise))       # skip this sign
            if last not in nxt or k[0] < nxt[last][0]:
                nxt[last] = k
            for w, p in cands.items():
                cost = c - math.log(max(p, FLOOR)) + plausibility(last, w)
                if w not in nxt or cost < nxt[w][0]:
                    nxt[w] = (cost, ws + [w], sk)
        states = nxt
    best = min(((c + plausibility(last, None), ws, sk) for last, (c, ws, sk) in states.items() if ws),
               key=lambda x: x[0], default=None)
    if best is None:
        return [], math.inf, len(signs)
    return best[1], best[0], best[2]


def _align(signs: list[Sign], words: list[str]) -> list[list[tuple]]:
    """D[i][j] = (cost, ins, dels) of aligning the first i signs with the first j words."""
    n, m = len(signs), len(words)
    inf = (math.inf, 0, 0)
    D = [[inf] * (m + 1) for _ in range(n + 1)]
    D[0][0] = (0.0, 0, 0)
    for i in range(n + 1):
        for j in range(m + 1):
            best = D[i][j]
            if i and D[i - 1][j][0] + signs[i - 1].ins < best[0]:
                c, a, d = D[i - 1][j]
                best = (c + signs[i - 1].ins, a + (not signs[i - 1].noise), d)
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


def _acts(s: dict) -> bool:
    """A template that does something (lamp / time / place / weather) and has 2+ words: it
    may finish a sentence by itself, as soon as it is complete."""
    return bool(s["intent"]) and len(s["words"]) >= 2


class SentenceDecoder:
    def __init__(self, sentences: list[dict], gap: float = 2.5, max_signs: int = 8,
                 prefix_gap: float = 6.0):
        self.sentences = sentences
        self.gap = gap
        self.prefix_gap = max(prefix_gap, gap)
        self.max_signs = max_signs
        self.signs: list[Sign] = []
        self._wait_for: tuple | None = None   # (which signs, pause) cache for tick()

    # -- matching ------------------------------------------------------------------------
    def fits(self, signs: list[Sign]) -> tuple[list[Fit], list[Fit]]:
        """(templates the signs match completely, templates they are the start of)."""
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

    def _template(self, fit: Fit, signs: list[Sign], reason: str) -> Decision:
        s = fit.sentence
        return Decision(s, [x.word for x in signs], reason, fit.cost, fit.mean, self._signs(signs),
                        text=s["text"], gloss=list(s["words"]))

    @staticmethod
    def _signs(signs: list[Sign]) -> list[dict]:
        return [{"word": s.word, "prob": round(s.prob, 3)} for s in signs]

    def free(self, signs: list[Sign], reason: str) -> Decision:
        """No template: the most likely words, translated by the grammar."""
        words, cost, skipped = best_words(signs)
        used = len(words)
        mean = cost / max(used + skipped, 1)
        ok = used and (mean <= ACCEPT if used + skipped > 1 else mean <= ACCEPT_ONE) \
            and skipped <= max(1, len(signs) // 3)
        text = translate(words) if ok else ""
        return Decision(None, [x.word for x in signs], reason, cost, mean, self._signs(signs),
                        text=text or None, gloss=words if text else [])

    def decide(self, signs: list[Sign], reason: str) -> Decision:
        """The sentence is over: the best template, else a free sentence."""
        if all(x.noise for x in signs):
            return Decision(None, [x.word for x in signs], "noise", signs=self._signs(signs))
        full, _ = self.fits(signs)
        for f in full:
            # a template with an extra sign is fine for an action (LAMP [uh] PLEASE); a plain
            # phrase with an extra word is a different sentence: let the grammar say it
            if f.sentence["intent"] or (f.ins == 0 and f.dels == 0):
                return self._template(f, signs, reason)
        return self.free(signs, reason)

    # -- streaming -----------------------------------------------------------------------
    def add(self, result: dict, now: float) -> list[Decision]:
        """A sign was recognised. Returns the sentences this finishes (usually none)."""
        if not result.get("word"):
            return []
        sign = Sign.from_result(result, now)
        out: list[Decision] = []
        trial = self.signs + [sign]
        full, prefix = self.fits(trial)
        if not full and not prefix and self.signs:
            done, _ = self.fits(self.signs)
            if done and _acts(done[0].sentence) and done[0].dels == 0:
                # NOW TIME | LAMP: the finished action stands, the new sign starts the next one
                out.append(self._template(done[0], self.signs, "next"))
                self.signs = []
                trial = [sign]
                full, prefix = self.fits(trial)
            else:
                # an action template signed right after a free sentence: DOG HUNGRY | LAMP ON
                for k in range(1, len(trial) - 1):
                    tail_full, _ = self.fits(trial[k:])
                    t = next((f for f in tail_full if _acts(f.sentence) and f.ins == 0 and f.dels == 0
                              and [x.word for x in trial[k:]] == f.sentence["words"]), None)
                    if t:
                        out.append(self.decide(trial[:k], "next"))
                        out.append(self._template(t, trial[k:], "complete"))
                        self.signs = []
                        return out
        self.signs = trial
        if full:
            best = full[0]
            # a skipped word may still be signed (NIGHT NOT ... SEE), or a longer
            # template may follow (MORNING ... SUN): then wait for the pause
            longer = [p for p in prefix if p.sentence is not best.sentence
                      and len(p.sentence["words"]) > len(best.sentence["words"])
                      and p.cost <= best.cost + 0.5]          # explains the signs as well
            if _acts(best.sentence) and best.dels == 0 and not longer:
                out.append(self._template(best, self.signs, "complete"))
                self.signs = []
                return out
        if len(self.signs) >= self.max_signs and not prefix:
            out.append(self.decide(self.signs, "max"))
            self.signs = []
        return out

    def pause_needed(self) -> float:
        """Pause (s) that ends the sentence in progress: `prefix_gap` while the signs are
        only the start of an action (LAMP -> LAMP PLEASE / LAMP ON) and complete no
        sentence of their own, else `gap`."""
        key = (len(self.signs), self.signs[-1].t, self.signs[-1].word) if self.signs else (0,)
        if self._wait_for and self._wait_for[0] == key:
            return self._wait_for[1]
        full, prefix = self.fits(self.signs)
        waiting = not full and any(p.sentence["intent"] for p in prefix)
        pause = self.prefix_gap if waiting else self.gap
        self._wait_for = (key, pause)
        return pause

    def tick(self, now: float, active: bool = False) -> Decision | None:
        """Call regularly: ends the sentence after a pause with the hands down."""
        if self.signs and not active and now - self.signs[-1].t >= self.gap \
                and now - self.signs[-1].t >= self.pause_needed():
            return self.flush("gap")
        return None

    def flush(self, reason: str = "flush") -> Decision | None:
        if not self.signs:
            return None
        d = self.decide(self.signs, reason)
        self.signs = []
        return d

    @property
    def pending(self) -> list[str]:
        return [s.word for s in self.signs]

    def preview(self) -> str:
        """The sentence so far, as English (for the SIGNING... screen)."""
        return translate(best_words(self.signs)[0]) if self.signs else ""

    def decode(self, words: list[str]) -> list[Decision]:
        """Typed words (tests, the /home/words endpoint): every word certain, then a pause."""
        out = []
        for w in words:
            out += self.add({"word": w, "prob": 1.0, "top": [{"word": w, "prob": 1.0}]}, 0.0)
        last = self.flush("flush")
        return out + ([last] if last else [])
