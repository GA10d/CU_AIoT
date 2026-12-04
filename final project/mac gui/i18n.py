"""UI language for the monitor GUI: Chinese (default) or English (for demos).

    tr("连接", "Connect")             the string in the current language
    label(QLabel(), "历史", "History") set now, and again whenever the language changes
    on_change(fn)                     run fn now and after every language change
    set_lang("en")

Fixed texts (buttons, headings, check boxes, drawn labels) follow the switch at once;
status messages are written with tr() when they are produced, so they switch with their
next update.
"""

from __future__ import annotations

LANGS = {"zh": "中文", "en": "English"}
LANG = "zh"
_hooks: list = []


def tr(zh: str, en: str) -> str:
    return en if LANG == "en" else zh


def on_change(fn):
    _hooks.append(fn)
    fn()
    return fn


def label(widget, zh: str, en: str, method: str = "setText"):
    """widget.<method>(text in the current language), now and after each switch."""
    on_change(lambda: getattr(widget, method)(tr(zh, en)))
    return widget


def set_lang(lang: str):
    global LANG
    LANG = lang if lang in LANGS else "zh"
    for fn in list(_hooks):
        fn()


def hint(widget, zh: str, en: str):
    """A label's first text (e.g. "pick a word"): follows the switch only while it is still
    showing, not after the program has written something else there."""
    def apply():
        if widget.text() in ("", zh, en):
            widget.setText(tr(zh, en))
    on_change(apply)
    return widget
