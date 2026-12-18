"""Two-server Telegram monitor with Material 3 Expressive cards."""
from __future__ import annotations

import argparse
import datetime as dt
from html import escape
import json
import logging
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4

VENDOR = Path(__file__).with_name(".vendor")
if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

from canvas import gib, moscow_time, percent, speed, uptime
from metrics import MOSCOW, core_count, make_collector, sampled_peaks
from project_actions import ServerActions, event_targets
from rich import EMOJI, e, rich_rows, rich_to_plain, strip_premium
from state import SEP, Store, numbered_bytes, pc

LOG = logging.getLogger("server-monitor")
DAY = 86400
SETTINGS = {
    "cpu": ("Процессор", 1, 100), "ram": ("Память", 1, 100), "disk": ("Диск", 1, 100),
    "swap": ("Подкачка", 1, 100), "loss": ("Потери пакетов", 1, 100),
    "cpu_minutes": ("Минуты высокой загрузки CPU", 1, 30),
    "project_cpu": ("Доля CPU одного проекта", 1, 100),
    "project_ram": ("Доля памяти одного проекта", 1, 100),
    "project_errors": ("Ошибок в журнале за 5 минут", 1, 500),
}
STOP = threading.Event()
EVENT_LOCK = threading.Lock()
VIEW_COMMANDS = frozenset({"start", "status", "servers", "stats", "limits", "projects", "events", "help", "cards"})
VIEW_CALLBACKS = frozenset({"refresh", "stats", "limits", "projects", "events", "help", "card"})


def local_date(at):
    return dt.datetime.fromtimestamp(max(0, at), MOSCOW)


def stamp(at):
    return local_date(at).strftime("%d.%m.%Y" + SEP + "%H:%M МСК")


def day_stamp(at):
    return local_date(at).strftime("%d.%m.%Y")


def safe_caption(text, limit=1000):
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit - 1)
    return text[:cut if cut > 0 else limit - 1].rstrip() + "…"


def ping_text(sample):
    return f"{sample['ping']:.0f} мс" if sample and sample.get("ping") is not None else "—"


class TelegramError(Exception):
    def __init__(self, code=0, retry=0, missing_message=False):
        super().__init__(f"Telegram status {code}")
        self.code, self.retry, self.missing_message = code, retry, missing_message


class Telegram:
    def __init__(self, token, chat, *, read_only=False):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat = chat
        self.read_only = read_only
        self.dashboard_lock = threading.Lock()

    def call(self, method, params, photo=None, timeout=18, fallback=True):
        if photo is not None:
            boundary = "monitor" + uuid4().hex
            items = []
            for key, value in params.items():
                item = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list, bool)) else str(value)
                items.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{item}\r\n'.encode())
            items.extend([
                f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="server.png"\r\n'
                f"Content-Type: image/png\r\n\r\n".encode(),
                photo, f"\r\n--{boundary}--\r\n".encode(),
            ])
            payload = b"".join(items)
            content = "multipart/form-data; boundary=" + boundary
        else:
            payload = json.dumps(params, ensure_ascii=False).encode()
            content = "application/json"
        request = urllib.request.Request(self.base + method, data=payload, headers={"Content-Type": content})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            try:
                result = json.load(error)
            except (OSError, ValueError):
                raise TelegramError(error.code) from None
            finally:
                error.close()
        except (ValueError, OSError):
            raise TelegramError() from None
        if result.get("ok"):
            return result.get("result")
        code, description = result.get("error_code", 0), result.get("description", "").lower()
        if method in ("editMessageMedia", "editMessageText") and code == 400 and "message is not modified" in description:
            return None
        if fallback and code == 400 and ("emoji" in description or "entities" in description):
            def plain(value):
                return strip_premium(value) if isinstance(value, str) else value
            clean = dict(params)
            for key in ("text", "caption"):
                if isinstance(clean.get(key), str):
                    clean[key] = plain(clean[key])
            if isinstance(clean.get("rich_message"), dict) and isinstance(clean["rich_message"].get("html"), str):
                clean["rich_message"] = {**clean["rich_message"], "html": plain(clean["rich_message"]["html"])}
            if isinstance(clean.get("media"), dict) and isinstance(clean["media"].get("caption"), str):
                clean["media"] = {**clean["media"], "caption": plain(clean["media"]["caption"])}
            markup = clean.get("reply_markup")
            if isinstance(markup, dict) and isinstance(markup.get("inline_keyboard"), list):
                clean["reply_markup"] = {"inline_keyboard": [[
                    {k: v for k, v in button.items() if k != "icon_custom_emoji_id"}
                    for button in row
                ] for row in markup["inline_keyboard"]]}
            if clean != params:
                return self.call(method, clean, photo, timeout, fallback=False)
        missing = method in ("editMessageMedia", "editMessageText") and (code == 403 or code == 400 and any(
            text in description for text in ("message to edit not found", "message can't be edited", "message cannot be edited")
        ))
        raise TelegramError(code, result.get("parameters", {}).get("retry_after", 0), missing_message=missing)

    def send(self, text, photo=None, keyboard=None):
        if photo:
            content = safe_caption(text)
        else:
            content = text if len(text) <= 4000 else text[:3999] + "…"
        params = {"chat_id": self.chat, "parse_mode": "HTML", "caption" if photo else "text": content}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        if photo:
            return self.call("sendPhoto", params, photo)
        return self.call("sendMessage", params)

    def edit_photo(self, message_id, text, photo, keyboard):
        return self.call("editMessageMedia", {
            "chat_id": self.chat, "message_id": message_id,
            "media": {"type": "photo", "media": "attach://photo", "caption": safe_caption(text), "parse_mode": "HTML"},
            "reply_markup": {"inline_keyboard": keyboard},
        }, photo)

    def send_photo(self, photo, keyboard=None):
        params = {"chat_id": self.chat}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendPhoto", params, photo)

    def edit_card(self, message_id, photo):
        return self.call("editMessageMedia", {
            "chat_id": self.chat, "message_id": message_id,
            "media": {"type": "photo", "media": "attach://photo"},
        }, photo)

    def send_rich(self, html, fallback_text, keyboard=None):
        params = {"chat_id": self.chat, "rich_message": {"html": html}}
        try:
            return self.call("sendRichMessage", params)
        except TelegramError as error:
            if error.code != 400:
                raise
        try:
            return self.call("sendRichMessage", {"chat_id": self.chat,
                                                 "rich_message": {"html": strip_premium(html)}})
        except TelegramError:
            pass
        params = {"chat_id": self.chat, "text": fallback_text}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", params)

    def edit_rich(self, message_id, html, fallback_text, keyboard):
        params = {"chat_id": self.chat, "message_id": message_id,
                  "rich_message": {"html": html}}
        try:
            return self.call("editMessageText", params)
        except TelegramError as error:
            if error.missing_message or error.code != 400:
                raise
        try:
            return self.call("editMessageText", {"chat_id": self.chat, "message_id": message_id,
                                                 "rich_message": {"html": strip_premium(html)}})
        except TelegramError as error:
            if error.missing_message or error.code != 400:
                raise
        plain = {"chat_id": self.chat, "message_id": message_id, "text": fallback_text}
        if keyboard:
            plain["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("editMessageText", plain)


class Server:
    def __init__(self, config, index, root_config, directory):
        self.config = config
        self.index = index
        self.id = config["id"]
        self.name = config.get("name") or f"сервер {index + 1:02d}"
        self.short = config.get("short") or self.name.split(" / ")[0] or self.name
        self.tagline = config.get("tagline") or ""
        self.collector = make_collector(config)
        self.actions = ServerActions(root_config, config, directory)

    def settings(self, store):
        return {**store.settings(), **(self.config.get("thresholds") or {})}


def button(text, command, icon=None):
    item = {"text": text, "callback_data": command}
    emoji_id = EMOJI.icon_id(icon) if icon else None
    if emoji_id:
        item["icon_custom_emoji_id"] = emoji_id
    return item


def nav_actions(bot, servers, view="overview", owner=True):
    rows = []
    if view == "overview":
        server_buttons = [(server.name[:18], f"view:{server.id}", "shield", None) for server in servers]
        for index in range(0, len(server_buttons), 2):
            rows.append(server_buttons[index:index + 2])
        rows.append([("За сутки", "stats", "calendar", "success"), ("Пики", "limits", "chart", None)])
        rows.append([("Проверить", "refresh", "refresh", "primary"), ("Проекты", "projects", "projects", None)])
        rows.append([("События", "events", "clock", None)] +
                    ([("Пороги", "settings", "settings", None)] if owner else []))
    else:
        row = [("Обзор", "view:overview", "back", None)]
        row += [(server.name[:14], f"view:{server.id}", "shield", None)
                for server in servers if server.id != view][:1]
        rows.append(row)
        rows.append([("За сутки", "stats", "calendar", "success"), ("Пики", "limits", "chart", None)])
        rows.append([("Проверить", "refresh", "refresh", "primary"), ("Проекты", "projects", "projects", None)])
        rows.append([("События", "events", "clock", None)] +
                    ([("Пороги", "settings", "settings", None)] if owner else []))
    return rows


def nav(bot, servers, view="overview", owner=True):
    return [[button(label, command, icon) for label, command, icon, style in row]
            for row in nav_actions(bot, servers, view, owner)]


def rich_nav(bot, servers, view="overview", owner=True):
    return rich_rows(nav_actions(bot, servers, view, owner))


def status_of(sample, flags, now, reach):
    if sample is None:
        down_since = reach.get("down_since")
        if down_since and now - down_since >= 60:
            return f"нет связи {max(1, (now - down_since) // 60)} мин", "down"
        return "идёт первый замер", "idle"
    down_since = reach.get("down_since")
    if down_since or now - sample["at"] > 180:
        since = down_since or sample["at"]
        return f"нет связи {max(1, (now - since) // 60)} мин", "down"
    reported = {key for key, alert in flags.items() if alert.get("reported")}
    if any(key.startswith(("project:", "endpoint:")) for key in reported):
        return "часть проектов требует внимания", "warn"
    messages = {
        "ram": "память почти заполнена", "disk": "мало места на диске", "cpu": "процессор перегружен",
        "ram_growth": "память быстро заполняется", "network": "проверка сети не отвечает",
        "pm2": "статус проектов недоступен", "systemd": "systemd не отвечает",
    }
    for key, message in messages.items():
        if key in reported:
            return message, "warn"
    if reported:
        return "есть события для проверки", "warn"
    return "работает нормально", "ok"


def projects_label(sample, alerts):
    groups = sample.get("projects") if sample else None
    if groups is None:
        return "проекты: нет данных"
    known = set((alerts.get("projects") or {}).keys())
    names = known | set(groups)
    if not names:
        return "проекты не настроены"
    running = sum(1 for name in names if groups.get(name, {}).get("online"))
    return f"проекты {running} / {len(names)}"


def capacity_line(sample):
    if not sample:
        return "нет данных"
    cores = core_count(sample)
    return f"{cores} vCPU · {gib(sample.get('ram_total'))} RAM · {gib(sample.get('disk_total'))} диск"


def server_entry(server, store, now):
    sample = store.latest(server.id)
    alerts = store.get(f"alerts:{server.id}", {}) or {}
    flags = alerts.get("flags", {}) or {}
    reach = store.get(f"reach:{server.id}", {}) or {}
    label, tone = status_of(sample, flags, now, reach)
    online = bool(sample and not reach.get("down_since") and now - sample["at"] <= 180)
    return {
        "index": server.index, "id": server.id, "name": server.name, "short": server.short,
        "tagline": server.tagline, "sample": sample, "online": online,
        "status": {"label": label, "tone": tone},
        "projects_label": projects_label(sample, alerts),
        "capacity": {"line": capacity_line(sample)},
    }


def status_word(entry):
    if not entry.get("sample"):
        return "нет данных"
    return {"ok": "активен", "warn": "внимание", "down": "офлайн"}.get(
        entry.get("status", {}).get("tone"), "нет данных")


def status_icon(entry):
    if not entry.get("sample"):
        return e("clock")
    return e({"ok": "check", "warn": "warn", "down": "cross"}.get(
        entry.get("status", {}).get("tone"), "info"))


def overall_state(entries):
    if not any(entry.get("sample") for entry in entries):
        return "clock", "ожидание", "первый замер"
    online = sum(1 for entry in entries if entry.get("online"))
    if online < len(entries):
        return "cross", "офлайн", "нет связи"
    if any(entry.get("status", {}).get("tone") == "warn" for entry in entries):
        return "warn", "внимание", "онлайн"
    return "check", "активен", "онлайн"


def overview_rich(entries, now, counts=None):
    names = " / ".join(entry["name"] for entry in entries)
    icon, state, mode = overall_state(entries)
    online = sum(1 for entry in entries if entry.get("online"))
    lines = [
        f"<h1>{e('shield')} {escape(names)}</h1>",
        f"<p>{e('refresh')} <b>Режим:</b> {mode} · <b>Серверы:</b> {online} / {len(entries)} · "
        f"<b>Статус:</b> {e(icon)} {state}</p>",
        "<table bordered striped compact>",
        "<tr><th>Сервер</th><th>CPU</th><th>RAM</th><th>Диск</th><th>Статус</th></tr>",
    ]
    for entry in entries:
        sample = entry.get("sample")
        cells = [
            escape(entry["name"]),
            pc(sample.get("cpu")) if sample else "—",
            pc(sample.get("ram")) if sample else "—",
            pc(sample.get("disk")) if sample else "—",
            status_word(entry),
        ]
        lines.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    lines.append("</table>")
    progress = f"<p>{e('box')} Обновлено: <b>{moscow_time(now)}</b>"
    if counts:
        progress += f" · замеров: <b>{sum(counts.values())}</b>"
    lines.append(progress + "</p>")
    lines.append("<footer>Server Monitor · обновление раз в минуту · МСК</footer>")
    return "\n".join(lines)


def detail_rich(entry, series, now):
    sample = entry.get("sample")
    name = escape(entry["name"])
    if not sample:
        return "\n".join([
            f"<h1>{e('shield')} {name}</h1>",
            f"<p>{e('clock')} <b>Статус:</b> {escape(entry['status']['label'])}</p>",
            f"<p>{e('warn')} Замеров пока нет.</p>",
            "<footer>Server Monitor · МСК</footer>",
        ])
    peaks = sampled_peaks(series)
    top = (sample.get("top") or {}).get("ram")
    rows = [
        ("CPU", percent(sample.get("cpu")), f"{core_count(sample)} vCPU"),
        ("Память", percent(sample.get("ram")), f"свободно {gib(sample.get('ram_free'))}"),
        ("Диск", percent(sample.get("disk")), f"свободно {gib(sample.get('disk_free'))}"),
        ("Подкачка", percent(sample.get("swap")) if sample.get("swap") is not None else "выключена", ""),
        ("Сеть", f"↓ {speed(sample.get('rx'))} · ↑ {speed(sample.get('tx'))}", ""),
        ("Ping", ping_text(sample), f"потери {percent(sample.get('loss'))}" if sample.get("loss") is not None else ""),
        ("Без перезагрузки", uptime(sample.get("uptime")), ""),
    ]
    if sample.get("temperature") is not None:
        rows.append(("Температура", f"{sample['temperature']:.0f} °C", ""))
    lines = [
        f"<h1>{e('shield')} {name}</h1>",
        f"<p>{status_icon(entry)} <b>Статус:</b> {escape(entry['status']['label'])} · "
        f"<b>Uptime:</b> {uptime(sample.get('uptime'))}</p>",
        "<table bordered striped compact>",
        "<tr><th>Параметр</th><th>Значение</th><th>Детали</th></tr>",
    ]
    for label, value, detail in rows:
        lines.append(f"<tr><td>{escape(label)}</td><td>{escape(value)}</td><td>{escape(detail)}</td></tr>")
    lines.append("</table>")
    peak_bits = []
    for key, label in (("cpu", "CPU"), ("ram", "RAM"), ("disk", "Диск")):
        peak = peaks.get(key)
        if peak:
            peak_bits.append(f"{label} {percent(peak.get(key))} ({moscow_time(peak['at'])})")
        else:
            peak_bits.append(f"{label} —")
    lines.append(f"<p>{e('stats')} <b>Пики за 24 часа:</b> " + " · ".join(peak_bits) + "</p>")
    endpoints = sample.get("endpoints") or []
    endpoint_ok = sum(1 for endpoint in endpoints if endpoint.get("ok"))
    lines.append(f"<p>{e('projects')} <b>Проекты:</b> "
                 f"{escape(entry['projects_label']).removeprefix('проекты ')} · "
                 f"<b>Проверки:</b> {endpoint_ok} / {len(endpoints)}</p>")
    if endpoints:
        lines.append("<table bordered striped compact>")
        lines.append("<tr><th>Проверка</th><th>Код</th><th>Время</th><th>TLS</th></tr>")
        for endpoint in endpoints[:8]:
            lines.append(
                "<tr>"
                f"<td>{escape(str(endpoint.get('name', '—'))[:40])}</td>"
                f"<td>{escape(str(endpoint.get('status') if endpoint.get('ok') else '—'))}</td>"
                f"<td>{endpoint.get('ms', 0)} мс</td>"
                f"<td>{endpoint.get('tls_days') if endpoint.get('tls_days') is not None else '—'}</td>"
                "</tr>"
            )
        lines.append("</table>")
    if top:
        lines.append(f"<p>{e('cpu')} <b>Крупный процесс:</b> {escape(top['name'])} · "
                     f"{numbered_bytes(top['ram'])}</p>")
    lines.append(f"<footer>{escape(sample.get('hostname', '—'))} · обновлено {moscow_time(sample['at'])} · МСК</footer>")
    return "\n".join(lines)


def daily_rich(store, servers, now):
    lines = [
        f"<h1>{e('calendar')} Сводка за сутки · {day_stamp(now)}</h1>",
        f"<p>{e('refresh')} <b>Серверы:</b> {len(servers)} · <b>Период:</b> 24 часа</p>",
    ]
    for server in servers:
        series = store.series(server.id, now - DAY)
        events = store.events(now - DAY, limit=2000, include_hidden=True, server=server.id)
        lines.append(f"<p><b>{e('shield')} {escape(server.name)}</b></p>")
        if not series:
            lines.append(f"<p>{e('warn')} нет замеров за сутки</p>")
            continue
        peaks = sampled_peaks(series)
        lines.append("<table bordered striped compact>")
        lines.append("<tr><th>Пик</th><th>Значение</th><th>Время</th></tr>")
        for key, label in (("cpu", "CPU"), ("ram", "Память"), ("disk", "Диск"), ("swap", "Подкачка")):
            peak = peaks.get(key)
            lines.append(
                "<tr>"
                f"<td>{label}</td>"
                f"<td>{percent(peak.get(key) if peak else None)}</td>"
                f"<td>{moscow_time(peak['at']) if peak else '—'}</td>"
                "</tr>"
            )
        lines.append("</table>")
        lines.append(
            f"<p>{e('box')} Перезагрузок: <b>{sum(item['kind'] == 'reboot' for item in events)}</b> · "
            f"перезапусков: <b>{sum(item['kind'] == 'restart' for item in events)}</b> · "
            f"тревог: <b>{sum(item['kind'] in ('project', 'alarm') for item in events)}</b></p>"
        )
    lines.append("<footer>Server Monitor · время по Москве</footer>")
    return "\n".join(lines)


def limits_rich(store, servers, now):
    lines = [f"<h1>{e('chart')} Максимум за 24 часа</h1>"]
    found = False
    for server in servers:
        sample = store.latest(server.id)
        if not sample:
            lines.append(f"<p><b>{e('shield')} {escape(server.name)}</b> · {e('warn')} нет замеров</p>")
            continue
        found = True
        series = store.series(server.id, sample["at"] - DAY)
        peaks = sampled_peaks(series)
        lines.append(f"<p><b>{e('shield')} {escape(server.name)}</b> · {escape(capacity_line(sample))}</p>")
        lines.append("<table bordered striped compact>")
        lines.append("<tr><th>Пик</th><th>Значение</th><th>Время</th></tr>")
        for key, label in (("cpu", "CPU"), ("ram", "Память"), ("disk", "Диск"), ("swap", "Подкачка")):
            peak = peaks.get(key)
            lines.append(
                "<tr>"
                f"<td>{label}</td>"
                f"<td>{percent(peak.get(key) if peak else None)}</td>"
                f"<td>{moscow_time(peak['at'], True) if peak else '—'}</td>"
                "</tr>"
            )
        lines.append("</table>")
    if not found:
        lines.append(f"<p>{e('warn')} Замеров пока нет.</p>")
    lines.append("<footer>Server Monitor · время по Москве</footer>")
    return "\n".join(lines)


def projects_rich(store, servers, now):
    lines = [f"<h1>{e('projects')} Проекты</h1>"]
    for server in servers:
        entry = server_entry(server, store, now)
        sample = entry["sample"]
        lines.append(f"<p><b>{e('shield')} {escape(server.name)}</b> · {status_word(entry)}</p>")
        if not sample:
            lines.append(f"<p>{e('warn')} нет данных</p>")
            continue
        if entry["status"]["tone"] == "down":
            lines.append(f"<p>{e('cross')} {escape(entry['status']['label'])}</p>")
            continue
        groups = sample.get("projects")
        if groups is None:
            lines.append(f"<p>{e('warn')} проекты недоступны для проверки</p>")
            continue
        alerts = store.get(f"alerts:{server.id}", {}) or {}
        known = alerts.get("projects", {}) or {}
        names = sorted(set(known) | set(groups))
        if not names:
            lines.append(f"<p>{e('info')} проекты не настроены</p>")
        else:
            lines.append("<table bordered striped compact>")
            lines.append("<tr><th>Проект</th><th>CPU</th><th>RAM</th><th>Статус</th></tr>")
            for name in names[:30]:
                project = groups.get(name)
                if project and project.get("online"):
                    tag = ("работает" if project["online"] >= known.get(name, {}).get("expected", 1)
                           else "частично")
                    cpu = project["cpu"] / max(1, core_count(sample))
                    cells = [escape(name[:50]), percent(cpu), numbered_bytes(project["ram"]), tag]
                else:
                    cells = [escape(name[:50]), "—", "—",
                             "остановлен" if name in known else "не отслеживается"]
                lines.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
            lines.append("</table>")
            if len(names) > 30:
                lines.append(f"<p>{e('info')} … и ещё {len(names) - 30}</p>")
        endpoints = sample.get("endpoints") or []
        if endpoints:
            lines.append("<table bordered striped compact>")
            lines.append("<tr><th>Проверка</th><th>Код</th><th>Время</th><th>TLS</th></tr>")
            for endpoint in endpoints[:10]:
                lines.append(
                    "<tr>"
                    f"<td>{escape(str(endpoint.get('name', '—'))[:40])}</td>"
                    f"<td>{escape(str(endpoint.get('status') if endpoint.get('ok') else '—'))}</td>"
                    f"<td>{endpoint.get('ms', 0)} мс</td>"
                    f"<td>{endpoint.get('tls_days') if endpoint.get('tls_days') is not None else '—'}</td>"
                    "</tr>"
                )
            lines.append("</table>")
    lines.append("<footer>Server Monitor · обновление раз в минуту · МСК</footer>")
    return "\n".join(lines)


def history_rich(store, servers):
    history = store.events(limit=12)
    lines = [f"<h1>{e('clock')} Последние события</h1>"]
    if not history:
        lines.append(f"<p>{e('info')} Событий пока нет.</p>")
    else:
        lines.append("<table bordered striped compact>")
        lines.append("<tr><th>Время</th><th>Сервер</th><th>Событие</th></tr>")
        for row in history:
            server = next((item for item in servers if item.id == row["server"]), None)
            lines.append(
                "<tr>"
                f"<td>{moscow_time(row['at'], True)}</td>"
                f"<td>{escape(server.name if server else 'система')}</td>"
                f"<td>{escape(row['title'])}</td>"
                "</tr>"
            )
        lines.append("</table>")
    lines.append("<footer>Server Monitor · время по Москве</footer>")
    return "\n".join(lines)


def settings_rich(store, servers):
    settings = store.settings()
    lines = [f"<h1>{e('settings')} Пороги уведомлений</h1>",
             "<table bordered striped compact>",
             "<tr><th>Параметр</th><th>Значение</th><th>Ключ</th></tr>"]
    for key, (title, _, _) in SETTINGS.items():
        unit = "" if key in ("cpu_minutes", "project_errors") else "%"
        lines.append(f"<tr><td>{escape(title)}</td><td>{settings[key]}{unit}</td><td><code>{key}</code></td></tr>")
    lines.append(f"<tr><td>Сводка</td><td>{settings['daily']} МСК</td><td><code>daily</code></td></tr>")
    lines.append("</table>")
    overrides = [server for server in servers if server.config.get("thresholds")]
    if overrides:
        lines.append(f"<p>{e('info')} <b>Переопределения</b></p>")
        for server in overrides:
            values = ", ".join(f"{key}={value}" for key, value in server.config["thresholds"].items())
            lines.append(f"<p>{escape(server.name)}: <code>{escape(values)}</code></p>")
    lines.append(f"<p>{e('refresh')} Изменение: <code>/set ram 92</code> или <code>/set daily 12:00</code></p>")
    lines.append("<footer>Server Monitor · МСК</footer>")
    return "\n".join(lines)


def servers_rich(store, servers, now):
    entries = [server_entry(server, store, now) for server in servers]
    icon, state, mode = overall_state(entries)
    online = sum(1 for entry in entries if entry.get("online"))
    lines = [
        f"<h1>{e('servers')} Серверы</h1>",
        f"<p>{e('refresh')} <b>Режим:</b> {mode} · <b>Серверы:</b> {online} / {len(entries)} · "
        f"<b>Статус:</b> {e(icon)} {state}</p>",
        "<table bordered striped compact>",
        "<tr><th>Сервер</th><th>CPU</th><th>RAM</th><th>Диск</th><th>Ping</th><th>Статус</th></tr>",
    ]
    for entry in entries:
        sample = entry.get("sample")
        cells = [
            escape(entry["name"]),
            pc(sample.get("cpu")) if sample else "—",
            pc(sample.get("ram")) if sample else "—",
            pc(sample.get("disk")) if sample else "—",
            ping_text(sample) if sample else "—",
            status_word(entry),
        ]
        lines.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    lines.append("</table>")
    lines.append("<footer>Server Monitor · МСК</footer>")
    return "\n".join(lines)


def help_rich(servers):
    return "\n".join([
        f"<h1>{e('shield')} Server Monitor</h1>",
        f"<p>{e('refresh')} Два сервера, один бот. Панель обновляется раз в минуту.</p>",
        "<ul>",
        "<li><code>/start</code> — живая панель</li>",
        "<li><code>/servers</code> — состояние серверов</li>",
        "<li><code>/stats</code> — сводка и пики за сутки</li>",
        "<li><code>/limits</code> — максимум за 24 часа</li>",
        "<li><code>/projects</code> — PM2, systemd и проверки</li>",
        "<li><code>/events</code> — последние события</li>",
        "<li><code>/cards</code> — PNG-карточки</li>",
        "<li><code>/settings</code> — пороги уведомлений</li>",
        "</ul>",
        "<footer>Server Monitor · МСК</footer>",
    ])


def event_actions(event, server, store, actions):
    known = (store.get(f"alerts:{server.id}", {}) or {}).get("projects", {})
    names = event_targets(event, known)
    target = f"{server.id}:{event['id']}:{event['at']}"
    rows = []
    controls = []
    if names and actions:
        controls.append(("Разобрать журнал", "analyse:" + target, "stats", "primary"))
    if controls and len(names) == 1 and event["title"].endswith(" остановился") and actions.can_restart(names[0]):
        controls.append(("Запустить", "restart:" + target, "refresh", "success"))
    if controls:
        rows.append(controls)
    rows.append([("Панель", "view:overview", "panel", None),
                 ("Проекты", "projects", "projects", None)])
    rows.append([("События", "events", "clock", None)])
    return rows


def event_keyboard(event, server, store, actions):
    return [[button(label, command, icon) for label, command, icon, style in row]
            for row in event_actions(event, server, store, actions)]


def send_event(bot, store, servers, item):
    server = next((server for server in servers if server.id == item["server"]), None)
    title = escape(item["title"])
    if server:
        header = f"{escape(server.name)} · {title}"
        rows = event_actions(item, server, store, server.actions)
        fallback_keyboard = event_keyboard(item, server, store, server.actions)
    else:
        header = title
        rows = nav_actions(bot, servers, "overview", not getattr(bot, "read_only", False))
        fallback_keyboard = nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    icon = {"recover": "check", "project": "warn", "alarm": "warn",
            "reboot": "refresh", "restart": "refresh"}.get(item["kind"], "info")
    html = "\n".join([
        f"<h1>{e(icon)} {header}</h1>",
        f"<p>{e('clock')} {stamp(item['at'])}</p>",
        f"<blockquote>{item['body']}</blockquote>",
        rich_rows(rows),
        "<footer>Server Monitor · МСК</footer>",
    ])
    bot.send_rich(html, rich_to_plain(html), fallback_keyboard)


def overview_card(store, servers, now):
    from canvas import overview_panel

    entries = [server_entry(server, store, now) for server in servers]
    return overview_panel(entries, now)


def peaks_card(store, servers, now, title):
    from canvas import peaks_panel

    entries = []
    for server in servers:
        entry = server_entry(server, store, now)
        sample = entry["sample"]
        entry["peaks"] = sampled_peaks(store.series(server.id, (sample["at"] if sample else now) - DAY))
        entries.append(entry)
    return peaks_panel(entries, stamp(now), title=title,
                       subtitle="максимальные значения за 24 часа · время по Москве",
                       updated_at=now)


def send_overview_card(bot, store, servers, now=None):
    now = now or int(time.time())
    return bot.send_photo(overview_card(store, servers, now))


def send_peaks_card(bot, store, servers, now=None, title="пики."):
    now = now or int(time.time())
    return bot.send_photo(peaks_card(store, servers, now, title))


def send_daily(bot, store, servers, now=None):
    now = now or int(time.time())
    send_peaks_card(bot, store, servers, now, "за сутки.")
    html = daily_rich(store, servers, now)
    html += "\n" + rich_nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    return bot.send_rich(html, rich_to_plain(html),
                         nav(bot, servers, "overview", not getattr(bot, "read_only", False)))


def send_limits(bot, store, servers):
    now = int(time.time())
    send_peaks_card(bot, store, servers, now, "пики.")
    html = limits_rich(store, servers, now)
    html += "\n" + rich_nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    return bot.send_rich(html, rich_to_plain(html),
                         nav(bot, servers, "overview", not getattr(bot, "read_only", False)))


def send_projects(bot, store, servers):
    now = int(time.time())
    send_overview_card(bot, store, servers, now)
    html = projects_rich(store, servers, now)
    html += "\n" + rich_nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    return bot.send_rich(html, rich_to_plain(html),
                         nav(bot, servers, "overview", not getattr(bot, "read_only", False)))


def send_history(bot, store, servers, actions=True):
    send_overview_card(bot, store, servers)
    html = history_rich(store, servers)
    rows = []
    if actions:
        for row in store.events(limit=12):
            server = next((item for item in servers if item.id == row["server"]), None)
            if not server:
                continue
            known = (store.get(f"alerts:{server.id}", {}) or {}).get("projects", {})
            if event_targets(row, known):
                rows.append([(f"{server.short[:8]} · {row['title'][:24]}",
                              f"event:{server.id}:{row['id']}:{row['at']}", "clock", None)])
                if len(rows) >= 4:
                    break
        if store.events(limit=1):
            rows.append([("Очистить события", "clear_events", "trash", "danger")])
    rows += nav_actions(bot, servers, "overview", not getattr(bot, "read_only", False))
    html += "\n" + rich_rows(rows)
    fallback = [[button(label, command, icon) for label, command, icon, style in row] for row in rows]
    return bot.send_rich(html, rich_to_plain(html), fallback)


def send_settings(bot, store, servers):
    send_overview_card(bot, store, servers)
    html = settings_rich(store, servers)
    html += "\n" + rich_nav(bot, servers, "overview", True)
    return bot.send_rich(html, rich_to_plain(html), nav(bot, servers, "overview", True))


def change_setting(bot, store, servers, command):
    match = re.fullmatch(r"/set(?:@\w+)?\s+(\w+)\s+([\d:]+)", command)
    if not match:
        return send_settings(bot, store, servers)
    key, value = match.groups()
    is_daily = key == "daily" and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
    if key in SETTINGS and value.isdecimal() and len(value) <= 3 and SETTINGS[key][1] <= int(value) <= SETTINGS[key][2]:
        value = int(value)
    elif not is_daily:
        bot.send(f"{e('warn')} Проверьте параметр и значение. Текущие пороги доступны в /settings.")
        return
    store.set("settings", {**store.get("settings", {}), key: value})
    send_settings(bot, store, servers)


def send_servers(bot, store, servers):
    now = int(time.time())
    send_overview_card(bot, store, servers, now)
    html = servers_rich(store, servers, now)
    html += "\n" + rich_nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    return bot.send_rich(html, rich_to_plain(html),
                         nav(bot, servers, "overview", not getattr(bot, "read_only", False)))


def cards_keyboard(bot, servers, server_id=None):
    if server_id:
        return [[button("Обзор", "card", "chart"), button("Rich-панель", "view:overview", "panel")],
                [button("Обновить", "card:" + server_id, "refresh")]]
    return [[button(server.name[:14], "card:" + server.id, "shield") for server in servers[:2]],
            [button("Rich-панель", "view:overview", "panel"), button("Обновить", "card", "refresh")]]


def send_cards(bot, store, servers, server_id=None):
    from canvas import overview_panel, server_panel

    now = int(time.time())
    entries = [server_entry(server, store, now) for server in servers]
    if server_id:
        entry = next((item for item in entries if item["id"] == server_id), None)
        if entry is None:
            return bot.send("Карточка недоступна.", keyboard=nav(bot, servers, "overview"))
        sample = entry["sample"]
        series = store.series(entry["id"], (sample["at"] if sample else now) - DAY)
        graphic = server_panel(entry, series, stamp(now), projects_label=entry["projects_label"])
        keyboard = cards_keyboard(bot, servers, server_id)
    else:
        graphic = overview_panel(entries, now)
        keyboard = cards_keyboard(bot, servers)
    return bot.send_photo(graphic, keyboard=keyboard)


def send_help(bot, servers):
    html = help_rich(servers)
    html += "\n" + rich_nav(bot, servers, "overview", not getattr(bot, "read_only", False))
    return bot.send_rich(html, rich_to_plain(html),
                         nav(bot, servers, "overview", not getattr(bot, "read_only", False)))

def background_action(bot, lock, title, work):
    if not lock.acquire(blocking=False):
        return bot.send(f"<b>{title}</b>\n\nДождитесь завершения предыдущего запроса.")

    def run():
        try:
            bot.send(f"<b>{title}</b>\n\n<blockquote>{escape(work())}</blockquote>")
        except Exception:
            LOG.warning("Не удалось завершить действие проекта.")
        finally:
            lock.release()

    threading.Thread(target=run, daemon=True, name="project-action").start()


def live_status(bot, store, servers, *, view=None, force=False, background=False):
    from canvas import overview_panel, server_panel

    key = f"dashboard:{bot.chat}"
    with bot.dashboard_lock:
        current = store.get(key) or {}
        view = view or current.get("view") or "overview"
        if view != "overview" and view not in {server.id for server in servers}:
            view = "overview"
        menu_id = current.get("menu_id") or current.get("message_id")
        card_id = current.get("card_id")
        if current.get("chat_id") != bot.chat:
            menu_id = card_id = None
        if not menu_id and not card_id and background:
            return
        now = int(time.time())
        signature = [now // 60, view]
        for server in servers:
            sample = store.latest(server.id)
            reach = store.get(f"reach:{server.id}", {}) or {}
            signature.extend([server.id, sample["at"] if sample else 0, reach.get("down_since") or 0])
        card_bucket = now // 300
        menu_changed = force or not menu_id or current.get("signature") != signature
        card_changed = (force or not card_id or current.get("view") != view
                        or current.get("card_bucket") != card_bucket)
        if not menu_changed and not card_changed:
            return
        entries = [server_entry(server, store, now) for server in servers]
        if view == "overview":
            counts = {server.id: store.sample_count(server.id, now - DAY) for server in servers}
            html = overview_rich(entries, now, counts)
            graphic = overview_panel(entries, now) if card_changed else None
        else:
            entry = next((item for item in entries if item["id"] == view), entries[0])
            sample = entry["sample"]
            series = store.series(entry["id"], (sample["at"] if sample else now) - DAY)
            html = detail_rich(entry, series, now)
            graphic = (server_panel(entry, series, stamp(now), projects_label=entry["projects_label"])
                       if card_changed else None)
        html += "\n" + rich_nav(bot, servers, view, not getattr(bot, "read_only", False))
        fallback_keyboard = nav(bot, servers, view, not getattr(bot, "read_only", False))
        fallback_text = rich_to_plain(html)

        if card_changed:
            if card_id:
                try:
                    bot.edit_card(card_id, graphic)
                except TelegramError as error:
                    if not error.missing_message:
                        raise
                    card_id = None
            if not card_id:
                if menu_id:
                    try:
                        bot.call("deleteMessage", {"chat_id": bot.chat, "message_id": menu_id})
                    except TelegramError:
                        pass
                    menu_id = None
                result = bot.send_photo(graphic)
                if not isinstance(result, dict) or not result.get("message_id"):
                    return
                card_id = result["message_id"]

        if menu_changed or not menu_id:
            if menu_id:
                try:
                    bot.edit_rich(menu_id, html, fallback_text, fallback_keyboard)
                except TelegramError as error:
                    if not error.missing_message:
                        raise
                    menu_id = None
            if not menu_id:
                result = bot.send_rich(html, fallback_text, fallback_keyboard)
                if not isinstance(result, dict) or not result.get("message_id"):
                    return
                menu_id = result["message_id"]

        store.set(key, {"chat_id": bot.chat, "menu_id": menu_id, "card_id": card_id,
                        "view": view, "signature": signature, "card_bucket": card_bucket})


def refresh_panels(bot, store, servers):
    while not STOP.is_set():
        pause = 5
        try:
            live_status(bot, store, servers, background=True)
        except TelegramError as error:
            pause = max(20, error.retry)
            LOG.info("Панель не обновлена (код %s).", error.code)
        except Exception:
            pause = 10
            LOG.exception("Не удалось обновить панель")
        STOP.wait(pause)


def mark_reach(store, server, ok, now, reason=""):
    key = f"reach:{server.id}"
    state = store.get(key, {}) or {}
    if ok:
        if state.get("reported"):
            store.add_event(server.id, now, "recover", "Связь восстановлена",
                            "Сервер снова отвечает, замеры возобновлены.")
        if state.get("down_since") or state.get("reported"):
            store.set(key, {"down_since": None, "reported": False, "last_ok": now})
        return
    if not state.get("down_since"):
        state["down_since"] = now
        state["reported"] = False
    state["last_error"] = reason[:300]
    if now - state["down_since"] >= 120 and not state.get("reported"):
        store.add_event(server.id, now, "alarm", "Сервер не отвечает",
                        f"Нет ответа уже {max(2, (now - state['down_since']) // 60)} мин. "
                        f"{escape(reason[:200])}")
        state["reported"] = True
    store.set(key, state)


def daily_trigger(store, now):
    target = store.settings()["daily"]
    local = local_date(now)
    if local.strftime("%H:%M") >= target:
        store.daily(local.date().isoformat(), now, "Сводка за сутки", "")


def collect(servers, store, interval=60):
    if STOP.wait(interval):
        return
    while not STOP.is_set():
        began = time.monotonic()
        now = int(time.time())
        for server in servers:
            try:
                sample = server.collector.sample(now)
                store.save_sample(server.id, sample, server.settings(store))
                mark_reach(store, server, True, now)
            except Exception as error:
                LOG.warning("Замер %s не удался: %s", server.id, error)
                mark_reach(store, server, False, now, str(error))
        try:
            daily_trigger(store, now)
        except Exception:
            LOG.exception("Не удалось создать суточную сводку")
        STOP.wait(max(1, interval - (time.monotonic() - began)))


def notify(bot, store, servers):
    while not STOP.is_set():
        delay = 2
        try:
            with EVENT_LOCK:
                item = store.pending()
                if item is not None:
                    if item["kind"] == "daily":
                        send_daily(bot, store, servers)
                    else:
                        send_event(bot, store, servers, item)
                    store.sent(item["id"])
                    delay = 1.1
        except TelegramError as error:
            delay = max(20, error.retry)
            if error.code in (400, 403):
                LOG.warning("Telegram не принял уведомление (код %s).", error.code)
        except Exception:
            LOG.exception("Не удалось отправить уведомление")
            delay = 10
        STOP.wait(delay)


def dispatch(bot, store, servers, update, viewers=None):
    query = update.get("callback_query")
    message = query.get("message", {}) if query else update.get("message", {})
    sender = (query or message).get("from", {}).get("id")
    chat = message.get("chat", {})
    is_owner = sender == bot.chat
    viewer = (viewers or {}).get(sender) if type(sender) is int and not is_owner else None
    if chat.get("id") != sender or chat.get("type") != "private" or not (is_owner or viewer):
        if query:
            bot.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        return
    text = message.get("text", "").strip() if not query else ""
    if query:
        bot.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        command = query.get("data", "")
    else:
        match = re.match(r"^/(\w+)", text)
        command = match[1] if match else ""
    if viewer:
        allowed = command in VIEW_COMMANDS or (query and (
            command in VIEW_CALLBACKS or command.startswith(("view:", "card:"))
        ))
        if not allowed:
            return
        bot = viewer
    if command in ("start", "status"):
        live_status(bot, store, servers, force=True)
    elif command == "servers":
        send_servers(bot, store, servers)
    elif command == "stats":
        send_daily(bot, store, servers)
    elif command == "limits":
        send_limits(bot, store, servers)
    elif command == "projects":
        send_projects(bot, store, servers)
    elif command == "events":
        send_history(bot, store, servers, not getattr(bot, "read_only", False))
    elif command == "help":
        send_help(bot, servers)
    elif command == "cards":
        send_cards(bot, store, servers)
    elif query and command == "refresh":
        live_status(bot, store, servers, force=True)
    elif query and command == "card":
        send_cards(bot, store, servers)
    elif query and command.startswith("card:"):
        send_cards(bot, store, servers, command[5:])
    elif query and command.startswith(("view:", "card:")):
        live_status(bot, store, servers, view=command[5:], force=True)
    elif command == "settings":
        if not getattr(bot, "read_only", False):
            send_settings(bot, store, servers)
    elif command == "set":
        if not getattr(bot, "read_only", False):
            change_setting(bot, store, servers, text)
    elif query and command == "clear_events":
        if getattr(bot, "read_only", False):
            return
        latest = store.events(limit=1)
        if latest:
            bot.send("<b>Очистить историю событий?</b>\n\nСписок событий будет очищен.",
                     keyboard=[[button("Очистить", f"clear:{latest[0]['id']}"), button("Отмена", "events")]])
    elif query and re.fullmatch(r"clear:\d{1,18}", command):
        if getattr(bot, "read_only", False):
            return
        with EVENT_LOCK:
            store.clear_events(int(command.split(":")[1]))
        send_history(bot, store, servers, True)
    elif query and (action := re.fullmatch(r"(event|analyse|restart|cr):([a-z0-9_-]{1,20}):(\d{1,18}):(\d{1,12})", command)):
        if getattr(bot, "read_only", False):
            return
        verb, server_id, key, at = action.groups()
        server = next((server for server in servers if server.id == server_id), None)
        event = store.event(int(key), int(at), server_id) if server else None
        if not server or not event:
            return bot.send("Событие недоступно.", keyboard=nav(bot, servers, "overview"))
        known = (store.get(f"alerts:{server.id}", {}) or {}).get("projects", {})
        names = event_targets(event, known)
        if not names:
            return bot.send("Событие недоступно.", keyboard=nav(bot, servers, "overview"))
        if verb == "event":
            return send_event(bot, store, servers, event)
        if verb == "analyse":
            return background_action(bot, server.actions.analysis_lock, "Разбор журнала",
                                     lambda: server.actions.analyze(event, names))
        if len(names) == 1 and event["title"].endswith(" остановился") and server.actions.can_restart(names[0]):
            if verb == "restart":
                bot.send(f"<b>Запустить {escape(names[0])}?</b>",
                         keyboard=[[button("Подтвердить", f"cr:{server.id}:{key}:{at}"),
                                    button("Отмена", "projects")]])
            else:
                background_action(bot, server.actions.restart_lock, escape(names[0]),
                                  lambda: server.actions.restart(names[0]))


def polling(bot, store, servers, viewers=None):
    offset = int(store.get("offset", 0))
    failures = 0
    while not STOP.is_set():
        try:
            updates = bot.call("getUpdates", {"offset": offset, "timeout": 20,
                                               "allowed_updates": ["message", "callback_query"]}, timeout=28)
            store.telegram_state(True, int(time.time()))
            failures = 0
        except TelegramError as error:
            failures += 1
            if error.code in (0, 500, 502, 503, 504):
                store.telegram_state(False, int(time.time()))
            elif error.code in (401, 409) and failures in (1, 10):
                LOG.warning("Не удалось начать опрос Telegram (код %s).", error.code)
            STOP.wait(max(error.retry, min(45, 3 * failures)))
            continue
        for update in updates or []:
            try:
                dispatch(bot, store, servers, update, viewers)
            except TelegramError as error:
                LOG.info("Ответ Telegram не доставлен (код %s).", error.code)
            except Exception:
                LOG.exception("Не удалось обработать запрос")
            offset = update["update_id"] + 1
            store.set("offset", offset)


def build_servers(config, directory):
    raw = config.get("servers")
    if not raw:
        raw = [{
            "id": "main", "name": config.get("name") or "сервер 01", "transport": "local",
            "pm2": config.get("pm2"), "services": config.get("services", []),
            "endpoints": config.get("endpoints", []), "ping_hosts": config.get("ping_hosts"),
            "restart_systemd": config.get("restart_systemd", []),
        }]
    if not isinstance(raw, list) or not raw:
        raise SystemExit("В servers нужен непустой список.")
    servers, ids = [], set()
    local = 0
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise SystemExit("Каждый сервер в servers должен быть объектом.")
        server_id = str(item.get("id") or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,20}", server_id):
            raise SystemExit(f"Некорректный id сервера: {server_id!r}. Разрешены a-z, 0-9, _ и -.")
        if server_id in ids:
            raise SystemExit(f"Повторяется id сервера: {server_id}.")
        ids.add(server_id)
        transport = str(item.get("transport") or "local").lower()
        if transport not in ("local", "ssh"):
            raise SystemExit(f"Сервер {server_id}: transport должен быть local или ssh.")
        if transport == "local":
            local += 1
            if local > 1:
                raise SystemExit("Локальным может быть только один сервер.")
        if transport == "ssh" and not item.get("host"):
            raise SystemExit(f"Сервер {server_id}: для ssh нужен host.")
        item["id"] = server_id
        servers.append(Server(item, index, config, directory))
    if not servers:
        raise SystemExit("Не настроен ни один сервер.")
    return servers


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", default="preview.png")
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    servers = build_servers(config, config_path.parent)
    if args.check:
        from canvas import overview_panel as render_overview, server_panel as render_server
        time.sleep(1)
        entries = []
        for server in servers:
            try:
                sample = server.collector.sample(int(time.time()))
            except Exception as error:
                print(f"{server.id}: ошибка — {error}")
                continue
            entries.append({"index": server.index, "id": server.id, "name": server.name,
                            "tagline": server.tagline, "sample": sample, "online": True,
                            "status": {"label": "проверка прошла", "tone": "ok"},
                            "projects_label": projects_label(sample, {"projects": {}})})
            output = Path(args.output)
            target = output.with_name(f"{output.stem}-{server.id}{output.suffix or '.png'}")
            target.write_bytes(
                render_server(entries[-1], [sample], stamp(sample["at"]), projects_label=entries[-1]["projects_label"])
            )
        if entries:
            Path(args.output).write_bytes(render_overview(entries, int(time.time())))
            print(f"Готово: {args.output} и карточки серверов.")
        else:
            raise SystemExit("Ни один сервер не ответил.")
        return
    token = config.get("token", "")
    owner = config.get("owner", 0)
    if not isinstance(token, str) or not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token) or not isinstance(owner, int) or owner <= 0:
        raise SystemExit("Укажите токен отдельного бота и Telegram ID владельца.")
    viewer_ids = config.get("viewers", [])
    if not isinstance(viewer_ids, list) or any(type(user_id) is not int or user_id <= 0 for user_id in viewer_ids):
        raise SystemExit("Укажите положительные числовые Telegram ID в списке viewers.")
    viewers = {
        user_id: Telegram(token, user_id, read_only=True)
        for user_id in set(viewer_ids) - {owner}
    }
    os.umask(0o077)
    store = Store(str(config_path.parent / "data" / "monitor.sqlite3"))
    bot = Telegram(token, owner)
    EMOJI.load(bot)
    for event in (signal.SIGINT, signal.SIGTERM):
        signal.signal(event, lambda *_: STOP.set())
    threads = [
        threading.Thread(target=collect, args=(servers, store, 60), daemon=True, name="collector"),
        threading.Thread(target=notify, args=(bot, store, servers), daemon=True, name="notifier"),
        threading.Thread(target=refresh_panels, args=(bot, store, servers), daemon=True, name="dashboard"),
    ]
    threads.extend(threading.Thread(target=refresh_panels, args=(viewer, store, servers),
                                    daemon=True, name=f"viewer-dashboard-{viewer.chat}")
                   for viewer in viewers.values())
    for thread in threads:
        thread.start()
    polling(bot, store, servers, viewers)
    for thread in threads:
        thread.join(timeout=8)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
