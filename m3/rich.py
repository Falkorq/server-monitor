"""Rich message helpers: Telegram Android Icons and HTML/plain rendering.

Telegram's rich messages support <h1>, <table bordered striped compact>,
<tg-emoji> and <tg-button>.  The custom emoji IDs are resolved at startup from
the public TgAndroidIcons pack; no literal standard emoji is used in the panel
markup.
"""
from __future__ import annotations

import html
import logging
import re

LOG = logging.getLogger("server-monitor")
STICKER_SET_NAME = "TgAndroidIcons"

# Semantic name -> ordinary fallback glyph, written as code points so the
# source stays free of literal standard emoji.
GLYPHS = {
    "shield": "\U0001F6E1",
    "check": "\u2705",
    "warn": "\u26A0\uFE0F",
    "cross": "\u274C",
    "refresh": "\U0001F504",
    "servers": "\U0001F465",
    "box": "\U0001F4E6",
    "server": "\U0001F4BB",
    "projects": "\U0001F5C2",
    "folder": "\U0001F4C1",
    "stats": "\U0001F4C8",
    "chart": "\U0001F4CA",
    "clock": "\U0001F553",
    "calendar": "\U0001F4C5",
    "settings": "\u2699",
    "panel": "\U0001F39B",
    "back": "\u2B05\uFE0F",
    "info": "\u2139\uFE0F",
    "trash": "\U0001F5D1",
    "cpu": "\U0001F4BB",
    "memory": "\U0001F4E6",
    "disk": "\U0001F4BE",
    "network": "\U0001F6DC",
    "ping": "\U0001F4F6",
    "temp": "\U0001F525",
    "bell": "\U0001F514",
    "plus": "\u2795",
}

PREMIUM = re.compile(r"<tg-emoji\b[^>]*>(.*?)</tg-emoji\s*>", re.I | re.S)
BUTTON = re.compile(r"<tg-button\b[^>]*>.*?</tg-button\s*>", re.I | re.S)
BUTTON_ROW = re.compile(r"</?tg-button-row\b[^>]*>", re.I)
CELL_END = re.compile(r"</t[dh]\s*>", re.I)
ROW_END = re.compile(r"</tr\s*>", re.I)
BLOCK_END = re.compile(r"</(?:p|h[1-6]|footer|blockquote|table)\s*>", re.I)
LINE_BREAK = re.compile(r"<br\s*/?>", re.I)
TAG = re.compile(r"<[^>]+>")


class RichEmoji:
    def __init__(self):
        self.ids: dict[str, str] = {}

    def load(self, telegram) -> None:
        try:
            result = telegram.call("getStickerSet", {"name": STICKER_SET_NAME}, timeout=20)
            stickers = result.get("stickers", []) if isinstance(result, dict) else []
            ids: dict[str, str] = {}
            for sticker in stickers:
                glyph = sticker.get("emoji")
                emoji_id = sticker.get("custom_emoji_id")
                if glyph and emoji_id:
                    ids.setdefault(glyph, str(emoji_id))
            self.ids = ids
            LOG.info("Загружено %s custom emoji из %s", len(ids), STICKER_SET_NAME)
        except Exception as error:
            LOG.warning("Не удалось загрузить %s: %s", STICKER_SET_NAME, error)

    def html(self, name: str) -> str:
        glyph = GLYPHS.get(name, "")
        emoji_id = self.ids.get(glyph)
        if not glyph:
            return ""
        if not emoji_id:
            return glyph
        return f'<tg-emoji emoji-id="{emoji_id}">{glyph}</tg-emoji>'

    def icon_id(self, name: str) -> str | None:
        return self.ids.get(GLYPHS.get(name, ""))


EMOJI = RichEmoji()


def e(name: str) -> str:
    return EMOJI.html(name)


def strip_premium(text: str) -> str:
    return PREMIUM.sub(r"\1", text)


def rich_to_plain(text: str) -> str:
    text = BUTTON.sub("", text)
    text = BUTTON_ROW.sub("", text)
    text = PREMIUM.sub(r"\1", text)
    text = CELL_END.sub(" · ", text)
    text = ROW_END.sub("\n", text)
    text = BLOCK_END.sub("\n", text)
    text = LINE_BREAK.sub("\n", text)
    text = TAG.sub("", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:3999].rstrip() + "…" if len(text) > 4000 else text


def rich_button(label: str, callback: str, *, icon: str | None = None, style: str | None = None) -> str:
    content = f"{e(icon)} {html.escape(label, quote=False)}" if icon else html.escape(label, quote=False)
    style_attr = f' style="{style}"' if style else ""
    return (f'<tg-button type="callback_data"{style_attr} '
            f'data="{html.escape(callback, quote=True)}">{content}</tg-button>')


def rich_row(*buttons: str) -> str:
    return "<tg-button-row>" + "".join(buttons) + "</tg-button-row>"


def rich_rows(rows) -> str:
    return "\n".join(rich_row(*(rich_button(*action[:2], icon=action[2] if len(action) > 2 else None,
                                              style=action[3] if len(action) > 3 else None)
                               for action in row))
                     for row in rows)
