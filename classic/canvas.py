from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from metrics import MOSCOW, core_count

BG = "#10141c"
PANEL = "#191f2a"
BORDER = "#30394a"
TEXT = "#f4f6fb"
MUTED = "#a9b5c8"
BLUE = "#8fc6ff"
TEAL = "#7be0bc"
AMBER = "#ffcc8b"
DAY = 86400
PEAK_METRICS = (
    ("cpu", "Процессор", BLUE),
    ("ram", "Память", TEAL),
    ("disk", "Диск", AMBER),
    ("swap", "Подкачка", BLUE),
)


@lru_cache(maxsize=32)
def font(size, bold=False):
    names = (
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf")
        if bold else ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf")
    )
    for path in names:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def gib(value):
    return f"{value / 2**30:.1f} ГиБ".replace(".", ",") if value is not None else "—"


def percent(value):
    return f"{value:.0f}%" if value is not None else "—"


def core_equivalent(value, count):
    if value is None or not count:
        return "—"
    equivalent = f"{value * count / 100:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{equivalent} из {count} vCPU"


def uptime(seconds):
    minutes = seconds // 60
    return f"{minutes // 1440} д {minutes // 60 % 24} ч" if minutes >= 1440 else f"{minutes // 60} ч {minutes % 60} мин"


def speed(value):
    units = "МиБ/с" if value >= 2**20 else "КиБ/с"
    return f"{value / (2**20 if value >= 2**20 else 1024):.1f} {units}".replace(".", ",")


def moscow_time(at, with_date=False):
    return datetime.fromtimestamp(at, MOSCOW).strftime("%d.%m %H:%M" if with_date else "%H:%M")


def sampled_peaks(series):
    return {
        key: max((item for item in series if item.get(key) is not None),
                 key=lambda item: (item[key], item["at"]), default=None)
        for key, _, _ in PEAK_METRICS
    }


class Card:
    def __init__(self, height):
        self.image = Image.new("RGB", (1080, height), BG)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, value, size=24, color=TEXT, bold=False, anchor="lt"):
        self.draw.text((x, y), value, font=font(size, bold), fill=color, anchor=anchor)

    def box(self, x1, y1, x2, y2):
        self.draw.rounded_rectangle((x1, y1, x2, y2), radius=25, fill=PANEL, outline=BORDER, width=1)

    def meter(self, x, y, width, value, color):
        self.draw.rounded_rectangle((x, y, x + width, y + 6), radius=3, fill=BORDER)
        if value is not None and value > 0:
            end = x + max(5, width * min(100, value) / 100)
            self.draw.rounded_rectangle((x, y, end, y + 6), radius=3, fill=color)

    def header(self, section, title, date, alert=False):
        self.draw.rounded_rectangle((48, 47, 74, 73), radius=8, fill=BLUE)
        self.draw.line([(54, 64), (59, 64), (63, 54), (66, 64), (70, 64)], fill=BG, width=2)
        self.text(87, 50, "ARCHINITY MONITORING", 22, BLUE, True)
        self.text(1032, 52, section, 20, MUTED, anchor="rt")
        self.text(48, 99, title, 39, AMBER if alert else TEXT, True)
        self.text(48, 156, date, 21, MUTED)

    def metric(self, index, y, label, value, hint, color, detail=None):
        x = 48 + index % 2 * 503
        height = 143 if detail else 134
        self.box(x, y, x + 481, y + height)
        self.text(x + 24, y + 19, label, 23, MUTED)
        self.text(x + 24, y + 53, percent(value), 43, color, True)
        self.text(x + 168, y + 66, hint, 21)
        if detail:
            self.text(x + 24, y + 111, detail, 19, MUTED)
        else:
            self.meter(x + 24, y + 111, 433, value, color)

    def png(self):
        output = BytesIO()
        self.image.save(output, format="PNG")
        return output.getvalue()


def draw_load(card, series, end, y):
    card.box(48, y, 1032, y + 285)
    card.text(73, y + 23, "Нагрузка за 24 часа", 27, bold=True)
    for x, color, label in ((690, BLUE, "Процессор"), (865, TEAL, "Память")):
        card.draw.ellipse((x, y + 30, x + 10, y + 40), fill=color)
        card.text(x + 18, y + 25, label, 21, MUTED)

    start = end - DAY
    left, right, top, bottom = 139, 976, y + 81, y + 214
    for value in (0, 25, 50, 75, 100):
        level = bottom - (bottom - top) * value / 100
        card.draw.line((left, level, right, level), fill=BORDER)
        card.text(119, level - 9, f"{value}%", 18, MUTED, anchor="rt")

    previous_day = None
    for i in range(5):
        x = left + (right - left) * i / 4
        at = start + DAY * i / 4
        day = datetime.fromtimestamp(at, MOSCOW).date()
        if i not in (0, 4):
            card.draw.line((x, top, x, bottom), fill=BORDER)
        card.text(x, bottom + 12, moscow_time(at), 20, MUTED, anchor="mt")
        if day != previous_day:
            card.text(x, bottom + 37, day.strftime("%d.%m"), 16, MUTED, anchor="mt")
        previous_day = day
    card.text(1007, bottom + 41, "МСК", 16, MUTED, anchor="rt")

    for key, color in (("cpu", BLUE), ("ram", TEAL)):
        points, previous = [], None
        def segment():
            if len(points) > 1:
                card.draw.line(points, fill=color, width=4, joint="curve")
            elif points:
                x, level = points[0]
                card.draw.ellipse((x-3, level-3, x+3, level+3), fill=color)

        for item in series:
            at, value = item["at"], item.get(key)
            if not start <= at <= end:
                continue
            if value is None or (previous is not None and at - previous > 210):
                segment()
                points = []
            if value is not None:
                x = left + (right - left) * (at - start) / DAY
                level = bottom - (bottom - top) * max(0, min(100, value)) / 100
                points.append((x, level))
            previous = at
        segment()


def panel(sample, series, status, date, projects_closed=0, daily=False):
    cores = sample.get("cores", [])[:12]
    rows = max(1, (len(cores) + 3) // 4)
    network_y = 927 + (rows - 1) * 55
    card = Card(network_y + 182)
    card.header("СВОДКА ЗА СУТКИ" if daily else "СОСТОЯНИЕ СЕРВЕРА", status, date, projects_closed)
    count = core_count(sample)
    details = (
        ("Процессор", sample.get("cpu"), core_equivalent(sample.get("cpu"), count), BLUE),
        ("Память", sample.get("ram"), f"Свободно {gib(sample['ram_free'])}", TEAL),
        ("Диск", sample.get("disk"), f"Свободно {gib(sample['disk_free'])}", AMBER),
        ("Подкачка", sample.get("swap"), f"Всего {gib(sample['swap_total'])}" if sample.get("swap_total") else "Отключена", BLUE),
    )
    for index, (label, value, hint, color) in enumerate(details):
        card.metric(index, 205 + index // 2 * 153, label, value, hint, color)

    draw_load(card, series, sample["at"], 511)

    card.box(48, 814, 1032, network_y - 19)
    card.text(73, 831, "Нагрузка по vCPU", 25, bold=True)
    if len(cores) < count and cores:
        card.text(1007, 835, f"{len(cores)} из {count}", 19, MUTED, anchor="rt")
    for index, value in enumerate(cores):
        x, y = 73 + index % 4 * 232, 867 + index // 4 * 55
        card.text(x, y, f"vCPU {index + 1}", 18, MUTED)
        card.text(x + 205, y, percent(value), 18, TEXT, True, "rt")
        card.meter(x, y + 24, 205, value, BLUE)
    if not cores:
        card.text(73, 867, "Нет замеров по ядрам", 19, MUTED)

    card.box(48, network_y, 1032, network_y + 134)
    card.text(73, network_y + 18, "Сеть", 24, bold=True)
    ping = sample.get("ping")
    card.text(73, network_y + 58, f"Приём  {speed(sample['rx'])}", 21, MUTED)
    card.text(390, network_y + 58, f"Отдача  {speed(sample['tx'])}", 21, MUTED)
    card.text(705, network_y + 58, f"Задержка  {ping:.0f} мс" if ping is not None else "Нет ответа на ping", 21, MUTED)
    if sample.get("loss") is not None:
        card.text(705, network_y + 93, f"Потери  {percent(sample['loss'])}", 19, MUTED)
    card.text(48, network_y + 151, f"Без перезагрузки  {uptime(sample['uptime'])}", 20, MUTED)
    if sample.get("temperature") is not None:
        card.text(1032, network_y + 151, f"CPU  {sample['temperature']:.0f} °C", 20, MUTED, anchor="rt")
    return card.png()


def limits_panel(sample, series, date):
    card = Card(644)
    card.header("МАКСИМУМ СЕРВЕРА", "Мощность и пики", date)
    card.text(48, 197, "Пики за 24 часа", 26, bold=True)
    peaks = sampled_peaks(series)
    capacities = {"cpu": f"{core_count(sample)} vCPU" if core_count(sample) else "—",
                  "ram": gib(sample.get("ram_total")), "disk": gib(sample.get("disk_total")),
                  "swap": gib(sample["swap_total"]) if sample.get("swap_total") else "Отключена"}
    for index, (key, label, color) in enumerate(PEAK_METRICS):
        peak = peaks[key]
        hint = "Пик  " + moscow_time(peak["at"], with_date=True) + " МСК" if peak else "Нет замеров"
        detail = "Отключена" if key == "swap" and not sample.get("swap_total") else "Всего  " + capacities[key]
        if key == "cpu" and peak and core_count(peak):
            detail = "На пике  " + core_equivalent(peak["cpu"], core_count(peak))
        card.metric(index, 243 + index // 2 * 163, label, peak[key] if peak else None, hint, color, detail)
    card.text(48, 583, "100% CPU — вся мощность vCPU сервера.", 22, MUTED)
    return card.png()
