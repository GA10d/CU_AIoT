"""Example sentences for the teaching mode, built only from the model's 250-word vocabulary.

Word order follows ASL gloss conventions (time first, question word last, no "is"/"the").
The vocabulary has no I/ME or YOU: MINEMY ("my") stands in for "I" and YOURSELF for "you".
Every word is a vocabulary key, so each one can be fetched from PopSign and recognised.
The vocabulary has no LIGHT / DARK / WANT / TURN-ON, so the lamp sentences are built around
LAMP, BLACK (dark) and ON / OPEN / CLOSE / FINISH, plus indirect ones (going to sleep).
The query sentences ask the device for the time, a location or the weather.
"""

from i18n import tr

# lamp action a sentence asks for (AIoT light control): on, off, brighter, dimmer
ACTIONS = {"on": ("💡", "开灯", "Light on"), "off": ("🌑", "关灯", "Light off"),
           "up": ("🔆", "调亮", "Brighter"), "down": ("🔅", "调暗", "Dimmer")}
# what a question sentence asks the device about
QUERIES = {"time": ("🕒", "时间", "Time"), "place": ("📍", "地点", "Place"), "weather": ("⛅", "天气", "Weather")}
TAGS = {**ACTIONS, **QUERIES}

LAMP_SENTENCES = [
    # (category, gloss words, meaning, lamp action)
    ("灯 · 好黑", ["room", "black"], "房间是黑的（好黑）", "on"),
    ("灯 · 好黑", ["not", "see"], "看不见", "on"),
    ("灯 · 好黑", ["night", "not", "see"], "天黑了，看不见", "on"),
    ("灯 · 好黑", ["bedroom", "black"], "卧室好黑", "on"),
    ("灯 · 开关", ["lamp", "please"], "请开灯", "on"),
    ("灯 · 开关", ["lamp", "on"], "开灯", "on"),
    ("灯 · 开关", ["lamp", "open"], "开灯", "on"),
    ("灯 · 开关", ["room", "black", "lamp", "please"], "好黑，请开灯", "on"),
    ("灯 · 开关", ["wake"], "起床了（当作开灯）", "on"),
    ("灯 · 开关", ["morning"], "早上了（当作开灯）", "on"),
    ("灯 · 开关", ["lamp", "close"], "关灯", "off"),
    ("灯 · 开关", ["lamp", "finish"], "灯不用了（关掉）", "off"),
    ("灯 · 开关", ["lamp", "not"], "不要灯了", "off"),
    ("灯 · 开关", ["all", "lamp", "close"], "把灯全关了", "off"),
    ("灯 · 开关", ["sleep"], "要睡觉了（当作关灯）", "off"),
    ("灯 · 开关", ["lamp", "up"], "把灯调亮", "up"),
    ("灯 · 开关", ["lamp", "down"], "把灯调暗 / 关掉", "down"),
    ("灯 · 间接关灯", ["sleepy", "go", "bed"], "困了，去睡觉", "off"),
    ("灯 · 间接关灯", ["night", "sleep"], "晚安，睡觉了", "off"),
    ("灯 · 间接关灯", ["nap", "now"], "现在要午睡", "off"),
    ("灯 · 间接关灯", ["shhh", "sleep"], "嘘，要睡了", "off"),
    ("灯 · 间接关灯", ["eye", "owie"], "眼睛疼（太刺眼）", "off"),
    ("灯 · 间接关灯", ["morning", "sun"], "早上了，有太阳（不用开灯）", "off"),
    ("灯 · 间接关灯", ["bye", "go", "outside"], "再见，出门了（离开时关灯）", "off"),
]

QUERY_SENTENCES = [
    # (category, gloss words, meaning, what it asks about)
    ("询问 · 时间", ["time"], "几点了？", "time"),
    ("询问 · 时间", ["now", "time"], "现在几点？", "time"),
    ("询问 · 地点", ["where"], "这是哪里？/ 在哪？", "place"),
    ("询问 · 地点", ["minemy", "where"], "我在哪？", "place"),
    ("询问 · 天气", ["outside", "rain"], "外面在下雨吗？", "weather"),
    ("询问 · 天气", ["tomorrow", "rain"], "明天会下雨吗？", "weather"),
    ("询问 · 天气", ["tomorrow", "snow"], "明天会下雪吗？", "weather"),
    ("询问 · 天气", ["outside", "hot"], "外面热吗？", "weather"),
    ("询问 · 天气", ["now", "sun"], "现在出太阳了吗？", "weather"),
    ("询问 · 天气", ["cloud"], "阴天吗？", "weather"),
    ("询问 · 天气", ["outside", "wet"], "外面是湿的吗（下过雨）？", "weather"),
]

_GENERAL = [
    # (category, gloss words, meaning)
    ("打招呼", ["hello", "grandma"], "奶奶好"),
    ("打招呼", ["fine", "thankyou"], "我很好，谢谢"),
    ("打招呼", ["bye", "later"], "再见，回头见"),
    ("需求", ["minemy", "hungry"], "我饿了"),
    ("需求", ["thirsty", "water", "please"], "渴了，请给我水"),
    ("需求", ["haveto", "potty"], "我要上厕所"),
    ("需求", ["sick", "head", "owie"], "生病了，头疼"),
    ("需求", ["wait", "please"], "请等一下"),
    ("疑问", ["dog", "where"], "狗在哪？"),
    ("疑问", ["that", "who"], "那是谁？"),
    ("疑问", ["why", "cry"], "为什么哭？"),
    ("疑问", ["yourself", "hungry"], "你饿吗？"),
    ("疑问", ["yourself", "like", "pizza"], "你喜欢披萨吗？"),
    ("感受", ["hesheit", "sad"], "他/她很难过"),
    ("感受", ["minemy", "dog", "cute"], "我的狗很可爱"),
    ("感受", ["like", "icecream", "hate", "carrot"], "喜欢冰淇淋，讨厌胡萝卜"),
    ("时间", ["yesterday", "rain"], "昨天下雨了"),
    ("时间", ["tomorrow", "weus", "go", "store"], "明天我们去商店"),
    ("时间", ["finish", "go", "home"], "做完了，回家"),
    ("连词", ["if", "rain", "weus", "stay", "home"], "如果下雨，我们就待在家"),
    ("连词", ["sad", "because", "dog", "sick"], "难过，因为狗病了"),
    ("描述", ["cat", "black"], "黑猫"),
    ("描述", ["sun", "hot"], "太阳很热"),
    ("描述", ["weus", "read", "story"], "我们读故事"),
    ("描述", ["dad", "callonphone"], "爸爸在打电话"),
    ("否定", ["no", "not", "like"], "不，不喜欢"),
]

# lamp sentences first (the AIoT demo), then the questions, then general ones (no tag)
SENTENCES = LAMP_SENTENCES + QUERY_SENTENCES + [(c, w, zh, None) for c, w, zh in _GENERAL]

# English UI: category names, and what each sentence means (the server's sentence text,
# gcp assets/sentences.py; test_home.py checks they match)
CATEGORY_EN = {"灯 · 好黑": "Light · it's dark", "灯 · 开关": "Light · on / off",
               "灯 · 间接关灯": "Light · off (indirect)", "询问 · 时间": "Ask · time",
               "询问 · 地点": "Ask · place", "询问 · 天气": "Ask · weather", "打招呼": "Greetings",
               "需求": "Needs", "疑问": "Questions", "感受": "Feelings", "时间": "Time",
               "连词": "If / because", "描述": "Descriptions", "否定": "Negation"}
MEANING_EN = {
    "room black": 'The room is dark.',
    "not see": "I can't see.",
    "night not see": "It's night, I can't see.",
    "bedroom black": 'The bedroom is dark.',
    "lamp please": 'Light, please.',
    "lamp on": 'Turn on the light.',
    "lamp open": 'Turn on the light.',
    "room black lamp please": "It's dark, please turn on the light.",
    "wake": "I'm awake.",
    "morning": 'Good morning!',
    "lamp close": 'Turn off the light.',
    "lamp finish": "I'm done with the light.",
    "lamp not": 'No light, please.',
    "all lamp close": 'Turn off all the lights.',
    "sleep": 'Time to sleep.',
    "lamp up": 'Make the light brighter.',
    "lamp down": 'Dim the light.',
    "sleepy go bed": "I'm sleepy, going to bed.",
    "night sleep": 'Good night, time to sleep.',
    "nap now": 'Nap time now.',
    "shhh sleep": 'Shh, going to sleep.',
    "eye owie": 'My eyes hurt, too bright.',
    "morning sun": 'Morning, the sun is up.',
    "bye go outside": "Bye, I'm going out.",
    "time": 'What time is it?',
    "now time": 'What time is it now?',
    "where": 'Where is this?',
    "minemy where": 'Where am I?',
    "outside rain": 'Is it raining outside?',
    "tomorrow rain": 'Will it rain tomorrow?',
    "tomorrow snow": 'Will it snow tomorrow?',
    "outside hot": 'Is it hot outside?',
    "now sun": 'Is it sunny now?',
    "cloud": 'Is it cloudy?',
    "outside wet": 'Is it wet outside?',
    "hello grandma": 'Hello, Grandma!',
    "fine thankyou": 'I am fine. Thank you!',
    "bye later": 'Bye, see you later!',
    "minemy hungry": 'I am hungry.',
    "thirsty water please": 'I am thirsty, I want to drink water, please.',
    "haveto potty": 'I have to go to the bathroom.',
    "sick head owie": 'I am sick, my head hurts.',
    "wait please": 'Please wait.',
    "dog where": 'Where is the dog?',
    "that who": 'Who is that?',
    "why cry": 'Why are you crying?',
    "yourself hungry": 'Are you hungry?',
    "yourself like pizza": 'Do you like pizza?',
    "hesheit sad": 'He/she is sad.',
    "minemy dog cute": 'My dog is cute.',
    "like icecream hate carrot": 'I like ice cream, but I hate carrots.',
    "yesterday rain": 'Yesterday it rained.',
    "tomorrow weus go store": 'Tomorrow we want to go to the store.',
    "finish go home": 'I already went home.',
    "if rain weus stay home": 'If it rains, we will stay home.',
    "sad because dog sick": 'I am sad because the dog is sick.',
    "cat black": 'The cat is black.',
    "sun hot": 'The sun is hot.',
    "weus read story": 'We want to read a story.',
    "dad callonphone": 'Dad is calling on the phone.',
    "no not like": "No, I don't like it.",
}


def category(c: str) -> str:
    return tr(c, CATEGORY_EN.get(c, c))


def meaning(words: list[str], zh: str) -> str:
    return tr(zh, MEANING_EN.get(" ".join(words), zh))


# how each vocabulary key is written in the sentence strip (ASL gloss, upper case)
GLOSS = {"hesheit": "HE/SHE", "weus": "WE", "minemy": "MY/I", "thankyou": "THANK-YOU",
         "haveto": "HAVE-TO", "callonphone": "CALL-ON-PHONE", "icecream": "ICE-CREAM",
         "yourself": "YOU"}


def gloss(word: str) -> str:
    return GLOSS.get(word, word.upper())


def action_icon(tag: str | None) -> str:
    return TAGS[tag][0] if tag else ""


def action_name(tag: str | None) -> str:
    return tr(TAGS[tag][1], TAGS[tag][2]) if tag else ""


def action_text(tag: str | None) -> str:
    return f"{TAGS[tag][0]} {action_name(tag)}" if tag else ""


def tag_tooltip(tag: str | None) -> str:
    """Hover text for the list icon: '灯：💡 开灯' or '询问：🕒 时间'."""
    if not tag:
        return ""
    return (tr("灯：", "Light: ") if tag in ACTIONS else tr("询问：", "Asks: ")) + action_text(tag)
