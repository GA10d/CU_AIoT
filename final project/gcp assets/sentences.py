"""The sentences the home assistant understands, built only from the word model's vocabulary.

Each entry: gloss words (vocabulary keys, in ASL order), the English sentence shown on the
ESP32's OLED (ASCII only: the OLED font has no other glyphs), the Chinese meaning, and the
intent the sentence triggers:

    lamp:on / lamp:off / lamp:up / lamp:down     the lamp on the ESP32 (GPIO25 / A1)
    time                                         local time, from the ESP32's IP location
    place                                        city / region / coordinates
    weather:<what>                               current weather or tomorrow's forecast
    None                                         just show the sentence

The word lists match `mac gui/teach_sentences.py` (the teaching mode), which tests check.
"""

from __future__ import annotations

SENTENCES: list[dict] = []


def _add(group: str, rows: list[tuple]):
    for words, text, zh, intent in rows:
        SENTENCES.append({"id": len(SENTENCES), "group": group, "words": words.split(),
                          "text": text, "zh": zh, "intent": intent})


_add("lamp", [
    ("room black", "The room is dark.", "房间是黑的（好黑）", "lamp:on"),
    ("not see", "I can't see.", "看不见", "lamp:on"),
    ("night not see", "It's night, I can't see.", "天黑了，看不见", "lamp:on"),
    ("bedroom black", "The bedroom is dark.", "卧室好黑", "lamp:on"),
    ("lamp please", "Light, please.", "请开灯", "lamp:on"),
    ("lamp on", "Turn on the light.", "开灯", "lamp:on"),
    ("lamp open", "Turn on the light.", "开灯", "lamp:on"),
    ("room black lamp please", "It's dark, please turn on the light.", "好黑，请开灯", "lamp:on"),
    ("wake", "I'm awake.", "起床了（当作开灯）", "lamp:on"),
    ("morning", "Good morning!", "早上了（当作开灯）", "lamp:on"),
    ("lamp close", "Turn off the light.", "关灯", "lamp:off"),
    ("lamp finish", "I'm done with the light.", "灯不用了（关掉）", "lamp:off"),
    ("lamp not", "No light, please.", "不要灯了", "lamp:off"),
    ("all lamp close", "Turn off all the lights.", "把灯全关了", "lamp:off"),
    ("sleep", "Time to sleep.", "要睡觉了（当作关灯）", "lamp:off"),
    ("lamp up", "Make the light brighter.", "把灯调亮", "lamp:up"),
    ("lamp down", "Dim the light.", "把灯调暗 / 关掉", "lamp:down"),
    ("sleepy go bed", "I'm sleepy, going to bed.", "困了，去睡觉", "lamp:off"),
    ("night sleep", "Good night, time to sleep.", "晚安，睡觉了", "lamp:off"),
    ("nap now", "Nap time now.", "现在要午睡", "lamp:off"),
    ("shhh sleep", "Shh, going to sleep.", "嘘，要睡了", "lamp:off"),
    ("eye owie", "My eyes hurt, too bright.", "眼睛疼（太刺眼）", "lamp:off"),
    ("morning sun", "Morning, the sun is up.", "早上了，有太阳（不用开灯）", "lamp:off"),
    ("bye go outside", "Bye, I'm going out.", "再见，出门了（离开时关灯）", "lamp:off"),
])

_add("query", [
    ("time", "What time is it?", "几点了？", "time"),
    ("now time", "What time is it now?", "现在几点？", "time"),
    ("where", "Where is this?", "这是哪里？/ 在哪？", "place"),
    ("minemy where", "Where am I?", "我在哪？", "place"),
    ("outside rain", "Is it raining outside?", "外面在下雨吗？", "weather:rain_now"),
    ("tomorrow rain", "Will it rain tomorrow?", "明天会下雨吗？", "weather:rain_tomorrow"),
    ("tomorrow snow", "Will it snow tomorrow?", "明天会下雪吗？", "weather:snow_tomorrow"),
    ("outside hot", "Is it hot outside?", "外面热吗？", "weather:hot"),
    ("now sun", "Is it sunny now?", "现在出太阳了吗？", "weather:sun"),
    ("cloud", "Is it cloudy?", "阴天吗？", "weather:cloud"),
    ("outside wet", "Is it wet outside?", "外面是湿的吗（下过雨）？", "weather:wet"),
])

_add("general", [
    ("hello grandma", "Hello, Grandma!", "奶奶好", None),
    ("fine thankyou", "I'm fine, thank you.", "我很好，谢谢", None),
    ("bye later", "Bye, see you later.", "再见，回头见", None),
    ("minemy hungry", "I'm hungry.", "我饿了", None),
    ("thirsty water please", "I'm thirsty. Water, please.", "渴了，请给我水", None),
    ("haveto potty", "I need the bathroom.", "我要上厕所", None),
    ("sick head owie", "I'm sick, my head hurts.", "生病了，头疼", None),
    ("wait please", "Please wait.", "请等一下", None),
    ("dog where", "Where is the dog?", "狗在哪？", None),
    ("that who", "Who is that?", "那是谁？", None),
    ("why cry", "Why are you crying?", "为什么哭？", None),
    ("yourself hungry", "Are you hungry?", "你饿吗？", None),
    ("yourself like pizza", "Do you like pizza?", "你喜欢披萨吗？", None),
    ("hesheit sad", "He/she is sad.", "他/她很难过", None),
    ("minemy dog cute", "My dog is cute.", "我的狗很可爱", None),
    ("like icecream hate carrot", "I like ice cream, I hate carrots.", "喜欢冰淇淋，讨厌胡萝卜", None),
    ("yesterday rain", "It rained yesterday.", "昨天下雨了", None),
    ("tomorrow weus go store", "Tomorrow we go to the store.", "明天我们去商店", None),
    ("finish go home", "Done. Going home.", "做完了，回家", None),
    ("if rain weus stay home", "If it rains, we stay home.", "如果下雨，我们就待在家", None),
    ("sad because dog sick", "Sad, because the dog is sick.", "难过，因为狗病了", None),
    ("cat black", "A black cat.", "黑猫", None),
    ("sun hot", "The sun is hot.", "太阳很热", None),
    ("weus read story", "We read a story.", "我们读故事", None),
    ("dad callonphone", "Dad is on the phone.", "爸爸在打电话", None),
    ("no not like", "No, I don't like it.", "不，不喜欢", None),
])

# how a vocabulary key is written in ASL gloss (upper case)
GLOSS = {"hesheit": "HE/SHE", "weus": "WE", "minemy": "MY/I", "thankyou": "THANK-YOU",
         "haveto": "HAVE-TO", "callonphone": "CALL-ON-PHONE", "icecream": "ICE-CREAM",
         "yourself": "YOU"}


def gloss(word: str) -> str:
    return GLOSS.get(word, word.upper())
