"""Example sentences for the teaching mode, built only from the model's 250-word vocabulary.

Word order follows ASL gloss conventions (time first, question word last, no "is"/"the").
The vocabulary has no I/ME or YOU: MINEMY ("my") stands in for "I" and YOURSELF for "you".
Every word is a vocabulary key, so each one can be fetched from PopSign and recognised.
The vocabulary has no LIGHT / DARK / WANT / TURN-ON, so the lamp sentences are built around
LAMP, BLACK (dark) and ON / OPEN / CLOSE / FINISH, plus indirect ones (going to sleep).
The query sentences ask the device for the time, a location or the weather.
"""

# lamp action a sentence asks for (AIoT light control): on, off, brighter, dimmer
ACTIONS = {"on": ("💡", "开灯"), "off": ("🌑", "关灯"), "up": ("🔆", "调亮"), "down": ("🔅", "调暗")}
# what a question sentence asks the device about
QUERIES = {"time": ("🕒", "时间"), "place": ("📍", "地点"), "weather": ("⛅", "天气")}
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

# how each vocabulary key is written in the sentence strip (ASL gloss, upper case)
GLOSS = {"hesheit": "HE/SHE", "weus": "WE", "minemy": "MY/I", "thankyou": "THANK-YOU",
         "haveto": "HAVE-TO", "callonphone": "CALL-ON-PHONE", "icecream": "ICE-CREAM",
         "yourself": "YOU"}


def gloss(word: str) -> str:
    return GLOSS.get(word, word.upper())


def action_icon(tag: str | None) -> str:
    return TAGS[tag][0] if tag else ""


def action_text(tag: str | None) -> str:
    return " ".join(TAGS[tag]) if tag else ""


def tag_tooltip(tag: str | None) -> str:
    """Hover text for the list icon: '灯：💡 开灯' or '询问：🕒 时间'."""
    if not tag:
        return ""
    return ("灯：" if tag in ACTIONS else "询问：") + action_text(tag)
