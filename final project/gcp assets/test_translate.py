"""Tests for the rule-based gloss -> English translator (translate.py, lexicon.py).

    python test_translate.py
"""

import json
import random
import sys
from pathlib import Path

from lexicon import LEX, check as lexicon_check
from translate import translate

failures = 0


def check(name: str, ok: bool, detail: str = ""):
    global failures
    failures += not ok
    if not ok or "-v" in sys.argv:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


vocab_file = Path(__file__).resolve().parent / "models" / "sign_to_prediction_index_map.json"
if vocab_file.exists():
    vocab = json.loads(vocab_file.read_text())
    check("every vocabulary word has a lexicon entry", not lexicon_check(vocab), str(lexicon_check(vocab)))
    check("no lexicon entry outside the vocabulary", not set(LEX) - set(vocab), str(set(LEX) - set(vocab)))

CASES = """
yesterday pizza                 | Yesterday I ate pizza.
tomorrow pizza                  | Tomorrow I want to eat pizza.
pizza                           | I want to eat pizza.
now pizza                       | I want to eat pizza now.
yesterday apple                 | Yesterday I ate an apple.
yesterday drink milk            | Yesterday I drank milk.
milk                            | I want to drink milk.
yesterday TV                    | Yesterday I watched TV.
radio                           | I want to listen to the radio.
car                             | I want to ride in the car.
tomorrow pajamas                | Tomorrow I want to wear my pajamas.
yesterday bath                  | Yesterday I took a bath.
haveto potty                    | I have to go to the bathroom.
many balloon                    | I want to play with many balloons.
yesterday go store              | Yesterday I went to the store.
go home                         | I want to go home.
minemy sleepy go bed            | I am sleepy, I want to go to bed.
tomorrow weus go store          | Tomorrow we want to go to the store.
yesterday minemy see elephant   | Yesterday I saw an elephant.
finish go home                  | I already went home.
minemy finish read book         | I already read the book.
minemy can jump                 | I can jump.
minemy not can jump             | I can't jump.
haveto clean room               | I have to clean the room.
yesterday minemy fall down      | Yesterday I fell down.
mom give minemy apple           | Mom is giving me an apple.
dad callonphone                 | Dad is calling on the phone.
dog jump                        | The dog is jumping.
yesterday dog jump              | Yesterday the dog jumped.
hesheit like pizza              | He/she likes pizza.
minemy like dog                 | I like dogs.
not like carrot                 | I don't like carrots.
no not like                     | No, I don't like it.
like icecream hate carrot       | I like ice cream, but I hate carrots.
yesterday go store see elephant | Yesterday I went to the store and I saw an elephant.
minemy hungry                   | I am hungry.
minemy hungry pizza             | I am hungry, I want to eat pizza.
thirsty water please            | I am thirsty, I want to drink water, please.
not hungry                      | I am not hungry.
tomorrow minemy happy           | Tomorrow I will be happy.
yesterday minemy sick           | Yesterday I was sick.
dog cute                        | The dog is cute.
minemy dog cute                 | My dog is cute.
cat black                       | The cat is black.
black cat                       | A black cat.
room dirty                      | The room is dirty.
mom home                        | Mom is home.
book on table                   | The book is on the table.
cat on bed                      | The cat is on the bed.
head owie                       | My head hurts.
yesterday minemy feet owie      | Yesterday my feet hurt.
sick head owie                  | I am sick, my head hurts.
yesterday rain                  | Yesterday it rained.
tomorrow snow                   | Tomorrow it will snow.
outside hot                     | It is hot outside.
now sun                         | It is sunny now.
cloud                           | It is cloudy.
yesterday rain weus stay home   | Yesterday it rained, so we stayed home.
if rain weus stay home          | If it rains, we will stay home.
if sick stay home               | If I am sick, I will stay home.
if rain minemy sad              | If it rains, I will be sad.
sad because dog sick            | I am sad because the dog is sick.
yourself like pizza             | Do you like pizza?
like pizza yourself             | Do you like pizza?
yourself hungry                 | Are you hungry?
yourself go outside             | Do you want to go outside?
yesterday yourself go outside   | Did you go outside yesterday?
tomorrow yourself go store      | Will you go to the store tomorrow?
dog where                       | Where is the dog?
where mom                       | Where is Mom?
where minemy shoe               | Where is my shoe?
where go                        | Where are you going?
yesterday where go              | Where did you go yesterday?
that who                        | Who is that?
who cry                         | Who is crying?
yesterday who cry               | Who cried yesterday?
why cry                         | Why are you crying?
why yourself sad                | Why are you sad?
time                            | What time is it?
now time                        | What time is it now?
tomorrow grandma                | Tomorrow I want to see Grandma.
yesterday grandpa               | Yesterday I saw Grandpa.
open lamp                       | I want to turn on the light.
close TV                        | I want to turn off the TV.
hello grandma                   | Hello, Grandma!
fine thankyou                   | I am fine. Thank you!
bye later                       | Bye, see you later!
yes please                      | Yes, please.
wait please                     | Please wait.
water please                    | Water, please.
morning                         | Good morning!
night                           | Good night!
finish                          | I'm done.
"""

for line in CASES.strip().splitlines():
    gloss, want = (x.strip() for x in line.split("|"))
    got = translate(gloss.split())
    check(gloss.upper(), got == want, f"got {got!r}, want {want!r}")

# never crashes, always ASCII (the OLED font), and something for every single sign
random.seed(0)
keys = list(LEX)
bad = []
for w in keys:
    t = translate([w])
    if not t or not t.isascii():
        bad.append((w, t))
check("every single sign gives an ASCII sentence", not bad, str(bad[:10]))
crashed = []
for _ in range(5000):
    ws = random.sample(keys, random.randint(1, 6))
    try:
        t = translate(ws)
        assert t.isascii()
    except Exception as e:  # noqa: BLE001
        crashed.append((ws, repr(e)))
check("5000 random sign sequences translate without errors", not crashed, str(crashed[:5]))

print(f"{len(CASES.strip().splitlines())} sentences checked")
print("all passed" if not failures else f"{failures} FAILED")
sys.exit(1 if failures else 0)
