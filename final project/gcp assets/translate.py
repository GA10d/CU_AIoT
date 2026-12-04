"""ASL gloss (a sequence of vocabulary keys) -> a natural English sentence. Rule-based.

ASL has no tense endings, no "is", and often no verb at all: time comes first and sets the
tense, the subject is dropped when it is "I", and the verb is often implied by the object.
The vocabulary has no EAT, so a food sign means eating:

    YESTERDAY PIZZA            -> Yesterday I ate pizza.
    TOMORROW PIZZA             -> Tomorrow I want to eat pizza.
    PIZZA                      -> I want to eat pizza.
    MY/I HUNGRY                -> I am hungry.
    DOG CUTE                   -> The dog is cute.
    YESTERDAY GO STORE         -> Yesterday I went to the store.
    YOU LIKE PIZZA             -> Do you like pizza?
    DOG WHERE                  -> Where is the dog?
    NOT LIKE CARROT            -> I don't like carrots.
    IF RAIN WE STAY HOME       -> If it rains, we stay home.
    HEAD OWIE                  -> My head hurts.

Steps: split off greetings ("hello", "thank you") and clauses ("if", "because"), group
nouns with their determiners and adjectives, find tense / negation / modal / question
word / subject / verb, then fill one of a few English clause patterns.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lexicon import ADJ_CATS, ADJ_TOO, LEX, NOUN_CATS, PRONOUNS, TENSE, Word

# verbs that the generator adds when the sign sequence has none
IMPLIED = {
    "eat": Word("eat", "VERB", "eat", past="ate", ing="eating", third="eats"),
    "play": Word("play", "VERB", "play", past="played", ing="playing", third="plays", obj_prep="with"),
    "wear": Word("wear", "VERB", "wear", past="wore", ing="wearing", third="wears"),
    "watch": Word("watch", "VERB", "watch", past="watched", ing="watching", third="watches"),
    "ride": Word("ride", "VERB", "ride in", past="rode in", ing="riding in", third="rides in"),
    "take": Word("take", "VERB", "take", past="took", ing="taking", third="takes"),
    "get": Word("get", "VERB", "get", past="got", ing="getting", third="gets"),
    "hurt": Word("hurt", "VERB", "hurt", past="hurt", ing="hurting", third="hurts"),
}
# verbs whose bare use by "I" reads as a wish: GO HOME -> I want to go home
WISH_VERBS = {"go", "drink", "read", "ride", "dance", "jump", "nap", "sleep", "stay", "talk",
              "make", "open", "close", "clean", "find", "give", "taste", "callonphone", "kiss",
              "touch", "blow", "cut", "vacuum", "look", "listen", "eat", "play", "wear", "watch",
              "take", "get", "hide"}
INDEFINITE_VERBS = {"have", "see", "find", "make", "give", "get", "hear", "drop"}
GENERIC_VERBS = {"like", "hate"}           # LIKE DOG -> I like dogs
BARE_PLACES = {"home", "outside", "there"}
# verbs that take a direct object; a thing signed before them is the object, not the subject
TRANSITIVE = {"open", "close", "clean", "find", "give", "have", "like", "hate", "see", "make", "cut",
              "touch", "vacuum", "hide", "drop", "read", "drink", "ride", "taste", "blow", "kiss"}
SWITCHED = {"lamp", "TV", "radio"}          # OPEN / CLOSE these -> turn on / off
PREDICATE_ONLY = {"hungry", "thirsty", "sleepy", "sick", "fine", "awake", "mad", "sad", "happy",
                  "owie", "stuck", "better", "same"}   # never "a hungry dog" attributively


@dataclass
class NP:
    head: str                     # vocabulary key
    det: str | None = None        # possessive key (minemy ...) / "that" / quantifier key
    adjs: list = field(default_factory=list)
    post: str = ""                # "for Mom"
    pos: int = 0

    @property
    def w(self) -> Word:
        return LEX[self.head]

    @property
    def cat(self) -> str:
        return self.w.cat

    def plural_ok(self) -> bool:
        return self.w.plural is not None and self.w.plural != self.w.text


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def adj_text(key: str, noun: str | None = None) -> str:
    if key == "black" and noun in ("room", "bedroom", "home", "outside"):
        return "dark"
    if key == "owie":
        return "hurt"
    return LEX[key].text if key in LEX else key


def np_text(np: NP, role: str = "obj", verb: str | None = None, plural: bool = False) -> str:
    """Noun phrase with a fitting determiner. role: subj / obj."""
    w = np.w
    adjs = " ".join(adj_text(a, np.head) for a in np.adjs)
    generic = verb in GENERIC_VERBS and w.article in ("a", "the") and w.cat not in ("PLACE", "MEDIA")
    plural = plural or generic or np.det in ("many", "all", "any")
    noun = w.plural if plural and w.plural else w.text
    core = (adjs + " " + noun).strip()
    if np.det in PRONOUNS:
        out = PRONOUNS[np.det][2] + " " + core
    elif np.det == "that":
        out = "that " + core
    elif np.det == "many":
        out = "many " + core
    elif np.det == "all":
        out = "all the " + core
    elif np.det == "every":
        out = "every " + core
    elif np.det == "another":
        out = "another " + core
    elif np.det == "any":
        out = "any " + core
    elif plural or w.article == "":
        out = core
    elif w.article == "my":
        out = "my " + core
    elif w.article == "a":
        out = "the " + core if role == "subj" else _a(core)
    elif verb in INDEFINITE_VERBS and role == "obj" and w.cat not in ("PLACE", "PERSON") and \
            w.plural != w.text:                       # not "a scissors", "a garbage"
        out = _a(core)
    else:
        out = "the " + core
    return out + (" " + np.post if np.post else "")


# --------------------------------------------------------------------------------------

@dataclass
class Subject:
    text: str
    obj: str
    be: str            # am / is / are
    be_past: str
    third: bool
    explicit: bool
    you: bool = False


def subject_of(item) -> Subject:
    if isinstance(item, str):           # pronoun key
        s, o, _, be, bp, third = PRONOUNS[item]
        return Subject(s, o, be, bp, third, True, you=item == "yourself")
    if isinstance(item, NP):
        text = np_text(item, "subj")
        plural = item.det in ("many", "all") or item.head in ("feet", "jeans", "pajamas", "lips",
                                                               "scissors", "stairs", "nuts", "frenchfries")
        if plural and item.det in ("many", "all"):
            text = np_text(item, "subj", plural=True)
        return Subject(text, text, "are" if plural else "is", "were" if plural else "was",
                       not plural, True)
    return Subject("I", "me", "am", "was", False, False)


I_SUBJ = Subject("I", "me", "am", "was", False, False)
IT_SUBJ = Subject("it", "it", "is", "was", True, True)


@dataclass
class Clause:
    words: list
    tense: str | None = None
    times: list = field(default_factory=list)
    neg: bool = False
    modals: list = field(default_factory=list)
    qword: str | None = None
    polite: bool = False
    items: list = field(default_factory=list)   # NP / ("PRON", key) / ("VERB", key) / ("ADJ", key) / ...


def parse(words: list[str]) -> Clause:
    c = Clause(words)
    toks = []
    for w in words:
        cat = LEX[w].cat
        if cat == "TIME" and w != "time":
            c.times.append(w)
            c.tense = c.tense or TENSE.get(w)
        elif cat == "NEG":
            c.neg = True
        elif cat == "MODAL":
            c.modals.append(w)
        elif cat == "QWORD":
            c.qword = c.qword or w
        elif w == "please":
            c.polite = True
        else:
            toks.append(w)
    # group nouns with determiners / adjectives
    items: list = []
    i = 0
    has_verb = any(LEX[t].cat == "VERB" and t not in ADJ_TOO for t in toks)
    while i < len(toks):
        t = toks[i]
        cat = LEX[t].cat
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        nxt_cat = LEX[nxt].cat if nxt else None
        if cat in ("PRON", "QUANT") or t == "that":
            give_to = cat == "PRON" and i > 0 and toks[i - 1] == "give"
            if nxt_cat in NOUN_CATS and not give_to:
                items.append(NP(nxt, det=t, pos=i))
                i += 2
                continue
            items.append(("PRON", t) if cat == "PRON" else ("DEM", t) if t == "that" else ("QUANT", t))
            i += 1
            continue
        if cat in ADJ_CATS or (t in ADJ_TOO and items and isinstance(items[-1], NP) and not has_verb):
            # adjective before a noun: attributive ("black cat")
            if nxt_cat in NOUN_CATS and t not in PREDICATE_ONLY and cat == "COLOR":
                items.append(NP(nxt, adjs=[t], pos=i))
                i += 2
                continue
            items.append(("ADJ", t))
            i += 1
            continue
        if cat in NOUN_CATS:
            items.append(NP(t, pos=i))
        elif cat == "VERB":
            items.append(("VERB", t))
        elif cat == "PREP":
            items.append(("PREP", t))
        elif t == "there":
            items.append(("THERE", t))
        elif cat == "DEM":
            items.append(("DEM", t))
        else:
            items.append(("OTHER", t))
        i += 1
    # "for" + NP -> modifier of the NP before it ("gift for Mom")
    out = []
    j = 0
    while j < len(items):
        it = items[j]
        if (isinstance(it, tuple) and it == ("PREP", "for") and out and isinstance(out[-1], NP)
                and j + 1 < len(items) and isinstance(items[j + 1], (NP, tuple))):
            nxt = items[j + 1]
            target = np_text(nxt) if isinstance(nxt, NP) else (PRONOUNS[nxt[1]][1] if nxt[0] == "PRON" else nxt[1])
            out[-1].post = "for " + target
            j += 2
            continue
        out.append(it)
        j += 1
    c.items = out
    return c


def _kind(it) -> str:
    return "NP" if isinstance(it, NP) else it[0]


# --- verb phrases ------------------------------------------------------------------------------

def verb_phrase(v: Word, s: Subject, c: Clause, obj: str = "", wish: bool = False,
                question: bool = False) -> tuple[str, str]:
    """(auxiliary part, rest). For a question the auxiliary goes before the subject."""
    neg, tense, modals = c.neg, c.tense, c.modals
    obj = (" " + obj) if obj else ""
    base = v.text
    if "finish" in modals and tense is None:
        tense = "past"
    if "can" in modals:
        aux = "could" if tense == "past" else "can"
        return _modal(aux, neg, base + obj, question)
    if "haveto" in modals:
        if tense == "past":
            return _do("did", neg, "have to " + base + obj, question, plain="had to " + base + obj)
        if tense == "future":
            return _modal("will", neg, "have to " + base + obj, question)
        return _do("does" if s.third else "do", neg, "have to " + base + obj, question,
                   plain=("has to " if s.third else "have to ") + base + obj)
    if tense == "future" or "will" in modals:
        if wish and tense == "future" and "will" not in modals:
            return _do("does" if s.third else "do", neg, "want to " + base + obj, question,
                       plain=("wants to " if s.third else "want to ") + base + obj)
        return _modal("will", neg, base + obj, question)
    if tense == "past":
        already = "already " if "finish" in modals and not neg else ""
        return _do("did", neg, base + obj, question, plain=already + v.past + obj)
    if wish:
        return _do("does" if s.third else "do", neg, "want to " + base + obj, question,
                   plain=("wants to " if s.third else "want to ") + base + obj)
    if tense == "present" and not v.stative and not question:
        return ("", s.be + (" not " if neg else " ") + v.ing + obj)
    if not v.stative and s.explicit and not s.you and not question and v.key not in ("go",):
        # THE DOG JUMP -> the dog is jumping
        return ("", s.be + (" not " if neg else " ") + v.ing + obj)
    return _do("does" if s.third else "do", neg, base + obj, question,
               plain=(v.third if s.third else base) + obj)


def _do(aux: str, neg: bool, rest: str, question: bool, plain: str) -> tuple[str, str]:
    if question:
        return (aux + ("n't" if neg else ""), rest)
    if neg:
        return ("", aux + "n't " + rest)
    return ("", plain)


def _modal(aux: str, neg: bool, rest: str, question: bool) -> tuple[str, str]:
    if question:
        return (aux + ("n't" if neg and aux != "will" else ""), ("not " if neg and aux == "will" else "") + rest)
    if neg:
        return ("", {"will": "won't", "can": "can't", "could": "couldn't"}.get(aux, aux + " not") + " " + rest)
    return ("", aux + " " + rest)


def be_phrase(s: Subject, c: Clause, pred: str, question: bool = False) -> tuple[str, str]:
    neg = c.neg
    if c.tense == "future" or "will" in c.modals:
        return _modal("will", neg, "be " + pred, question)
    be = s.be_past if c.tense == "past" else s.be
    if question:
        return (be + ("n't" if neg else ""), pred)
    return ("", be + (" not " if neg else " ") + pred)


def assemble(s: Subject, parts: tuple[str, str], question: bool) -> str:
    aux, rest = parts
    if question:
        return f"{aux} {s.text} {rest}".strip()
    return f"{s.text} {rest}".strip()


# --- the clause patterns ------------------------------------------------------------------------

def implied_verb(np: NP) -> tuple[Word | None, NP | None, str]:
    """For a sentence without a verb: (verb, object, object text override)."""
    w = np.w
    if w.cat == "FOOD":
        return IMPLIED["eat"], np, ""
    if w.cat == "DRINK":
        return LEX["drink"], np, ""
    if w.cat == "TOY":
        return IMPLIED["play"], np, ""
    if w.cat == "MEDIA":
        tag = next(iter(w.tags))
        return {"read": LEX["read"], "watch": IMPLIED["watch"], "listen": LEX["listen"]}[tag], np, ""
    if w.cat == "VEHICLE":
        return IMPLIED["ride"], np, ""
    if w.cat == "CLOTHES":
        return IMPLIED["wear"], np, ""
    if w.cat == "PLACE":
        return LEX["go"], np, ""
    if w.cat == "ACTIVITY":
        if np.head == "potty":
            return LEX["go"], None, "to the bathroom"
        return IMPLIED["take"], None, _a(w.text)
    if w.cat == "OBJECT":
        return IMPLIED["get"], np, ""
    return None, None, ""


def object_text(np: NP, v: Word, c: Clause) -> str:
    if np.head in BARE_PLACES and not np.det and not np.adjs and v.key in ("go", "stay", "look", "wait"):
        return np_text(np)
    if v.key == "go" and np.head == "bed" and not np.det:
        return "to bed"
    t = np_text(np, "obj", v.key)
    return (v.obj_prep + " " + t) if v.obj_prep else t


def time_words(c: Clause) -> tuple[str, str]:
    """(sentence-initial time, sentence-final time)."""
    front, back = [], []
    for t in c.times:
        if t in ("yesterday", "tomorrow"):
            front.append(t.capitalize())
        elif t == "first":
            front.append("First,")
        elif t == "night":
            back.append("last night" if c.tense == "past" else "tonight")
        elif t == "morning":
            back.append("this morning")
        elif t == "now":
            back.append("now")
        elif t == "later":
            back.append("later")
        elif t == "before":
            back.append("before")
        elif t == "after":
            back.append("afterwards")
    return " ".join(front), " ".join(back)


def finish_sentence(c: Clause, core: str, question: bool) -> str:
    front, back = time_words(c)
    if question and front and front != "First,":
        back, front = (back + " " + front.lower()).strip(), ""
    s = core
    if back and not (back == "now" and core.endswith(" now")):
        s = f"{s} {back}"
    if front:
        s = f"{front} {s[0].lower() + s[1:] if not s.startswith('I ') else s}"
    if c.polite and not question and "please" not in s.lower():
        s = s + ", please"
    s = s[0].upper() + s[1:]
    return s + ("?" if question else ".")


def clause_text(words: list[str], tense: str | None = None, will: bool = False) -> str:
    """One clause, or two joined by "and" / "but" when two verbs each have their own object:
    LIKE ICE-CREAM HATE CARROT -> I like ice cream, but I hate carrots."""
    verbs = [i for i, w in enumerate(words) if LEX[w].cat == "VERB" and w not in ADJ_TOO]
    wx = next((i for i, w in enumerate(words) if w in ("rain", "snow", "sun", "cloud")), None)
    if wx is not None and verbs and verbs[0] > wx and wx + 1 < len(words) and \
            LEX[words[wx + 1]].cat in ("PRON", "VERB", "MODAL", "NEG", "PERSON"):
        left, right = words[:wx + 1], words[wx + 1:]
        lc = parse(left)
        return _strip(_clause(left, tense, will)) + ", so " + _lower(clause_text(right, tense or lc.tense, will))
    if len(verbs) >= 2:
        k = verbs[1]
        between = words[verbs[0] + 1:k]
        if any(LEX[w].cat in NOUN_CATS or LEX[w].cat in ADJ_CATS for w in between):
            if LEX[words[k - 1]].cat == "PRON" or (LEX[words[k - 1]].cat == "PERSON" and k - 1 > verbs[0] + 1):
                k -= 1
            left, right = words[:k], words[k:]
            lc = parse(left)
            a = _clause(left, tense, will)
            b = _clause(right, tense or lc.tense, will)
            contrast = {words[verbs[0]], words[verbs[1]]} == {"like", "hate"} or \
                (lc.neg != parse(right).neg)
            return _strip(a) + (", but " if contrast else " and ") + _lower(b)
    return _clause(words, tense, will)


def _clause(words: list[str], tense: str | None = None, will: bool = False) -> str:
    out = _clause_core(words, tense, will)
    c = parse(words)
    if c.qword and out.endswith("?") and c.times:
        front, back = time_words(c)
        extra = " ".join(x for x in (back, front.lower()) if x and x.lower() not in out.lower())
        if extra:
            out = out[:-1] + " " + extra + "?"
    return out


def _clause_core(words: list[str], tense: str | None = None, will: bool = False) -> str:
    c = parse(words)
    if tense and not c.tense:
        c.tense = tense
    if will and c.tense is None and not c.modals:
        c.modals.append("will")
    items = c.items
    nps = [it for it in items if isinstance(it, NP)]
    verbs = [it[1] for it in items if _kind(it) == "VERB"]
    adjs = [it[1] for it in items if _kind(it) == "ADJ"]
    prons = [it[1] for it in items if _kind(it) == "PRON"]
    has_that = any(_kind(it) == "DEM" for it in items)
    preps = [it[1] for it in items if _kind(it) == "PREP"]

    # verbs that are also adjectives: "ROOM CLEAN" (no other verb) -> adjective
    for v in list(verbs):
        if v in ADJ_TOO and (len(verbs) > 1 or (nps and nps[0].pos < words.index(v) and not prons)):
            if len(verbs) > 1 or not any(LEX[x].cat == "VERB" and x not in ADJ_TOO for x in words):
                verbs.remove(v)
                adjs.append(v)

    # --- only time words / nothing -------------------------------------------------------
    if not items:
        if c.qword:
            return {"where": "Where is it?", "who": "Who is it?", "why": "Why?"}[c.qword]
        if words == ["time"] or set(words) <= {"time", "now"}:
            return "What time is it" + (" now?" if "now" in words else "?")
        if c.times == ["morning"]:
            return "Good morning!"
        if c.times == ["night"]:
            return "Good night!"
        if c.neg and not c.times:
            return "No."
        if c.modals == ["finish"] and len(words) == 1:
            return "I'm done."
        if c.modals:
            m = {"can": "can", "will": "will", "haveto": "have to", "finish": "am done"}[c.modals[0]]
            if c.neg:
                m = {"can": "can't", "will": "won't", "have to": "don't have to", "am done": "am not done"}[m]
            return f"I {m}."
        if c.times:
            front, back = time_words(c)
            text = (front + " " + back).strip()
            return text[0].upper() + text[1:] + "."
        return ""
    if words.count("time") and not verbs and not adjs and not nps:
        return "What time is it" + (" now?" if "now" in words else "?")

    # --- subject --------------------------------------------------------------------------
    first = items[0]
    subj_item = None
    rest_nps = list(nps)
    if _kind(first) == "PRON":
        subj_item = first[1]
    elif isinstance(first, NP) and (first.cat in ("PERSON", "ANIMAL") or (verbs or adjs)) and \
            not (first.cat in ("FOOD", "DRINK", "TOY", "CLOTHES", "MEDIA", "VEHICLE", "PLACE", "ACTIVITY")
                 and verbs) and not (first.cat == "BODY" and "owie" not in adjs and verbs) and \
            not (first.cat == "OBJECT" and verbs and verbs[0] in TRANSITIVE):
        subj_item = first
        rest_nps = [n for n in nps if n is not first]
    elif prons:
        subj_item = prons[0]
    if first == ("DEM", "that") and (adjs or c.qword):
        s = Subject("that", "that", "is", "was", True, True)
    elif subj_item is not None:
        s = subject_of(subj_item)
    else:
        s = I_SUBJ
    obj_prons = [p for p in prons if p != subj_item]
    question = bool(c.qword) or (s.you and subj_item == "yourself" and _kind(first) == "PRON")

    # --- question words -----------------------------------------------------------------
    if c.qword == "where":
        if verbs:
            v = LEX[verbs[0]]
            you = s if s.explicit else subject_of("yourself")
            if c.tense is None and not c.modals:
                return f"Where {you.be} {you.text} {v.ing}?" if you.text != "I" else f"Where am I {v.ing}?"
            aux, rest = verb_phrase(v, you, c, question=True)
            return f"Where {aux} {you.text} {rest}?"
        target = nps[0] if nps else None
        if target is not None:
            plural = target.det in ("many", "all") or target.head in ("feet", "jeans", "pajamas", "scissors")
            be = ("were" if plural else "was") if c.tense == "past" else ("are" if plural else "is")
            return f"Where {be} {np_text(target, 'subj')}?"
        if prons:
            sp = subject_of(prons[0])
            return f"Where {sp.be} {sp.text}?"
        return "Where is it?"
    if c.qword == "who":
        if verbs:
            v = LEX[verbs[0]]
            if c.tense == "past":
                return f"Who {v.past}?"
            if c.tense == "future":
                return f"Who will {v.text}?"
            return f"Who is {v.ing}?"
        if has_that:
            return "Who was that?" if c.tense == "past" else "Who is that?"
        if nps:
            return f"Who is {np_text(nps[0], 'subj')}?"
        if prons:
            sp = subject_of(prons[0])
            return f"Who {sp.be} {sp.text}?"
        return "Who?"
    if c.qword == "why":
        you = s if s.explicit else subject_of("yourself")
        if verbs:
            v = LEX[verbs[0]]
            if c.tense == "past":
                return f"Why did {you.text} {v.text}?"
            return f"Why {you.be} {you.text} {'not ' if c.neg else ''}{v.ing}?"
        if adjs:
            pred = " and ".join(adj_text(a) for a in adjs)
            be = you.be_past if c.tense == "past" else you.be
            return f"Why {be} {you.text} {'not ' if c.neg else ''}{pred}?"
        return "Why?"

    # --- a verb ---------------------------------------------------------------------------
    if verbs:
        v = LEX[verbs[0]]
        if v.key in ("open", "close") and any(n.head in SWITCHED for n in nps):
            on = v.key == "open"
            v = Word(v.key, "VERB", "turn " + ("on" if on else "off"), past="turned " + ("on" if on else "off"),
                     ing="turning " + ("on" if on else "off"), third="turns " + ("on" if on else "off"))
            if isinstance(subj_item, NP) and subj_item.head in SWITCHED:
                rest_nps, subj_item, s = nps, None, I_SUBJ
                question = False
        # particles: WAKE UP, FALL DOWN, LOOK UP
        particle = next((p for p in preps if p in ("up", "down")), "")
        if particle and v.key == "wake":
            particle = ""
        objs = []
        for n in rest_nps:
            objs.append(object_text(n, v, c))
        if v.key == "give" and obj_prons:          # GIVE ME APPLE -> give me an apple
            obj = " ".join([PRONOUNS[p][1] for p in obj_prons] + objs)
        elif v.key == "give" and len(rest_nps) >= 2 and rest_nps[0].cat in ("PERSON", "ANIMAL"):
            obj = np_text(rest_nps[0], "subj") + " " + " and ".join(objs[1:])
        else:
            for p in obj_prons:
                objs.append(PRONOUNS[p][1])
            if has_that and not objs:
                objs.append("that")
            obj = " and ".join(objs)
        if v.text.startswith("turn ") and obj == "TV":
            obj = "the TV"
        if "into" in preps and objs:
            obj = "into " + np_text(rest_nps[-1]) if rest_nps else obj
        if particle:
            obj = (particle + " " + obj).strip()
        if v.key == "callonphone":
            obj = (obj + " " if obj else "") + "on the phone" if not objs else obj
        wish = v.key in WISH_VERBS and not c.modals and not c.qword and (
            ((not s.explicit or s.text in ("I", "we")) and c.tense in (None, "future") and not question)
            or (question and s.you and c.tense is None))
        if not obj and v.key in GENERIC_VERBS:
            obj = "it"                                   # NOT LIKE -> I don't like it
        if c.polite and not s.explicit and not c.tense and not c.modals:
            return finish_sentence(Clause([]), "Please " + (("don't " if c.neg else "") + v.text + (" " + obj if obj else "")),
                                   False)
        parts = verb_phrase(v, s, c, obj, wish=wish, question=question)
        core = assemble(s, parts, question)
        # an adjective as well: MY/I SICK STAY HOME -> I am sick, I stay home
        if adjs:
            pred = " and ".join(adj_text(a) for a in adjs)
            core = assemble(s, be_phrase(s, Clause([], tense=c.tense), pred), False) + ", " + \
                (core[0].lower() + core[1:] if not core.startswith("I ") else core)
        return finish_sentence(c, core, question)

    # --- body part hurts ------------------------------------------------------------------
    body = [n for n in nps if n.cat == "BODY"]
    if body and "owie" in adjs:
        b = body[0]
        if b.det is None and subj_item not in (None, "minemy") and isinstance(subj_item, str):
            b = NP(b.head, det=subj_item)
        plural = b.head in ("feet", "lips") or b.det in ("many", "all")
        bs = Subject(np_text(b, "subj"), "", "are" if plural else "is", "were" if plural else "was",
                     not plural, True)
        c2 = Clause([], tense=c.tense, neg=c.neg)
        parts = verb_phrase(IMPLIED["hurt"], bs, c2, "")
        if c.tense is None:
            parts = ("", ("don't hurt" if plural else "doesn't hurt") if c.neg else
                     ("hurt" if plural else "hurts"))
        core = assemble(bs, parts, False)
        others = [a for a in adjs if a != "owie"]
        if others:                                   # SICK HEAD OWIE -> I am sick, my head hurts
            who = s if not isinstance(subj_item, NP) else I_SUBJ
            core = assemble(who, be_phrase(who, Clause([], tense=c.tense), " and ".join(
                adj_text(a) for a in others)), False) + ", " + core
        return finish_sentence(c, core, False)

    # --- weather --------------------------------------------------------------------------
    weather = [n for n in nps if n.cat == "WEATHER" and n.head in ("rain", "snow", "sun", "cloud")]
    if weather and not adjs and (not subj_item or isinstance(subj_item, NP) and subj_item.cat == "WEATHER"):
        wn = weather[0].head
        where = " outside" if any(n.head == "outside" for n in nps) else ""
        if wn in ("rain", "snow"):
            v = Word(wn, "VERB", wn, past=wn + "ed", ing=wn + "ing", third=wn + "s")
            if c.tense is None and not c.neg:
                core = f"it is {wn}ing{where}"
            else:
                core = assemble(IT_SUBJ, verb_phrase(v, IT_SUBJ, Clause([], tense=c.tense, neg=c.neg)), False) + where
        else:
            pred = {"sun": "sunny", "cloud": "cloudy"}[wn] + where
            core = assemble(IT_SUBJ, be_phrase(IT_SUBJ, c, pred), False)
        return finish_sentence(c, core, False)

    # --- adjectives: X IS ADJ -------------------------------------------------------------
    if adjs:
        pred_adjs = list(adjs)
        subj = s
        owner_np = None
        feeling = all(a in PREDICATE_ONLY for a in adjs) and _kind(items[0]) == "ADJ"
        if subj_item is None and rest_nps and not (feeling and rest_nps[0].cat not in ("PERSON", "ANIMAL")):
            # DOG CUTE: the noun is the subject
            owner_np = rest_nps[0]
            subj = subject_of(owner_np)
            rest_nps = rest_nps[1:]
        if isinstance(subj_item, NP) and subj_item.head == "outside":
            owner_np, subj_item = subj_item, None
        if any(n.head == "outside" for n in nps) and (subj_item is None or owner_np and owner_np.head == "outside"):
            subj = IT_SUBJ
            rest_nps = [n for n in rest_nps if n.head != "outside"]
            pred = " and ".join(adj_text(a, "outside") for a in pred_adjs) + " outside"
        else:
            noun = owner_np.head if owner_np else subj_item.head if isinstance(subj_item, NP) else None
            pred = " and ".join(adj_text(a, noun) for a in pred_adjs)
        core = assemble(subj, be_phrase(subj, c, pred, question), question)
        # remaining things: MY/I HUNGRY PIZZA -> I am hungry, I want to eat pizza
        extra = [n for n in rest_nps if implied_verb(n)[0] is not None]
        if extra and not question:
            v, obj_np, override = implied_verb(extra[0])
            obj = override or object_text(obj_np, v, c)
            c2 = Clause([], tense=c.tense, neg=False)
            more = assemble(s if subj_item else I_SUBJ, verb_phrase(v, s if subj_item else I_SUBJ, c2, obj,
                                                                    wish=c.tense != "past"), False)
            core = core + ", " + _lower(more)
        return finish_sentence(c, core, question)

    # --- nouns only -----------------------------------------------------------------------
    # someone is somewhere: MOM HOME -> Mom is home
    places = [n for n in rest_nps if n.cat == "PLACE"]
    if subj_item is not None and not isinstance(subj_item, str) and places and subj_item is not places[0]:
        p = places[0]
        where = np_text(p) if p.head in BARE_PLACES else "at " + np_text(p)
        return finish_sentence(c, assemble(s, be_phrase(s, c, where, question), question), question)
    # two things with a preposition: BOOK ON TABLE -> the book is on the table
    if len(nps) >= 2 and any(p in ("on", "beside", "into") for p in preps):
        p = next(p for p in preps if p in ("on", "beside", "into"))
        a, b = nps[0], nps[1]
        sa = subject_of(a)
        prep = "in" if p == "into" else "next to" if p == "beside" else "on"
        return finish_sentence(c, assemble(sa, be_phrase(sa, c, f"{prep} {np_text(b)}", question), question), question)
    # implied verb from the object: PIZZA -> I want to eat pizza
    for n in rest_nps:
        v, obj_np, override = implied_verb(n)
        if v is None:
            continue
        others = [m for m in rest_nps if m is not n and implied_verb(m)[0] is v]
        obj = override or " and ".join(object_text(m, v, c) for m in [n] + others)
        if c.polite and subj_item is None and c.tense is None:
            return finish_sentence(Clause([], polite=False), np_text(n).capitalize() + ", please", False)
        wish = c.tense != "past" and not c.modals
        parts = verb_phrase(v, s, c, obj, wish=wish, question=question)
        return finish_sentence(c, assemble(s, parts, question), question)
    # people and animals: YESTERDAY GRANDMA -> Yesterday I saw Grandma
    who = [n for n in nps if n.cat in ("PERSON", "ANIMAL", "WEATHER", "BODY")]
    if who:
        n = who[0]
        if c.tense or c.neg or (subj_item is not None and subj_item is not n):
            v = LEX["see"]
            if subj_item is n and not prons:
                s, subj_item = I_SUBJ, None
            obj = " and ".join(np_text(m, "obj", "see") for m in who if m is not subj_item)
            if obj:
                wish = c.tense == "future" and not s.explicit
                parts = verb_phrase(v, s, c, obj, wish=wish, question=question)
                return finish_sentence(c, assemble(s, parts, question), question)
        if c.polite:
            return finish_sentence(Clause([]), np_text(n, "subj").capitalize() + ", please", False)
        text = np_text(n, "subj") if n.w.article in ("", "my") else _a(" ".join(
            [adj_text(a, n.head) for a in n.adjs] + [n.w.text]))
        return text[0].upper() + text[1:] + ("!" if n.cat == "PERSON" and n.w.article == "" else ".")
    if prons and not nps:
        sp = subject_of(prons[0])
        return sp.text[0].upper() + sp.text[1:] + "."
    return " ".join(w for w in words).capitalize() + "."


# --------------------------------------------------------------------------------------

INTERJ_TEXT = {"hello": "Hello!", "bye": "Bye!", "thankyou": "Thank you!", "yes": "Yes.",
               "shhh": "Shh!"}


def _split_condition(words: list[str]) -> int:
    """IF RAIN WE STAY HOME: where the condition ends (index of the main clause)."""
    seen_pred = False
    for i, w in enumerate(words):
        cat = LEX[w].cat
        if seen_pred and (cat in ("PRON", "MODAL", "VERB") or (cat == "PERSON" and LEX[w].article == "")):
            return i
        if cat in ("VERB", "ADJ", "WEATHER") or (cat in ("FOOD", "DRINK", "PLACE") and i > 0):
            seen_pred = True
    return len(words)


def translate(words: list[str]) -> str:
    """Gloss keys -> English. Never raises; unknown keys are dropped."""
    words = [w for w in words if w in LEX]
    # the same sign twice in a row is usually one sign cut in two
    words = [w for i, w in enumerate(words) if i == 0 or w != words[i - 1]]
    if not words:
        return ""
    out = []
    # greetings and thanks stand alone: HELLO GRANDMA -> Hello, Grandma!
    while words and words[0] in INTERJ_TEXT:
        w = words.pop(0)
        if w == "hello" and words and LEX[words[0]].cat == "PERSON" and len(words) == 1:
            out.append(f"Hello, {np_text(NP(words.pop(0)), 'subj').capitalize()}!")
        elif w == "bye" and words and words[0] == "later":
            words.pop(0)
            out.append("Bye, see you later!")
        elif w == "yes" or w in ("hello", "bye", "thankyou", "shhh"):
            out.append(INTERJ_TEXT[w])
    tail = []
    while words and words[-1] in ("thankyou", "bye", "hello"):
        tail.insert(0, INTERJ_TEXT[words.pop()])
    if words == ["please"]:
        if out and out[-1] == "Yes.":
            out[-1] = out[-1][:-1] + ", please."
        else:
            out.append("Please.")
        words = []
    if len(words) > 1 and words[-1] == "yourself" and "yourself" not in words[:-1] and \
            not any(LEX[w].cat == "QWORD" for w in words):
        words = ["yourself"] + words[:-1]
    if words and words[0] == "no" and len(words) > 1:
        out.append("No,")
        words = words[1:]
    if words:
        out.append(_sentence(words))
    out += tail
    return " ".join(x for x in out if x)


def _sentence(words: list[str]) -> str:
    if "because" in words:
        k = words.index("because")
        left, right = words[:k], words[k + 1:]
        if not left:
            return "Because " + _lower(clause_text(right))
        if not right:
            return clause_text(left)
        return _strip(clause_text(left)) + " because " + _lower(clause_text(right))
    if "if" in words:
        k = words.index("if")
        before, rest = words[:k], words[k + 1:]
        j = _split_condition(rest)
        cond, main = rest[:j], rest[j:] + before
        if not main:
            return "If " + _lower(_strip(clause_text(cond))) + "..."
        cond_text = _strip(conditional(cond))
        return "If " + _lower(cond_text) + ", " + _lower(clause_text(main, will=True))
    return clause_text(words)


def conditional(words: list[str]) -> str:
    """Conditions are in the present tense: IF RAIN -> if it rains."""
    if len(words) == 1 and words[0] in ("rain", "snow"):
        return f"it {words[0]}s"
    t = clause_text(words)
    return t.replace("I want to ", "I ").replace("it is raining", "it rains").replace("it is snowing", "it snows")


def _strip(s: str) -> str:
    return s.rstrip(".!?")


def _lower(s: str) -> str:
    if s.startswith(("I ", "I'", "Mom", "Dad", "Grandma", "Grandpa", "TV")):
        return s
    return s[:1].lower() + s[1:]
