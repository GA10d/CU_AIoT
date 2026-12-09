"""Tests for the sentence decoder and the smart-home endpoints. No network needed: the
time / place / weather lookups are replaced by a fake.

    python test_home.py
"""

import sys
import time
from pathlib import Path

from sentence_decoder import SentenceDecoder
from sentences import SENTENCES

failures = 0


def check(name: str, ok: bool, detail: str = ""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def sign(word, prob=0.9, *others, t=0.0):
    """A recognised sign: top-1 `word`, then (candidate, prob) pairs."""
    top = [{"word": word, "prob": prob}] + [{"word": w, "prob": p} for w, p in others]
    return {"word": word, "prob": prob, "top": top}


def texts(decisions):
    return [(d.text, d.reason) for d in decisions]


# --- the sentence table ------------------------------------------------------------------
vocab_file = Path(__file__).resolve().parent / "models" / "sign_to_prediction_index_map.json"
if vocab_file.exists():
    import json
    vocab = json.loads(vocab_file.read_text())
    missing = sorted({w for s in SENTENCES for w in s["words"] if w not in vocab})
    check("every sentence word is in the model vocabulary", not missing, str(missing))
check("sentences are unique", len({tuple(s["words"]) for s in SENTENCES}) == len(SENTENCES))
check("OLED text is ASCII", all(all(32 <= ord(c) < 127 for c in s["text"]) for s in SENTENCES))
teach = Path(__file__).resolve().parent.parent / "mac gui" / "teach_sentences.py"
if teach.exists():
    sys.path.insert(0, str(teach.parent))
    import teach_sentences
    tags = {"on": "lamp:on", "off": "lamp:off", "up": "lamp:up", "down": "lamp:down", "time": "time",
            "place": "place", "weather": "weather", None: None}
    ours = sorted((tuple(s["words"]), (s["intent"] or "").split(":")[0] if s["intent"] and not s["intent"].startswith("lamp") else s["intent"]) for s in SENTENCES)
    theirs = sorted((tuple(w), tags[a]) for _, w, _, a in teach_sentences.SENTENCES)
    check("same sentences and intents as the teaching mode", ours == theirs,
          str(set(ours) ^ set(theirs)))
    wrong = [s["words"] for s in SENTENCES if teach_sentences.MEANING_EN.get(" ".join(s["words"])) != s["text"]]
    check("the teaching mode's English meanings are the server's sentences", not wrong, str(wrong))

# --- decoder: typed sentences --------------------------------------------------------------
bad = [s["words"] for s in SENTENCES
       if [d.sentence for d in SentenceDecoder(SENTENCES).decode(s["words"])] != [s]]
check("every sentence decodes to itself", not bad, str(bad))

# --- decoder: streaming behaviour --------------------------------------------------------
d = SentenceDecoder(SENTENCES, gap=2.5)
check("LAMP alone waits", d.add(sign("lamp"), 0.0) == [] and d.pending == ["lamp"])
out = d.add(sign("on"), 1.0)
check("LAMP ON completes at once", texts(out) == [("Turn on the light.", "complete")], str(texts(out)))

d = SentenceDecoder(SENTENCES, gap=2.5)
check("MORNING waits (could become MORNING SUN)", d.add(sign("morning"), 0.0) == [])
check("no decision before the pause", d.tick(2.0) is None)
check("still signing: no decision", d.tick(5.0, active=True) is None)
check("pause ends it: Good morning", texts([d.tick(5.0)]) == [("Good morning!", "gap")])

d = SentenceDecoder(SENTENCES)
d.add(sign("morning"), 0.0)
check("MORNING SUN", texts(d.add(sign("sun"), 1.0)) == [("Morning, the sun is up.", "complete")])

# a rest between the signs of an action (logged 2026-12-04 on pi1: STICKY? LAMP, ~5 s with the
# hands down, PLEASE): LAMP alone means nothing yet, so the decoder waits longer than `gap`
d = SentenceDecoder(SENTENCES, gap=2.5, prefix_gap=6.0)
d.add(sign("sticky", 0.016), 6.0)
d.add(sign("lamp", 0.878), 9.5)
waited = [d.tick(9.5 + k * 0.2) for k in range(1, 23)]          # hands down until ~14.0
check("LAMP waits through a 4.5 s rest", not any(waited) and d.pending == ["sticky", "lamp"])
check("  (the hands go up for PLEASE: no decision)", d.tick(15.0, active=True) is None)
out = d.add(sign("please", 0.508), 15.5)
check("  then STICKY? LAMP PLEASE turns the light on", [(o.text, o.intent) for o in out]
      == [("Light, please.", "lamp:on")], str(texts(out)))
d = SentenceDecoder(SENTENCES, gap=2.5, prefix_gap=6.0)
d.add(sign("lamp", 0.9), 0.0)
check("  LAMP alone still ends after prefix_gap", d.tick(5.0) is None and d.tick(6.1) is not None)
d = SentenceDecoder(SENTENCES, gap=2.5, prefix_gap=6.0)
d.add(sign("dog"), 0.0)
check("  other signs keep the short pause", d.tick(2.6) is not None)

# SLEEP split between near-identical signs (logged 2026-12-04: sleep 37%, sleepy 29%, nap 18%)
d = SentenceDecoder(SENTENCES)
d.add(sign("sleep", 0.368, ("sleepy", 0.29), ("nap", 0.18), ("wolf", 0.02)), 0.0)
out = d.tick(3.0)
check("SLEEP / SLEEPY / NAP pool -> Time to sleep (lamp off)",
      out is not None and (out.text, out.intent) == ("Time to sleep.", "lamp:off"), str(texts([out])))
# ... and the noise signs around it (logged: jeans 1%, sleep 44%, vacuum 2%)
d = SentenceDecoder(SENTENCES)
d.add(sign("jeans", 0.01), 0.0)
d.add(sign("sleep", 0.437, ("sleepy", 0.2), ("nap", 0.1)), 1.0)
d.add(sign("vacuum", 0.018), 2.0)
out = d.tick(5.0)
check("  noise signs around it are skipped", out is not None and out.text == "Time to sleep.",
      str(texts([out])))
# a lone unsure SLEEP without its look-alikes is still not enough for a one-word sentence
d = SentenceDecoder(SENTENCES)
d.add(sign("sleep", 0.37, ("wolf", 0.2), ("pretty", 0.1)), 0.0)
out = d.tick(3.0) or d.tick(7.0)        # (it may start SLEEPY GO BED: the longer pause)
check("  an unsure SLEEP alone is still rejected", out is not None and out.text is None, str(texts([out])))
# only noise: dropped quietly
d = SentenceDecoder(SENTENCES)
d.add(sign("beside", 0.029), 0.0)
out = d.tick(3.0)
check("only noise -> dropped (reason noise)", out is not None and out.reason == "noise" and out.text is None)
check("pooled words do not change typed sentences",
      texts(SentenceDecoder(SENTENCES).decode(["nap", "now"])) == [("Nap time now.", "complete")])

# second candidate: OUTSIDE recognised as "cat", RAIN fine -> context fixes it
d = SentenceDecoder(SENTENCES)
d.add(sign("cat", 0.55, ("outside", 0.3), ("dog", 0.05)), 0.0)
out = d.add(sign("rain", 0.8), 1.0)
check("2nd candidate fixed by context (CAT->OUTSIDE RAIN)", texts(out) == [("Is it raining outside?", "complete")],
      str(texts(out)))

# a doubtful stray sign inside a sentence is skipped; a clear one was meant
d = SentenceDecoder(SENTENCES)
out = d.add(sign("lamp"), 0.0) + d.add(sign("yes", 0.3, ("no", 0.2)), 0.0) + d.add(sign("please"), 0.0)
out += [d.flush()] if d.pending else []
check("a doubtful stray sign is skipped (LAMP yes? PLEASE)", texts(out)[-1][0] == "Light, please.", str(texts(out)))
d = SentenceDecoder(SENTENCES)
out = d.add(sign("cat"), 0.0) + d.add(sign("sleep"), 1.0) + ([d.flush()] if d.pending else [])
check("a clear extra sign is not skipped (CAT SLEEP is not the lamp's SLEEP)",
      [(o.text, o.intent) for o in out] == [("The cat is sleeping.", None)], str(texts(out)))

# a skipped word in a long sentence, finished by the pause
d = SentenceDecoder(SENTENCES)
for w in ("room", "lamp", "please"):
    d.add(sign(w), 0.0)
out = d.tick(10.0)
check("a missed word (ROOM _ LAMP PLEASE)", texts([out]) == [("It's dark, please turn on the light.", "gap")],
      str(texts([out])))

# two sentences without a pause
d = SentenceDecoder(SENTENCES)
out = []
for w in ("now", "time", "lamp", "close"):
    out += d.add(sign(w), 0.0)
check("two sentences back to back", texts(out) == [("What time is it now?", "complete"),
                                                   ("Turn off the light.", "complete")], str(texts(out)))

# no template: the grammar writes the sentence
d = SentenceDecoder(SENTENCES)
out = d.add(sign("dog"), 0.0) + d.add(sign("hungry"), 0.0) + ([d.flush()] if d.pending else [])
check("no template -> grammar (DOG HUNGRY)", [(o.text, o.source) for o in out] ==
      [("The dog is hungry.", "grammar")], str(texts(out)))
for words, want in [("yesterday pizza", "Yesterday I ate pizza."),
                    ("tomorrow pizza", "Tomorrow I want to eat pizza."),
                    ("where mom", "Where is Mom?"),
                    ("minemy hungry pizza", "I am hungry, I want to eat pizza."),
                    ("weus go store", "We want to go to the store.")]:
    got = texts(SentenceDecoder(SENTENCES).decode(words.split()))
    check(f"grammar: {words.upper()}", got == [(want, "flush")], str(got))
d = SentenceDecoder(SENTENCES)
out = []
for w in ("dog", "hungry", "lamp", "on"):
    out += d.add(sign(w), 0.0)
check("a free sentence, then an action (DOG HUNGRY | LAMP ON)",
      [(o.text, o.intent) for o in out] == [("The dog is hungry.", None), ("Turn on the light.", "lamp:on")],
      str(texts(out)))

# context picks the candidate: DRINK + (milk 0.4 / mitten 0.45) -> milk
d = SentenceDecoder(SENTENCES)
d.add(sign("drink", 0.9), 0.0)
d.add(sign("mitten", 0.45, ("milk", 0.4)), 1.0)
out = d.flush()
check("word order picks the 2nd candidate (DRINK MITTEN? -> MILK)", out.text == "I want to drink milk.", out.text)

# a doubtful lone sign is not a sentence
d = SentenceDecoder(SENTENCES)
out = d.add(sign("dog", 0.3, ("cat", 0.25)), 0.0) + ([d.flush()] if d.pending else [])
check("a doubtful lone sign -> nothing", [o.text for o in out] == [None], str(texts(out)))

# one-word sentences need a confident sign
d = SentenceDecoder(SENTENCES)
# (not SLEEPY as the runner-up: SLEEP / SLEEPY / NAP pool their probability)
out = d.add(sign("sleep", 0.3, ("wolf", 0.25)), 0.0) + ([d.flush()] if d.pending else [])
check("a doubtful one-word sentence is not accepted", len(out) == 1 and out[0].sentence is None, str(texts(out)))

# --- Home + Flask endpoints ------------------------------------------------------------
import app as server  # noqa: E402

answers = []


def fake_answer(intent, ip):
    answers.append((intent, ip))
    return {"title": intent.upper()[:16], "lines": ["fake answer"]}


server.home.answer = fake_answer
c = server.app.test_client()

r = c.get("/home/poll", query_string={"after": -1, "lamp": 0}, environ_base={"REMOTE_ADDR": "8.8.8.8"})
check("ESP32 first poll: no old commands", r.status_code == 200 and r.json["commands"] == [], str(r.json))
seq = r.json["seq"]

r = c.post("/home/words", json={"text": "lamp please"})
check("POST /home/words lamp please", r.status_code == 200 and r.json["decisions"][0]["intent"] == "lamp:on",
      str(r.json))
ESP = {"REMOTE_ADDR": "8.8.8.8"}
r = c.get("/home/poll", query_string={"after": seq, "lamp": 0}, environ_base=ESP)
cmds = r.json["commands"]
check("ESP32 gets lamp on + a screen", [x["type"] for x in cmds] == ["lamp", "screen"] and cmds[0]["action"] == "on",
      str(cmds))
check("screen shows the sentence", cmds[1]["pages"][0]["title"] == "LIGHT ON" and
      cmds[1]["pages"][0]["text"] == "Light, please.", str(cmds[1]))
seq = r.json["seq"]

r = c.post("/home/words", json={"text": "outside rain"})
for _ in range(50):
    if answers:
        break
    time.sleep(0.05)
time.sleep(0.1)
r = c.get("/home/poll", query_string={"after": seq}, environ_base=ESP)
cmds = r.json["commands"]
check("weather sentence: sentence page, then the answer",
      len(cmds) == 2 and cmds[0]["pages"][1].get("placeholder") and cmds[1].get("then")
      and cmds[1]["pages"][0]["lines"] == ["fake answer"], str(cmds))
check("answer looked up for the ESP32's IP", answers and answers[-1] == ("weather:rain_now", "8.8.8.8"), str(answers))

r = c.post("/home/words", json={"text": "lamp fly"})
check("unknown word -> 400", r.status_code == 400, str(r.json))
r = c.post("/home/command", json={"lamp": "off"})
check("POST /home/command lamp off", r.status_code == 200)
r = c.get("/home/state")
check("GET /home/state", r.status_code == 200 and r.json["esp32"] and r.json["esp32"][0]["online"], str(r.json)[:200])

# live signs through the same path the stream uses
seq = c.get("/home/poll", query_string={"after": -1}).json["seq"]
server.home.on_sign("pi-test", sign("lamp"))
server.home.on_sign("pi-test", sign("close"))
cmds = c.get("/home/poll", query_string={"after": seq}).json["commands"]
check("live signs LAMP CLOSE -> lamp off", [x.get("action") for x in cmds if x["type"] == "lamp"] == ["off"]
      and cmds[0]["pages"][0]["title"] == "SIGNING...", str(cmds)[:300])
r = c.post("/home/words", json={"text": "yesterday pizza"})
cmds = c.get("/home/poll", query_string={"after": seq}).json["commands"]
check("a free sentence goes to the OLED as text", r.json["decisions"][0]["source"] == "grammar" and
      cmds[-1]["pages"][0] == {"title": "YESTERDAY PIZZA", "text": "Yesterday I ate pizza.", "hold": 8},
      str(cmds[-1]))
# signed wrong: reset drops the sentence in progress
server.home.on_sign("pi-test", sign("dog"))
server.home.on_sign("pi-test", sign("hungry"))
st = c.get("/home/state").json
check("state shows the sentence in progress and its English", st["pending"].get("pi-test") == ["dog", "hungry"]
      and st["preview"].get("pi-test") == "The dog is hungry.", str(st["pending"]) + str(st.get("preview")))
seq = c.get("/home/poll", query_string={"after": -1}).json["seq"]
r = c.post("/home/reset", json={})
cmds = c.get("/home/poll", query_string={"after": seq}).json["commands"]
check("POST /home/reset drops it", r.json["dropped"] == {"pi-test": ["dog", "hungry"]}
      and not c.get("/home/state").json["pending"] and cmds[-1]["pages"][0]["title"] == "RESET", str(r.json))
server.home.on_sign("pi-test", sign("lamp"))
server.home.on_sign("pi-test", sign("close"))
check("after a reset the next signs start a new sentence",
      server.home.last["pi-test"]["text"] == "Turn off the light.", str(server.home.last.get("pi-test")))
server.home.on_sign("mac-teach", sign("lamp"))
check("teaching-mode clips are ignored", "mac-teach" not in server.home.state()["pending"])

print()
print("all passed" if not failures else f"{failures} FAILED")
sys.exit(1 if failures else 0)
