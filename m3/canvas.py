"""Material 3 Expressive cards for the two-server dashboard."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from io import BytesIO
from math import cos, pi, radians, sin
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from metrics import MOSCOW, core_count

W = 1080
SCALE = 2

BG = "#F3F4FB"
SURFACE = "#FCFCFF"
SURFACE_2 = "#F6F7FE"
TILE = "#FFFFFF"
BORDER = "#D7DDF3"
SOFT_BORDER = "#E3E7F6"
INK = "#141622"
MUTED = "#6D7387"
FAINT = "#A3A9BB"
PRIMARY = "#2444EF"
PRIMARY_DEEP = "#142CB8"
PRIMARY_SOFT = "#E7EAFF"
SKY = "#DCE8FF"
LAVENDER = "#E9E5FF"
MINT = "#DDF5E8"
MINT_INK = "#168A58"
PEACH = "#FFE8DA"
PEACH_INK = "#A55B12"
LILAC = "#EAE5FF"
LILAC_INK = "#5B3FD6"
ROSE = "#F45B78"
ROSE_SOFT = "#FFE3E9"
AMBER = "#AE6500"
AMBER_SOFT = "#FFF0D2"
RED = "#C92F45"
RED_SOFT = "#FFE3E8"

TONES = {
    "ok": (MINT_INK, MINT, MINT_INK),
    "warn": (AMBER, AMBER_SOFT, AMBER),
    "down": (RED, RED_SOFT, RED),
    "idle": (MUTED, "#EEF0F7", MUTED),
}

FONT_DIR = Path(__file__).with_name("assets") / "fonts"
FONT_PATH = FONT_DIR / "Onest-Variable.ttf"


@lru_cache(maxsize=256)
def font(size, weight=400):
    size = max(1, int(round(size)))
    if FONT_PATH.is_file():
        face = ImageFont.truetype(str(FONT_PATH), size)
        try:
            face.set_variation_by_axes([int(weight)])
        except Exception:
            pass
        return face
    candidates = (
        ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf")
        if weight >= 700 else ("C:/Windows/Fonts/arial.ttf",)
    )
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))


def mix(first, second, amount):
    a, b = rgb(first), rgb(second)
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def hexcolor(color):
    return "#" + "".join(f"{part:02x}" for part in color)


def gib(value):
    return f"{value / 2**30:.1f} ГиБ".replace(".", ",") if value is not None else "—"


def percent(value):
    return f"{value:.0f}%" if value is not None else "—"


def speed(value):
    if value is None:
        return "—"
    units = "МиБ/с" if value >= 2**20 else "КиБ/с"
    return f"{value / (2**20 if value >= 2**20 else 1024):.1f} {units}".replace(".", ",")


def uptime(seconds):
    if seconds is None:
        return "—"
    minutes = seconds // 60
    if minutes >= 1440:
        return f"{minutes // 1440} д {minutes // 60 % 24} ч"
    if minutes >= 60:
        return f"{minutes // 60} ч {minutes % 60} мин"
    return f"{minutes} мин"


def moscow_time(at, with_date=False):
    moment = datetime.fromtimestamp(max(0, at), MOSCOW)
    return moment.strftime("%d.%m %H:%M" if with_date else "%H:%M")


class Canvas:
    def __init__(self, height):
        self.width, self.height = W, height
        self.image = Image.new("RGB", (W * SCALE, height * SCALE), BG)
        self.draw = ImageDraw.Draw(self.image)

    def u(self, value):
        return int(round(value * SCALE))

    def text(self, x, y, value, size=24, weight=400, color=INK, anchor="lt"):
        self.draw.text((self.u(x), self.u(y)), str(value), font=font(size * SCALE, weight),
                       fill=color, anchor=anchor)

    def text_width(self, value, size, weight=400):
        return self.draw.textlength(str(value), font=font(size * SCALE, weight)) / SCALE

    def ellipsize(self, value, max_width, size, weight=400):
        value = str(value)
        if self.text_width(value, size, weight) <= max_width:
            return value
        suffix = "…"
        low, high = 0, len(value)
        while low < high:
            middle = (low + high + 1) // 2
            if self.text_width(value[:middle] + suffix, size, weight) <= max_width:
                low = middle
            else:
                high = middle - 1
        return value[:low].rstrip() + suffix

    def tracked(self, x, y, value, size=16, weight=700, color=PRIMARY, tracking=1.6, anchor="lt"):
        face = font(size * SCALE, weight)
        widths = [self.draw.textlength(char, font=face) for char in value]
        total = sum(widths) + tracking * SCALE * max(0, len(value) - 1)
        if anchor == "rt":
            cursor = self.u(x) - total
        elif anchor == "mt":
            cursor = self.u(x) - total / 2
        else:
            cursor = self.u(x)
        for char, width in zip(value, widths):
            self.draw.text((cursor, self.u(y)), char, font=face, fill=color, anchor="lt")
            cursor += width + tracking * SCALE
        return total / SCALE

    def rounded(self, x1, y1, x2, y2, radius, fill=None, outline=None, width=1):
        self.draw.rounded_rectangle(
            (self.u(x1), self.u(y1), self.u(x2), self.u(y2)), radius=self.u(radius),
            fill=fill, outline=outline, width=max(1, self.u(width)) if outline else 0,
        )

    def circle(self, cx, cy, radius, fill=None, outline=None, width=1):
        self.draw.ellipse((self.u(cx - radius), self.u(cy - radius), self.u(cx + radius), self.u(cy + radius)),
                          fill=fill, outline=outline, width=max(1, self.u(width)) if outline else 0)

    def line(self, points, fill, width=2):
        self.draw.line([(self.u(x), self.u(y)) for x, y in points], fill=fill,
                       width=max(1, self.u(width)), joint="curve")

    def polygon(self, points, fill=None, outline=None):
        self.draw.polygon([(self.u(x), self.u(y)) for x, y in points], fill=fill, outline=outline)

    def blob(self, cx, cy, radius, fill, wobble=0.09, lobes=3, phase=0.0):
        points = []
        for index in range(240):
            angle = 2 * pi * index / 240
            length = radius * (1 + wobble * sin(lobes * angle + phase)
                               + 0.35 * wobble * sin(2 * lobes * angle + phase * 1.7))
            points.append((cx + length * cos(angle), cy + length * sin(angle)))
        self.polygon(points, fill=fill)

    def scallop(self, cx, cy, radius, fill, amplitude=0.04, lobes=13, phase=-pi / 2):
        points = []
        for index in range(280):
            angle = 2 * pi * index / 280
            length = radius * (1 + amplitude * cos(lobes * angle + phase))
            points.append((cx + length * cos(angle), cy + length * sin(angle)))
        self.polygon(points, fill=fill)

    def ring(self, cx, cy, radius, width, value, track, color=PRIMARY, color2="#7E9AFF", start=-90):
        box = (self.u(cx - radius), self.u(cy - radius), self.u(cx + radius), self.u(cy + radius))
        self.draw.arc(box, start, 359.9, fill=track, width=self.u(width))
        if value is None or value <= 0:
            return
        value = min(100, max(0, value))
        end = start + 360 * value / 100
        segments = max(2, int(72 * value / 100))
        for index in range(segments):
            angle = start + (end - start) * index / segments
            next_angle = start + (end - start) * (index + 1) / segments + 0.45
            self.draw.arc(box, angle, next_angle, fill=hexcolor(mix(color, color2, index / segments)),
                          width=self.u(width))
        for angle, fill in ((start, color), (end, hexcolor(mix(color, color2, 1)))):
            x = cx + radius * cos(radians(angle))
            y = cy + radius * sin(radians(angle))
            self.circle(x, y, width / 2, fill=fill)

    def gradient_circle(self, cx, cy, radius, top, bottom):
        first = self.u(cy - radius)
        last = self.u(cy + radius)
        for py in range(first, last):
            y = py / SCALE
            delta = y - cy
            if abs(delta) >= radius:
                continue
            extent = (radius * radius - delta * delta) ** 0.5
            color = hexcolor(mix(top, bottom, (y - (cy - radius)) / (2 * radius)))
            self.draw.line([(self.u(cx - extent), py), (self.u(cx + extent), py)], fill=color, width=1)

    def bar(self, x, y, width, height, value, color, track="#E6EAF7"):
        self.rounded(x, y, x + width, y + height, height / 2, fill=track)
        if value is not None and value > 0:
            self.rounded(x, y, x + max(height, width * min(100, value) / 100), y + height,
                         height / 2, fill=color)

    def chip_width(self, value, *, icon_name=None, size=16, weight=600, dot=None):
        text_width = self.text_width(str(value), size, weight)
        icon_width = 18 if icon_name else 0
        gap = 8 if icon_name else 0
        dot_width = 12 if dot is not None else 0
        dot_gap = 7 if dot is not None else 0
        return 28 + dot_width + dot_gap + icon_width + gap + text_width

    def chip(self, x, y, value, *, icon_name=None, height=36, fill="none", border=SOFT_BORDER,
             text_color=MUTED, icon_color=None, size=16, weight=600, dot=None, radius=None):
        value = str(value)
        text_width = self.text_width(value, size, weight)
        icon_width = 18 if icon_name else 0
        gap = 8 if icon_name else 0
        dot_width = 12 if dot is not None else 0
        dot_gap = 7 if dot is not None else 0
        padding = 14
        width = padding * 2 + dot_width + dot_gap + icon_width + gap + text_width
        fill = fill if fill != "none" else None
        self.rounded(x, y, x + width, y + height, radius if radius is not None else height / 2,
                     fill=fill, outline=border, width=1)
        cursor = x + padding
        if dot is not None:
            self.circle(cursor + 5, y + height / 2, 4, fill=dot)
            cursor += dot_width + dot_gap
        if icon_name:
            self.icon(icon_name, cursor + 9, y + height / 2, 17, icon_color or text_color, 1.7)
            cursor += icon_width + gap
        self.text(cursor, y + height / 2, value, size, weight, text_color, anchor="lm")
        return width

    def badge(self, x, y, value, *, fill=MINT, color=MINT_INK, size=15, weight=700,
              padding=14, height=34, dot=None, anchor="lt", border=None):
        text_width = self.text_width(value, size, weight)
        width = padding * 2 + text_width + (16 if dot else 0)
        left = x if anchor == "lt" else x - width
        self.rounded(left, y, left + width, y + height, height / 2, fill=fill, outline=border, width=1)
        cursor = left + padding
        if dot:
            self.circle(cursor + 4, y + height / 2, 4, fill=dot)
            cursor += 16
        self.text(cursor, y + height / 2, value, size, weight, color, anchor="lm")
        return width

    def status(self, x, y, label, tone="ok", size=22, weight=600, max_width=310):
        foreground, background, dot = TONES.get(tone, TONES["idle"])
        label = self.ellipsize(label, max_width, size, weight)
        self.circle(x + 5, y, 5, fill=dot)
        self.circle(x + 5, y, 10, outline=dot, width=1)
        self.text(x + 22, y, label, size, weight, foreground if tone != "idle" else MUTED, anchor="lm")

    def icon(self, name, cx, cy, size, color, width=1.8):
        d, s = self.draw, size
        w = max(1, self.u(width))

        def point(x, y):
            return self.u(cx + x * s), self.u(cy + y * s)

        def line(x1, y1, x2, y2):
            d.line([point(x1, y1), point(x2, y2)], fill=color, width=w)

        def box(x1, y1, x2, y2, radius=0.08, outline=True, fill=None):
            d.rounded_rectangle(
                (self.u(cx + x1 * s), self.u(cy + y1 * s), self.u(cx + x2 * s), self.u(cy + y2 * s)),
                radius=self.u(radius * s), outline=color if outline else None, fill=fill, width=w,
            )

        if name == "cpu":
            box(-0.32, -0.32, 0.32, 0.32, 0.09)
            box(-0.12, -0.12, 0.12, 0.12, 0.03)
            for offset in (-0.19, 0, 0.19):
                line(offset, -0.44, offset, -0.32)
                line(offset, 0.32, offset, 0.44)
                line(-0.44, offset, -0.32, offset)
                line(0.32, offset, 0.44, offset)
        elif name == "memory":
            box(-0.38, -0.25, 0.38, 0.2, 0.06)
            for offset in (-0.2, 0, 0.2):
                line(offset, -0.25, offset, 0.2)
            for offset in (-0.26, -0.09, 0.09, 0.26):
                line(offset, 0.2, offset, 0.34)
        elif name == "disk":
            d.arc((self.u(cx - 0.32 * s), self.u(cy - 0.36 * s),
                   self.u(cx + 0.32 * s), self.u(cy - 0.12 * s)), 0, 360, fill=color, width=w)
            line(-0.32, -0.24, -0.32, 0.18)
            line(0.32, -0.24, 0.32, 0.18)
            d.arc((self.u(cx - 0.32 * s), self.u(cy + 0.02 * s),
                   self.u(cx + 0.32 * s), self.u(cy + 0.3 * s)), 0, 180, fill=color, width=w)
            d.arc((self.u(cx - 0.32 * s), self.u(cy - 0.26 * s),
                   self.u(cx + 0.32 * s), self.u(cy - 0.02 * s)), 0, 180, fill=color, width=w)
        elif name == "ping":
            for radius in (0.2, 0.37, 0.54):
                d.arc((self.u(cx - radius * s), self.u(cy - radius * s + 0.28 * s),
                       self.u(cx + radius * s), self.u(cy + radius * s + 0.28 * s)),
                      205, 335, fill=color, width=w)
            self.circle(cx, cy + 0.3 * s, 0.055 * s, fill=color)
        elif name == "clock":
            self.circle(cx, cy, 0.38 * s, outline=color, width=width)
            line(0, -0.2, 0, 0.04)
            line(0, 0.04, 0.16, 0.13)
        elif name == "pin":
            self.circle(cx, cy - 0.12 * s, 0.27 * s, fill=color)
            self.polygon([(cx - 0.18 * s, cy + 0.02 * s), (cx, cy + 0.43 * s),
                          (cx + 0.18 * s, cy + 0.02 * s)], fill=color)
            self.circle(cx, cy - 0.12 * s, 0.09 * s, fill=BG)
        elif name in ("down", "up"):
            if name == "down":
                line(0, -0.3, 0, 0.24)
                line(-0.16, 0.09, 0, 0.28)
                line(0.16, 0.09, 0, 0.28)
            else:
                line(0, 0.3, 0, -0.24)
                line(-0.16, -0.09, 0, -0.28)
                line(0.16, -0.09, 0, -0.28)
        elif name == "server":
            box(-0.34, -0.42, 0.34, 0.42, 0.09)
            for bay in (-0.24, 0, 0.24):
                line(-0.22, bay, 0.14, bay)
                self.circle(cx + 0.23 * s, cy + bay * s, 0.035 * s, fill=color)
        elif name == "heart":
            self.circle(cx - 0.16 * s, cy - 0.1 * s, 0.2 * s, fill=color)
            self.circle(cx + 0.16 * s, cy - 0.1 * s, 0.2 * s, fill=color)
            self.polygon([(cx - 0.34 * s, cy - 0.02 * s), (cx, cy + 0.36 * s),
                          (cx + 0.34 * s, cy - 0.02 * s)], fill=color)
        elif name == "spark":
            self.polygon([(cx, cy - 0.44 * s), (cx + 0.1 * s, cy - 0.1 * s), (cx + 0.44 * s, cy),
                          (cx + 0.1 * s, cy + 0.1 * s), (cx, cy + 0.44 * s), (cx - 0.1 * s, cy + 0.1 * s),
                          (cx - 0.44 * s, cy), (cx - 0.1 * s, cy - 0.1 * s)], fill=color)
        elif name == "check":
            line(-0.32, 0.02, -0.08, 0.26)
            line(-0.08, 0.26, 0.34, -0.28)
        elif name == "warn":
            self.polygon([(cx, cy - 0.4 * s), (cx + 0.42 * s, cy + 0.32 * s),
                          (cx - 0.42 * s, cy + 0.32 * s)], outline=color)
            line(0, -0.18, 0, 0.08)
            d.ellipse((self.u(cx - 0.03 * s), self.u(cy + 0.16 * s),
                       self.u(cx + 0.03 * s), self.u(cy + 0.22 * s)), fill=color)
        elif name == "globe":
            self.circle(cx, cy, 0.4 * s, outline=color, width=width)
            d.ellipse((self.u(cx - 0.17 * s), self.u(cy - 0.4 * s),
                       self.u(cx + 0.17 * s), self.u(cy + 0.4 * s)), outline=color, width=w)
            line(-0.38, 0, 0.38, 0)
        elif name == "stats":
            for x, top in ((-0.24, 0.04), (0, -0.22), (0.24, -0.06)):
                line(x, 0.32, x, top)
        elif name == "layers":
            box(-0.3, -0.28, 0.3, 0.02, 0.06)
            box(-0.3, -0.08, 0.3, 0.22, 0.06)
            box(-0.3, 0.12, 0.3, 0.4, 0.06)
        elif name == "temp":
            d.rounded_rectangle((self.u(cx - 0.1 * s), self.u(cy - 0.4 * s),
                                 self.u(cx + 0.1 * s), self.u(cy + 0.12 * s)),
                                radius=self.u(0.1 * s), outline=color, width=w)
            self.circle(cx, cy + 0.24 * s, 0.2 * s, outline=color, width=width)
            line(0, -0.24, 0, 0.1)
        elif name == "loss":
            self.circle(cx, cy, 0.4 * s, outline=color, width=width)
            line(-0.22, 0.22, 0.22, -0.22)
        elif name == "bolt":
            self.polygon([(cx + 0.06 * s, cy - 0.42 * s), (cx - 0.26 * s, cy + 0.04 * s),
                          (cx - 0.02 * s, cy + 0.04 * s), (cx - 0.08 * s, cy + 0.42 * s),
                          (cx + 0.26 * s, cy - 0.06 * s), (cx + 0.02 * s, cy - 0.06 * s)], fill=color)
        elif name == "refresh":
            d.arc((self.u(cx - 0.34 * s), self.u(cy - 0.34 * s),
                   self.u(cx + 0.34 * s), self.u(cy + 0.34 * s)), 30, 320, fill=color, width=w)
            line(0.34, -0.2, 0.34, 0.04)
            line(0.34, -0.2, 0.12, -0.2)

    def png(self):
        output = BytesIO()
        self.image.resize((W, self.height), Image.Resampling.LANCZOS).save(output, format="PNG", optimize=True)
        return output.getvalue()


def outer(canvas, height):
    canvas.rounded(40, 40, W - 40, height - 40, 56, fill=SURFACE, outline=BORDER, width=1.4)


def _header_blobs(canvas):
    canvas.blob(952, 132, 73, SKY, 0.12, 3, 0.4)
    canvas.blob(874, 94, 23, LAVENDER, 0.1, 4, 1.2)
    canvas.circle(1012, 236, 7, fill=ROSE)
    canvas.circle(1004, 246, 2.5, fill=ROSE)
    canvas.blob(820, 250, 22, MINT, 0.16, 3, 2.0)


def _footer(canvas, height, updated_at, label="замер раз в минуту"):
    canvas.icon("heart", 86, height - 66, 15, ROSE, 1.2)
    canvas.text(107, height - 66, f"обновлено {moscow_time(updated_at)} МСК · {label}",
                17, 500, MUTED, anchor="lm")
    canvas.tracked(1000, height - 70, "SERVER MONITOR", 12, 700, FAINT, 1.4, anchor="rt")


def _avatar(canvas, cx, cy, value, index, tone):
    palette = (SKY, LAVENDER, MINT, PEACH)
    canvas.scallop(cx, cy, 112, "#CAD9FF", 0.035, 13, -pi / 2)
    canvas.scallop(cx, cy, 103, palette[index % len(palette)], 0.035, 13, -pi / 2)
    canvas.circle(cx, cy, 86, fill=TILE)
    canvas.gradient_circle(cx, cy, 82, "#FFFFFF", "#EDF2FF")
    canvas.blob(cx - 2, cy + 10, 48, "#E5EBFF", 0.07, 3, 0.8)
    canvas.ring(cx, cy, 91, 9, value, "#E4E8F8", PRIMARY, "#88A2FF")
    canvas.icon("server", cx, cy - 3, 58, PRIMARY, 2.1)
    for bay, led in ((-0.24, MINT_INK), (0, AMBER), (0.24, ROSE)):
        canvas.circle(cx + 0.23 * 58, cy - 3 + bay * 58, 2.8, fill=led)
    canvas.icon("spark", cx + 58, cy - 62, 20, "#8EA7FF", 1)
    canvas.circle(cx - 88, cy - 52, 15, fill=MINT)
    canvas.circle(cx + 74, cy + 48, 5, fill=ROSE)
    foreground, background, dot = TONES.get(tone, TONES["idle"])
    label = "онлайн" if tone in ("ok", "warn") else ("офлайн" if tone == "down" else "нет данных")
    canvas.badge(cx - 76, cy + 79, label, fill=TILE, color=foreground, size=14, weight=700,
                 height=32, dot=dot, border=SOFT_BORDER)


def _stat_tile(canvas, x, y, width, height, label, value, icon_name, color, background,
               fraction=None, sub=None):
    canvas.rounded(x, y, x + width, y + height, 25, fill=TILE, outline="#E5E8F5", width=1)
    canvas.circle(x + 37, y + 45, 21, fill=background)
    canvas.icon(icon_name, x + 37, y + 45, 19, color, 1.6)
    canvas.text(x + 67, y + 20, label, 14, 600, MUTED)
    canvas.text(x + 67, y + 38, value, 26, 800, INK)
    if sub:
        canvas.text(x + 67, y + 70, canvas.ellipsize(sub, width - 82, 11.5, 500), 11.5, 500, FAINT)
    if fraction is not None:
        canvas.bar(x + 67, y + height - 16, width - 84, 5, fraction, color)


def _server_card(canvas, x, y, width, height, entry, index):
    sample = entry.get("sample")
    tone = entry.get("status", {}).get("tone", "idle")
    canvas.rounded(x, y, x + width, y + height, 40, fill=SURFACE_2, outline=SOFT_BORDER, width=1.2)
    canvas.text(x + width - 30, y + 2, f"{index + 1:02d}", 132, 800, "#EAEEFB", anchor="rt")
    value = sample.get("cpu") if sample else None
    _avatar(canvas, x + 150, y + 150, value, index, tone)

    canvas.tracked(x + 292, y + 42, f"СЕРВЕР {index + 1:02d}", 16, 700, PRIMARY, 2.1)
    name = canvas.ellipsize(entry.get("name") or f"сервер {index + 1:02d}", width - 340, 56, 800)
    canvas.text(x + 292, y + 68, name, 56, 800, INK)
    label = entry.get("status", {}).get("label", "нет данных")
    canvas.status(x + 292, y + 160, label, tone, 22, 600, width - 340)

    cursor = x + 292
    limit = x + width - 34
    tagline = entry.get("tagline")
    if tagline:
        width_available = limit - cursor
        if canvas.chip_width(tagline, icon_name="pin", size=15.5) > width_available:
            tagline = canvas.ellipsize(tagline, width_available - 60, 15.5, 500)
        chip_width = canvas.chip_width(tagline, icon_name="pin", size=15.5)
        if chip_width <= width_available:
            canvas.chip(cursor, y + 194, tagline, icon_name="pin", size=15.5)
            cursor += chip_width + 8
    if sample:
        for value, icon_name in ((uptime(sample.get("uptime")), "clock"),
                                 (f"{sample['ping']:.0f} мс" if sample.get("ping") is not None else "—", "ping"),
                                 (f"{sample['temperature']:.0f} °C" if sample.get("temperature") is not None else "", "temp")):
            if not value:
                continue
            chip_width = canvas.chip_width(value, icon_name=icon_name, size=15.5)
            if cursor + chip_width <= limit:
                canvas.chip(cursor, y + 194, value, icon_name=icon_name, size=15.5)
                cursor += chip_width + 8

    tiles_x, tiles_y, tiles_h = x + 30, y + 296, 104
    gap = 13
    tile_width = (width - 60 - gap * 3) / 4
    data = [
        ("CPU", percent(sample.get("cpu") if sample else None), "cpu", PRIMARY, PRIMARY_SOFT,
         sample.get("cpu") if sample else None,
         f"{core_count(sample)} vCPU" if sample and core_count(sample) else "нет данных"),
        ("память", percent(sample.get("ram") if sample else None), "memory", MINT_INK, MINT,
         sample.get("ram") if sample else None,
         f"свободно {gib(sample.get('ram_free'))}" if sample else "нет данных"),
        ("диск", percent(sample.get("disk") if sample else None), "disk", PEACH_INK, PEACH,
         sample.get("disk") if sample else None,
         f"свободно {gib(sample.get('disk_free'))}" if sample else "нет данных"),
        ("пинг", f"{sample['ping']:.0f} мс" if sample and sample.get("ping") is not None else "—",
         "ping", LILAC_INK, LILAC, None,
         f"потери {percent(sample.get('loss'))}" if sample and sample.get("loss") is not None else "нет данных"),
    ]
    for tile_index, (label, value_text, icon_name, color, background, fraction, sub) in enumerate(data):
        _stat_tile(canvas, tiles_x + tile_index * (tile_width + gap), tiles_y, tile_width, tiles_h,
                   label, value_text, icon_name, color, background, fraction, sub)


def overview_panel(servers, updated_at):
    count = max(1, len(servers))
    card_height = 438
    gap = 22
    header = 300
    footer = 92
    height = header + count * card_height + (count - 1) * gap + footer + 40
    canvas = Canvas(height)
    outer(canvas, height)
    _header_blobs(canvas)

    canvas.badge(80, 70, "SERVER MONITOR", fill=PRIMARY_SOFT, color=PRIMARY, size=13, weight=700,
                 padding=14, height=32, dot=PRIMARY, border=None)
    online = sum(1 for entry in servers if entry.get("online"))
    warned = any(entry.get("status", {}).get("tone") == "warn" for entry in servers)
    has_samples = any(entry.get("sample") for entry in servers)
    tone = ("idle" if not has_samples else
            "ok" if online == count and not warned else ("warn" if online == count else "down"))
    foreground, background, dot = TONES[tone]
    label = "первый замер" if not has_samples else f"{online} / {count} онлайн"
    canvas.badge(1000, 70, label, fill=background, color=foreground, size=14, weight=700,
                 padding=14, height=32, dot=dot, anchor="rt")

    title = "мои серверы." if count != 1 else "мой сервер."
    canvas.text(80, 116, title, 82, 800, INK)
    subtitle = ("два VPS под присмотром · обновление раз в минуту" if count == 2 else
                f"{count} VPS под присмотром · обновление раз в минуту")
    canvas.text(80, 218, canvas.ellipsize(subtitle, 760, 24, 500), 24, 500, MUTED)

    for index, entry in enumerate(servers or [{"name": "сервер 01", "status": {"tone": "idle", "label": "нет данных"}}]):
        _server_card(canvas, 80, header + index * (card_height + gap), 920, card_height, entry, index)

    _footer(canvas, height, updated_at)
    return canvas.png()


def _load_chart(canvas, x, y, width, height, series, end, *, daily=False):
    left, right = x + 70, x + width - 28
    top, bottom = y + 82, y + height - 48
    start = end - 86400
    for value in (0, 25, 50, 75, 100):
        level = bottom - (bottom - top) * value / 100
        canvas.line([(left, level), (right, level)], "#EDF0F9", 1)
        canvas.text(left - 12, level, f"{value}%", 13, 500, FAINT, anchor="rm")
    previous_day = None
    for index in range(5):
        ix = left + (right - left) * index / 4
        at = start + 86400 * index / 4
        moment = datetime.fromtimestamp(max(0, at), MOSCOW)
        if index not in (0, 4):
            canvas.line([(ix, top), (ix, bottom)], "#F0F2FA", 1)
        canvas.text(ix, bottom + 13, moment.strftime("%H:%M"), 13, 500, FAINT, anchor="mt")
        if moment.date() != previous_day:
            canvas.text(ix, bottom + 33, moment.strftime("%d.%m"), 11, 500, FAINT, anchor="mt")
        previous_day = moment.date()

    prepared = []
    for key, color, fill_alpha in (("cpu", PRIMARY, 0.86), ("ram", MINT_INK, 0.88)):
        segments, points, previous = [], [], None
        for item in series:
            at, value = item.get("at"), item.get(key)
            if at is None or not start <= at <= end:
                continue
            if value is None or (previous is not None and at - previous > 360):
                if len(points) > 1:
                    segments.append(points)
                points = []
            if value is not None:
                px = left + (right - left) * (at - start) / 86400
                py = bottom - (bottom - top) * max(0, min(100, value)) / 100
                points.append((px, py))
            previous = at
        if len(points) > 1:
            segments.append(points)
        prepared.append((segments, color, fill_alpha))
    for segments, color, fill_alpha in prepared:
        fill = hexcolor(mix(color, "#FFFFFF", fill_alpha))
        for points in segments:
            for first, second in zip(points, points[1:]):
                steps = max(1, int(second[0] - first[0]))
                for step in range(steps + 1):
                    px = first[0] + step
                    if second[0] == first[0]:
                        py = second[1]
                    else:
                        ratio = (px - first[0]) / (second[0] - first[0])
                        py = first[1] + (second[1] - first[1]) * ratio
                    canvas.line([(px, py), (px, bottom)], fill, 1.2)
    for segments, color, fill_alpha in prepared:
        for points in segments:
            canvas.line(points, color, 4)
            for px, py in (points[0], points[-1]):
                canvas.circle(px, py, 3, fill=color)
    if not series:
        canvas.text((left + right) / 2, (top + bottom) / 2, "нет замеров", 18, 500, FAINT, anchor="mm")


def _cores_card(canvas, x, y, width, height, sample):
    canvas.rounded(x, y, x + width, y + height, 34, fill=TILE, outline=SOFT_BORDER, width=1)
    canvas.text(x + 28, y + 24, "ядра", 24, 700, INK)
    count = core_count(sample) if sample else 0
    canvas.text(x + width - 28, y + 30, f"{count} vCPU" if count else "—", 15, 500, FAINT, anchor="rt")
    cores = (sample.get("cores") or [])[:16] if sample else []
    if not cores:
        canvas.text(x + 28, y + 78, "нет замеров по ядрам", 16, 500, FAINT)
        return
    columns = 2 if len(cores) <= 8 else 4
    rows = (len(cores) + columns - 1) // columns
    cell_width = (width - 56) / columns
    cell_height = min(70, (height - 92) / max(1, rows))
    for index, value in enumerate(cores):
        column, row = index % columns, index // columns
        cx = x + 28 + column * cell_width
        cy = y + 76 + row * cell_height
        canvas.text(cx, cy, f"vCPU {index + 1}", 12, 500, MUTED)
        canvas.text(cx + cell_width - 16, cy, percent(value), 12, 700, INK, anchor="rt")
        canvas.bar(cx, cy + 22, cell_width - 16, 5, value, PRIMARY)


def _network_card(canvas, x, y, width, height, sample):
    canvas.rounded(x, y, x + width, y + height, 34, fill=TILE, outline=SOFT_BORDER, width=1)
    canvas.text(x + 28, y + 24, "сеть", 24, 700, INK)
    rows = [
        ("down", "приём", speed(sample.get("rx")) if sample else "—", PRIMARY, PRIMARY_SOFT),
        ("up", "отдача", speed(sample.get("tx")) if sample else "—", MINT_INK, MINT),
        ("ping", "задержка", f"{sample['ping']:.0f} мс" if sample and sample.get("ping") is not None else "—",
         LILAC_INK, LILAC),
        ("loss", "потери", percent(sample.get("loss")) if sample else "—", PEACH_INK, PEACH),
    ]
    for index, (icon_name, label, value, color, background) in enumerate(rows):
        cy = y + 78 + index * 40
        canvas.circle(x + 43, cy, 16, fill=background)
        canvas.icon(icon_name, x + 43, cy, 15, color, 1.6)
        canvas.text(x + 68, cy, label, 15, 500, MUTED, anchor="lm")
        canvas.text(x + width - 28, cy, value, 16, 700, INK, anchor="rm")


def server_panel(entry, series, date, *, daily=False, projects_label=None):
    sample = entry.get("sample")
    tone = entry.get("status", {}).get("tone", "idle")
    endpoints = (sample.get("endpoints") or []) if sample else []
    extra = 54 if endpoints else 0
    height = 1360 + extra
    canvas = Canvas(height)
    outer(canvas, height)
    canvas.blob(990, 120, 58, SKY, 0.12, 3, 0.8)
    canvas.circle(1032, 206, 5, fill=ROSE)

    canvas.tracked(80, 74, "СЕРВЕР 01 · ДЕТАЛИ" if entry.get("index", 0) == 0 else f"СЕРВЕР {entry.get('index', 0) + 1:02d} · ДЕТАЛИ",
                   13, 700, PRIMARY, 1.8)
    canvas.text(1000, 72, date, 16, 500, FAINT, anchor="rt")
    name = canvas.ellipsize(entry.get("name") or "сервер", 760, 72, 800)
    canvas.text(80, 104, name, 72, 800, INK)
    label = entry.get("status", {}).get("label", "нет данных")
    pill_width = canvas.chip(80, 202, label, dot=TONES.get(tone, TONES["idle"])[2],
                             fill=TONES.get(tone, TONES["idle"])[1], border=None,
                             text_color=TONES.get(tone, TONES["idle"])[0], size=15, weight=700, height=34)
    cursor = 80 + pill_width + 10
    limit = 968
    if entry.get("tagline"):
        width_available = limit - cursor
        tagline = entry["tagline"]
        if canvas.chip_width(tagline, icon_name="pin", size=14.5) > width_available:
            tagline = canvas.ellipsize(tagline, max(30, width_available - 60), 14.5, 500)
        chip_width = canvas.chip_width(tagline, icon_name="pin", size=14.5)
        if cursor + chip_width <= limit:
            canvas.chip(cursor, 202, tagline, icon_name="pin", size=14.5, height=34)
            cursor += chip_width + 8
    if sample:
        for value, icon_name in ((f"uptime {uptime(sample.get('uptime'))}", "clock"),
                                 (f"{sample['temperature']:.0f} °C" if sample.get("temperature") is not None else "", "temp")):
            if not value:
                continue
            chip_width = canvas.chip_width(value, icon_name=icon_name, size=14.5)
            if cursor + chip_width <= limit:
                canvas.chip(cursor, 202, value, icon_name=icon_name, size=14.5, height=34)
                cursor += chip_width + 8
    if projects_label:
        chip_width = canvas.chip_width(projects_label, icon_name="layers", size=14.5)
        if cursor + chip_width <= limit:
            canvas.chip(cursor, 202, projects_label, icon_name="layers", size=14.5, height=34)

    canvas.rounded(80, 276, 1000, 576, 40, fill=SURFACE_2, outline=SOFT_BORDER, width=1.2)
    value = sample.get("cpu") if sample else None
    canvas.ring(276, 426, 108, 15, value, "#E4E8F8", PRIMARY, "#88A2FF")
    canvas.text(276, 400, percent(value), 68, 800, INK, anchor="mm")
    canvas.text(276, 446, "CPU", 16, 700, FAINT, anchor="mm")
    canvas.text(276, 468, f"{core_count(sample)} vCPU" if sample and core_count(sample) else "нет данных",
                12, 500, FAINT, anchor="mm")

    metrics = [
        ("память", sample.get("ram") if sample else None, MINT_INK,
         f"{percent(sample.get('ram') if sample else None)} · свободно {gib(sample.get('ram_free')) if sample else '—'}"),
        ("диск", sample.get("disk") if sample else None, PEACH_INK,
         f"{percent(sample.get('disk') if sample else None)} · свободно {gib(sample.get('disk_free')) if sample else '—'}"),
        ("подкачка", sample.get("swap") if sample else None, LILAC_INK,
         f"{percent(sample.get('swap') if sample else None)}" if sample and sample.get("swap") is not None else "отключена"),
    ]
    for index, (label, metric, color, detail) in enumerate(metrics):
        row = 318 + index * 70
        canvas.text(470, row, label, 17, 600, MUTED)
        canvas.text(966, row, detail, 16, 700, INK, anchor="rt")
        canvas.bar(470, row + 31, 496, 10, metric, color)
    top = (sample.get("top") or {}).get("ram") if sample else None
    footer_note = f"самый большой процесс: {top['name']} · {gib(top['ram'])}" if top else "данные о процессах недоступны"
    canvas.text(470, 526, canvas.ellipsize(footer_note, 496, 14, 500), 14, 500, FAINT)

    canvas.rounded(80, 600, 1000, 950, 38, fill=TILE, outline=SOFT_BORDER, width=1.2)
    canvas.text(112, 626, "нагрузка за сутки" if daily else "нагрузка за 24 часа", 26, 700, INK)
    canvas.chip(760, 624, "CPU", fill=TILE, border=SOFT_BORDER, dot=PRIMARY, size=13, height=30)
    canvas.chip(850, 624, "RAM", fill=TILE, border=SOFT_BORDER, dot=MINT_INK, size=13, height=30)
    _load_chart(canvas, 80, 600, 920, 350, series, sample["at"] if sample else 0, daily=daily)

    _cores_card(canvas, 80, 974, 460, 250, sample)
    _network_card(canvas, 560, 974, 440, 250, sample)

    if endpoints:
        cursor = 80
        canvas.tracked(80, 1250, "ПРОВЕРКИ", 12, 700, FAINT, 1.5)
        cursor = 180
        for endpoint in endpoints[:4]:
            tone_endpoint = "ok" if endpoint.get("ok") else "down"
            foreground, background, dot = TONES[tone_endpoint]
            if endpoint.get("ok"):
                status_text = (f"{endpoint['status']} · {endpoint['ms']} мс" if endpoint.get("status")
                               else f"{endpoint['ms']} мс")
            else:
                status_text = "не отвечает"
            label = f"{endpoint['name']} · {status_text}"
            width = canvas.chip_width(label, size=13, dot=dot)
            if cursor + width > 1000:
                break
            canvas.chip(cursor, 1242, label, dot=dot, fill=TILE, text_color=foreground, size=13, height=30)
            cursor += width + 8

    canvas.icon("heart", 86, height - 66, 15, ROSE, 1.2)
    updated = (moscow_time(sample["at"]) + " МСК") if sample else date
    canvas.text(107, height - 66,
                f"обновлено {updated} · без перезагрузки {uptime(sample.get('uptime')) if sample else '—'}",
                17, 500, MUTED, anchor="lm")
    canvas.tracked(1000, height - 70, sample.get("hostname", "") if sample else "", 12, 700, FAINT, 1.2, anchor="rt")
    return canvas.png()


def peaks_panel(entries, date, *, title="пики.", subtitle="максимальные значения за 24 часа · время по Москве", updated_at=None):
    count = max(1, len(entries))
    row_height = 236
    gap = 18
    height = 40 + 250 + count * row_height + (count - 1) * gap + 78 + 40
    canvas = Canvas(height)
    outer(canvas, height)
    _header_blobs(canvas)
    canvas.badge(80, 70, "ЗА СУТКИ", fill=PRIMARY_SOFT, color=PRIMARY, size=13, weight=700,
                 padding=14, height=32, dot=PRIMARY)
    canvas.text(1000, 72, date, 15, 500, FAINT, anchor="rt")
    canvas.text(80, 116, title, 78, 800, INK)
    canvas.text(80, 212, canvas.ellipsize(subtitle, 820, 22, 500), 22, 500, MUTED)

    headers = (("CPU", "cpu", PRIMARY, PRIMARY_SOFT), ("память", "ram", MINT_INK, MINT),
               ("диск", "disk", PEACH_INK, PEACH), ("подкачка", "swap", LILAC_INK, LILAC))
    for index, entry in enumerate(entries):
        y = 290 + index * (row_height + gap)
        canvas.rounded(80, y, 1000, y + row_height, 36, fill=SURFACE_2, outline=SOFT_BORDER, width=1.2)
        peaks = entry.get("peaks", {})
        tone = entry.get("status", {}).get("tone", "idle")
        foreground, background, dot = TONES.get(tone, TONES["idle"])
        canvas.circle(108, y + 44, 5, fill=dot)
        canvas.circle(108, y + 44, 10, outline=dot, width=1)
        canvas.text(126, y + 28, canvas.ellipsize(entry.get("name") or "сервер", 240, 26, 800), 26, 800, INK)
        canvas.text(108, y + 76, canvas.ellipsize(f"сервер {index + 1:02d} · {entry.get('tagline') or 'без описания'}",
                                                  250, 14, 500), 14, 500, MUTED)
        cpu_peak = peaks.get("cpu")
        note = (f"пик CPU {percent(cpu_peak.get('cpu'))} · {moscow_time(cpu_peak['at'], True)} МСК"
                if cpu_peak else "пиков пока нет")
        canvas.text(108, y + 110, canvas.ellipsize(note, 250, 14, 500), 14, 500, FAINT)
        capacity = entry.get("capacity") or {}
        canvas.text(108, y + 158, canvas.ellipsize(capacity.get("line", ""), 250, 13, 500), 13, 500, FAINT)
        canvas.text(108, y + 184, canvas.ellipsize(entry.get("projects_label", ""), 250, 13, 500), 13, 500, FAINT)
        tile_x = 390
        tile_width = (578 - 24) / 4
        for tile_index, (label, key, color, color_background) in enumerate(headers):
            px = tile_x + tile_index * (tile_width + 8)
            py = y + 46
            peak = peaks.get(key)
            canvas.rounded(px, py, px + tile_width, py + 142, 24, fill=TILE, outline="#E5E8F5", width=1)
            canvas.circle(px + 28, py + 30, 15, fill=color_background)
            canvas.icon("cpu" if key == "cpu" else "memory" if key == "ram" else "disk" if key == "disk" else "refresh",
                        px + 28, py + 30, 14, color, 1.5)
            canvas.text(px + 16, py + 56, label, 12, 500, MUTED)
            canvas.text(px + 16, py + 74, percent(peak.get(key) if peak else None), 28, 800, INK)
            when = moscow_time(peak["at"], True) if peak else "нет замеров"
            canvas.text(px + 16, py + 114, when, 11, 500, FAINT)
    _footer(canvas, height, updated_at or (entries[0].get("sample", {}).get("at", 0)
                                           if entries and entries[0].get("sample") else 0),
            "время по Москве")
    return canvas.png()
