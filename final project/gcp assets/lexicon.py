"""English lexicon for the word model's 250 signs (PopSign vocabulary).

Every vocabulary key gets a category, which drives both the language model's word-order
scores (sentence_decoder.py) and the English generator (translate.py):

    PRON     minemy (I / me / my), yourself, hesheit, weus
    PERSON   mom, dad, boy, ...          ANIMAL   dog, cat, ...
    FOOD     things you eat               DRINK    milk, water
    TOY      things you play with         MEDIA    book, story (read), TV (watch), radio
    VEHICLE  car, boat, ... (ride)        CLOTHES  things you wear
    BODY     body parts                   PLACE    home, store, outside, ...
    ACTIVITY bath, shower, potty (take a bath ...)
    OBJECT   other things                 WEATHER  rain, snow, sun, cloud, moon
    TIME     yesterday, tomorrow, now, later, morning, night, time, before, after, first
    VERB     actions                      ADJ      states and qualities   COLOR colours
    QUANT    all, another, any, every, many         DEM  that, there
    PREP     on, into, beside, for, up, down        CONJ because, if
    QWORD    where, who, why     NEG  no, not     MODAL  can, will, haveto, finish
    INTERJ   hello, bye, thankyou, please, yes, shhh
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Word:
    key: str
    cat: str
    text: str                       # base English form
    plural: str | None = None       # nouns
    article: str = "the"            # nouns: "the" / "a" / "" (mass noun, name, home ...)
    past: str | None = None         # verbs
    ing: str | None = None          # verbs
    third: str | None = None        # verbs: 3rd person singular present
    obj_prep: str = ""              # verbs: "go TO the store", "look AT", "wait FOR"
    stative: bool = False           # verbs: like / hate / have / see ... (no "want to")
    tags: set = field(default_factory=set)


LEX: dict[str, Word] = {}


def _nouns(cat: str, spec: str, article: str = "the", tags: tuple = ()):
    """spec: "key" or "key=text" or "key=text/plural", separated by spaces."""
    for item in spec.split():
        key, _, rest = item.partition("=")
        text, _, plural = (rest or key).partition("/")
        text = text.replace("_", " ")
        plural = plural.replace("_", " ") if plural else (
            text if text.endswith("s") else text + ("es" if text.endswith(("sh", "ch", "x")) else "s"))
        LEX[key] = Word(key, cat, text, plural, article, tags=set(tags))


def _verb(key: str, text: str, past: str | None = None, ing: str | None = None,
          obj_prep: str = "", stative: bool = False, tags: tuple = ()):
    base = text.split()[0]
    rest = text[len(base):]
    if past is None:
        past = base + ("d" if base.endswith("e") else "ed")
        past += rest
    if ing is None:
        ing = (base[:-1] if base.endswith("e") and not base.endswith("ee") else base) + "ing"
        ing += rest
    if base.endswith("y") and base[-2] not in "aeiou":
        third = base[:-1] + "ies" + rest
    else:
        third = base + ("es" if base.endswith(("sh", "ch", "s", "o")) else "s") + rest
    LEX[key] = Word(key, "VERB", text, past=past, ing=ing, third=third, obj_prep=obj_prep,
                    stative=stative, tags=set(tags))


def _simple(cat: str, spec: str):
    for item in spec.split():
        key, _, text = item.partition("=")
        LEX[key] = Word(key, cat, (text or key).replace("_", " "))


# --- people and pronouns -------------------------------------------------------------------
LEX["minemy"] = Word("minemy", "PRON", "I")
LEX["yourself"] = Word("yourself", "PRON", "you")
LEX["hesheit"] = Word("hesheit", "PRON", "he/she")
LEX["weus"] = Word("weus", "PRON", "we")
PRONOUNS = {  # subject, object, possessive, be (present), be (past), 3rd person singular
    "minemy": ("I", "me", "my", "am", "was", False),
    "yourself": ("you", "you", "your", "are", "were", False),
    "hesheit": ("he/she", "him/her", "his/her", "is", "was", True),
    "weus": ("we", "us", "our", "are", "were", False),
}
_nouns("PERSON", "mom=Mom dad=Dad grandma=Grandma grandpa=Grandpa", article="", tags=("family",))
_nouns("PERSON", "aunt uncle brother", article="my", tags=("family",))
_nouns("PERSON", "boy child=child/children clown cowboy fireman=firefighter girl man=man/men "
                 "person=person/people police=police_officer")

# --- animals --------------------------------------------------------------------------------
_nouns("ANIMAL", "alligator animal bee bird bug cat cow dog donkey duck elephant fish=fish/fish "
                 "frog giraffe goose=goose/geese hen horse kitty=kitty/kitties lion mouse=mouse/mice "
                 "owl pig puppy=puppy/puppies tiger wolf=wolf/wolves zebra")

# --- things ---------------------------------------------------------------------------------
_nouns("FOOD", "apple carrot", article="a")
_nouns("FOOD", "cereal chocolate food gum=gum icecream=ice_cream/ice_cream nuts=nuts/nuts "
               "frenchfries=french_fries/french_fries pizza=pizza/pizza", article="")
_nouns("FOOD", "snack", article="a")
_nouns("DRINK", "milk=milk/milk water=water/water", article="")
_nouns("TOY", "balloon doll puzzle toy")
_nouns("MEDIA", "book", tags=("read",))
_nouns("MEDIA", "story=story/stories", article="a", tags=("read",))
_nouns("MEDIA", "TV=TV/TVs", article="", tags=("watch",))
_nouns("MEDIA", "radio", tags=("listen",))
_nouns("VEHICLE", "airplane=plane boat car helicopter")
_nouns("CLOTHES", "hat jacket jeans=jeans/jeans mitten pajamas=pajamas/pajamas shirt shoe "
                  "underwear=underwear/underwear zipper", article="my")
_nouns("BODY", "arm cheek chin ear eye face feet=feet/feet finger hair=hair/hair head lips=lips/lips "
               "mouth nose tongue tooth=tooth/teeth", article="my")
_nouns("PLACE", "home=home outside=outside", article="")
_nouns("PLACE", "backyard bedroom farm pool room store")
_nouns("ACTIVITY", "bath shower potty")
_nouns("OBJECT", "bed chair closet drawer dryer flag flower garbage=garbage/garbage gift "
                 "glasswindow=window lamp=light napkin pen pencil penny=penny/pennies "
                 "refrigerator=fridge scissors=scissors/scissors stairs=stairs/stairs table "
                 "toothbrush=toothbrush/toothbrushes tree grass=grass/grass")
_nouns("WEATHER", "rain=rain/rain snow=snow/snow sun cloud moon")
LEX["lamp"].tags.add("switch")

# --- verbs ----------------------------------------------------------------------------------
_verb("blow", "blow", "blew", obj_prep="")
_verb("callonphone", "call", tags=("phone",))
_verb("clean", "clean")
_verb("close", "close", tags=("switch",))
_verb("cry", "cry", "cried")
_verb("cut", "cut", "cut", "cutting")
_verb("dance", "dance")
_verb("drink", "drink", "drank")
_verb("drop", "drop", "dropped", "dropping")
_verb("fall", "fall", "fell")
_verb("find", "find", "found")
_verb("give", "give", "gave")
_verb("go", "go", "went", obj_prep="to")
_verb("hate", "hate", stative=True)
_verb("have", "have", "had", "having", stative=True)
_verb("hear", "hear", "heard", stative=True)
_verb("hide", "hide", "hid")
_verb("jump", "jump")
_verb("kiss", "kiss")
_verb("like", "like", stative=True)
_verb("listen", "listen", obj_prep="to")
_verb("look", "look", obj_prep="at")
_verb("make", "make", "made")
_verb("nap", "nap", "napped", "napping")
_verb("open", "open", tags=("switch",))
_verb("pretend", "pretend")
_verb("read", "read", "read")
_verb("ride", "ride", "rode")
_verb("say", "say", "said")
_verb("see", "see", "saw", "seeing", stative=True)
_verb("sleep", "sleep", "slept")
_verb("smile", "smile")
_verb("stay", "stay", obj_prep="at")
_verb("talk", "talk", obj_prep="to")
_verb("taste", "taste")
_verb("think", "think", "thought", stative=True)
_verb("touch", "touch")
_verb("vacuum", "vacuum")
_verb("wait", "wait", obj_prep="for")
_verb("wake", "wake up", "woke up", "waking up")
_verb("dry", "dry", "dried")          # also an adjective, see ADJ_TOO

# --- adjectives -----------------------------------------------------------------------------
_simple("ADJ", "awake bad better cute dirty empty fast fine happy high hot hungry loud mad noisy "
               "old owie=hurt pretty quiet sad same sick sleepy sticky stuck thirsty wet yucky")
_simple("COLOR", "black blue brown green orange red white yellow")
ADJ_TOO = {"dry": "dry", "clean": "clean"}     # verbs that are also adjectives ("room clean")

# --- function words -------------------------------------------------------------------------
_simple("TIME", "yesterday tomorrow now later morning night time before after first")
_simple("QUANT", "all another any every many")
_simple("DEM", "that there")
_simple("PREP", "on into beside for up down")
_simple("CONJ", "because if")
_simple("QWORD", "where who why")
_simple("NEG", "no not")
_simple("MODAL", "can will haveto=have_to finish")
_simple("INTERJ", "hello bye thankyou=thank_you please yes shhh=shh")

TENSE = {"yesterday": "past", "before": "past", "tomorrow": "future", "later": "future",
         "now": "present"}
TIME_PHRASE = {"yesterday": "yesterday", "tomorrow": "tomorrow", "now": "now", "later": "later",
               "morning": "this morning", "night": "tonight", "before": "before",
               "after": "afterwards", "first": "first"}

NOUN_CATS = {"PERSON", "ANIMAL", "FOOD", "DRINK", "TOY", "MEDIA", "VEHICLE", "CLOTHES", "BODY",
             "PLACE", "ACTIVITY", "OBJECT", "WEATHER"}
ADJ_CATS = {"ADJ", "COLOR"}


def cat(word: str) -> str:
    w = LEX.get(word)
    return w.cat if w else "UNK"


def check(vocab) -> list[str]:
    """Vocabulary keys without a lexicon entry (should be none)."""
    return sorted(w for w in vocab if w not in LEX)
